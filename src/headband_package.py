"""头环文件集合导入：ZIP 有界解包，JFlash 只读元数据，地址决定文件角色。"""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import tempfile
import zipfile

import universal as core

FORMATS = {".hex", ".bin", ".elf", ".axf", ".jflash"}


@dataclass
class Bundle:
    application: object = None
    bootloader: object = None
    project: dict = None
    source: str = ""
    temporary: object = None

    def close(self):
        if self.temporary:
            self.temporary.cleanup()
            self.temporary = None


def read_project(path):
    """不执行工程初始化步骤，不跟随工程内的绝对路径或脚本。"""
    path = Path(path)
    if path.stat().st_size > 256 * 1024:
        raise ValueError("JFlash 配置文件过大")
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    fields = {}
    for line in text.splitlines():
        match = re.fullmatch(r"\s*([\w]+)\s*=\s*(.*?)\s*", line)
        if match:
            fields[match[1]] = match[2].strip('"')
    chip = fields.get("ChipName", "")
    if not re.fullmatch(
        r"(?:Silicon Labs )?EFR32BG22C(?:xxx|224)F512(?:GM32)?", chip, re.I
    ):
        raise ValueError("JFlash 型号与 EFR32BG22 头环不匹配")
    if fields.get("TargetIF", "1") != "1":
        raise ValueError("头环 JFlash 工程必须使用 SWD 接口")
    return {
        "name": path.name,
        "chip": chip,
        "interface": "SWD",
        "applicationName": PureWindowsPath(fields.get("CurrentFile", "")).name,
    }


def is_headband_zip(path, prefer_headband=False):
    if Path(path).stat().st_size > 64 << 20:
        raise ValueError("固件压缩包超过允许大小")
    with zipfile.ZipFile(path) as archive:
        if len(archive.infolist()) > 128:
            raise ValueError("固件包文件数量过多")
        names = [
            PurePosixPath(i.filename.replace("\\", "/")) for i in archive.infolist()
        ]
        manifest = any(
            p.name.casefold()
            in {"flasher_args.json", "flash_args", "flash_args.txt", "download.config"}
            for p in names
        )
        project = any(p.suffix.lower() == ".jflash" for p in names)
        if manifest and project:
            raise ValueError("ZIP 同时包含 ESP 与头环配置，请分开导入")
        if manifest:
            return False
        if not project:
            for info in archive.infolist():
                if info.filename.lower().endswith(".bin"):
                    with archive.open(info) as image:
                        if image.read(1) == b"\xe9":
                            return False
        return (
            project
            or any(p.suffix.lower() in {".hex", ".elf", ".axf"} for p in names)
            or prefer_headband
        )


def load_bundle(paths):
    paths = [Path(p) for p in paths]
    if not paths or len(paths) > 8:
        raise ValueError("请选择一个固件 ZIP，或最多 8 个头环相关文件")
    bundle = Bundle(
        source=paths[0].name if len(paths) == 1 else f"{len(paths)} 个头环文件"
    )
    try:
        if len(paths) == 1 and paths[0].suffix.lower() == ".zip":
            if paths[0].stat().st_size > 32 * 1024 * 1024:
                raise ValueError("头环固件 ZIP 超过 32 MiB")
            bundle.temporary = tempfile.TemporaryDirectory(prefix="ys-headband-")
            from archive_utils import extract_firmware_zip

            paths = extract_firmware_zip(
                paths[0],
                bundle.temporary.name,
                FORMATS,
                max_archive=32 << 20,
                max_total=32 << 20,
                max_member=8 << 20,
            )

        if not paths:
            raise ValueError("固件包中没有可识别的头环固件")
        projects = [p for p in paths if p.suffix.lower() == ".jflash"]
        if len(projects) > 1:
            raise ValueError("发现多个 JFlash 工程，请保留需要的版本后重新导入")
        if projects:
            bundle.project = read_project(projects[0])
            # 单独打开工程时，仅寻找同一目录、同名的应用文件。
            if len(paths) == 1 and bundle.project["applicationName"]:
                related = projects[0].parent / bundle.project["applicationName"]
                if related.is_file() and related.suffix.lower() in FORMATS - {
                    ".jflash"
                }:
                    paths.append(related)
        for path in paths:
            if path.suffix.lower() == ".jflash":
                continue
            if path.suffix.lower() not in FORMATS:
                raise ValueError("不支持的头环包文件：" + path.name)
            image = core.inspect_image(
                path, "0x0" if "boot" in path.stem.lower() else "0x6000"
            )
            if image.kind == "bin":
                candidate = core.Image(
                    image.path, [(0, image.regions[0][1])], image.kind
                )
                try:
                    core.validate_bootloader(candidate)
                except ValueError:
                    pass
                else:
                    image = candidate
            if image.regions[0][0] == 0:
                core.validate_bootloader(image)
                role = "bootloader"
            else:
                core.validate_target(image, "jlink", core.HEADBAND, True)
                role = "application"
            if getattr(bundle, role) is not None:
                raise ValueError(
                    "发现多个同类固件，无法确定烧录版本；请仅保留一个 Bootloader 和一个应用"
                )
            setattr(bundle, role, image)
        if not (bundle.application or bundle.bootloader or bundle.project):
            raise ValueError("没有可识别的头环文件")
        return bundle
    except Exception:
        bundle.close()
        raise
