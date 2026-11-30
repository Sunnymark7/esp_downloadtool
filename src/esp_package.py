"""ESP ZIP 解析与多文件快照；统一供普通模式和开发者模式使用。"""

from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
import json
import shlex
import tempfile

from archive_utils import extract_firmware_zip
import universal as core


@dataclass
class Entry:
    path: str
    address: int
    role: str = "固件"


@dataclass
class EspPackage:
    source: str
    entries: list = field(default_factory=list)
    settings: dict = field(default_factory=dict)
    temporary: object = None

    def close(self):
        if self.temporary:
            self.temporary.cleanup()
            self.temporary = None

    def snapshot(self):
        regions = []
        for entry in self.entries:
            regions.extend(core.inspect_image(entry.path, hex(entry.address)).regions)
        image = core.combine_images(self.source, regions)
        core.validate_target(image, "esp", "")
        return image


def role_for(path):
    name = Path(path).name.lower()
    if "bootloader" in name:
        return "Bootloader"
    if "partition" in name:
        return "分区表"
    if "boot_app0" in name:
        return "启动数据"
    return "应用固件"


def load_package(path):
    package = EspPackage(
        str(Path(path).resolve()),
        temporary=tempfile.TemporaryDirectory(prefix="ys-esp-"),
    )
    try:
        files = extract_firmware_zip(
            path, package.temporary.name, {".bin", ".json", ".txt", ".config"}
        )
        bins = [p for p in files if p.suffix.lower() == ".bin"]
        root = Path(package.temporary.name).resolve()

        def resolve_file(base, name):
            # 工程可引用旧电脑的绝对路径，但只会匹配包内同名文件，绝不读取外部文件。
            candidate = (base / str(name)).resolve()
            if candidate.is_relative_to(root) and candidate in bins:
                return candidate
            basename = PureWindowsPath(str(name)).name.casefold()
            matches = [p for p in bins if p.name.casefold() == basename]
            if len(matches) != 1:
                raise ValueError("清单中的固件缺失或同名冲突：" + basename)
            return matches[0]

        manifests = [p for p in files if p.name.casefold() == "flasher_args.json"]
        if len(manifests) > 1:
            raise ValueError("包中有多个烧录清单，请保留需要的版本")
        if manifests:
            manifest = manifests[0]
            data = json.loads(manifest.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("烧录清单应为 JSON 对象")
            flash_files = data.get("flash_files")
            if not isinstance(flash_files, dict) or not flash_files:
                raise ValueError("烧录清单中没有有效 flash_files")
            settings = data.get("flash_settings", {})
            package.settings = dict(settings) if isinstance(settings, dict) else {}
            extra = data.get("extra_esptool_args", {})
            if isinstance(extra, dict) and extra.get("chip"):
                package.settings["chip"] = extra["chip"]
            if "baud" in data:
                package.settings["baud"] = str(data["baud"])
            for offset, filename in flash_files.items():
                file = resolve_file(manifest.parent, filename)
                package.entries.append(
                    Entry(str(file), int(str(offset), 0), role_for(file))
                )
        else:
            args = [
                p
                for p in files
                if p.name.casefold()
                in {"flash_args", "flash_args.txt", "download.config"}
            ]
            if len(args) > 1:
                raise ValueError("包中有多个烧录参数文件")
            if args:
                tokens = shlex.split(
                    args[0].read_text(encoding="utf-8-sig"), posix=False
                )
                for index in range(len(tokens) - 1):
                    value, filename = tokens[index].strip("\"'"), tokens[
                        index + 1
                    ].strip("\"'")
                    try:
                        address = int(value, 0)
                    except ValueError:
                        continue
                    if filename.lower().endswith(".bin"):
                        file = resolve_file(args[0].parent, filename)
                        package.entries.append(
                            Entry(str(file), address, role_for(file))
                        )
            else:
                if len(bins) == 1:
                    from airhand_serial import application_info

                    with bins[0].open("rb") as stream:
                        airhand = application_info(stream.read(336))
                    package.entries = [
                        Entry(
                            str(bins[0]),
                            airhand["address"] if airhand else 0,
                            role_for(bins[0]),
                        )
                    ]
                    if airhand:
                        package.settings["chip"] = airhand["chip"]
                elif bins:
                    from esptool.targets import CHIP_DEFS

                    boot = [p for p in bins if role_for(p) == "Bootloader"]
                    if len(boot) != 1:
                        raise ValueError("多文件 ZIP 需要明确的烧录地址清单")
                    header = boot[0].read_bytes()[:24]
                    chip_id = int.from_bytes(header[12:14], "little")
                    chips = [
                        (name, chip)
                        for name, chip in CHIP_DEFS.items()
                        if getattr(chip, "IMAGE_CHIP_ID", None) == chip_id
                    ]
                    if len(header) < 24 or header[0] != 0xE9 or len(chips) != 1:
                        raise ValueError(
                            "无法识别引导程序地址，请提供 flasher_args.json"
                        )
                    name, chip = chips[0]
                    package.settings["chip"] = name
                    offsets = {
                        "Bootloader": chip.BOOTLOADER_FLASH_OFFSET,
                        "分区表": 0x8000,
                        "启动数据": 0xE000,
                        "应用固件": 0x10000,
                    }
                    roles = [role_for(p) for p in bins]
                    if len(set(roles)) != len(roles):
                        raise ValueError("包中有多份同类固件，无法确定烧录版本")
                    package.entries = [
                        Entry(str(p), offsets[role_for(p)], role_for(p)) for p in bins
                    ]
        if not package.entries:
            raise ValueError("ZIP 中没有可烧录的 BIN 或地址清单")
        package.entries.sort(key=lambda entry: entry.address)
        package.snapshot()  # 导入时即校验范围与重叠，全部通过才替换当前集合。
        return package
    except Exception:
        package.close()
        raise
