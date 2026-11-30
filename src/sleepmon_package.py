"""SleepMon YS-AID01 升级包，只解析应用 GBL，不执行包内文件。"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import struct
import zipfile
import zlib

HEADER, APP, PROGRAM, ERASE_PROGRAM, LZ4, END = (
    0x03A617EB,
    0xF40A0AF4,
    0xFE0101FE,
    0xFD0303FD,
    0xFD0505FD,
    0xFC0404FC,
)
ORIGIN, SLOT_START, SLOT_BYTES = 0x6000, 0x3E000, 221184
APP_BYTES = SLOT_START - ORIGIN
MAGIC = bytes.fromhex("13b779fac925ddb7adf3cfe0f1b614b8")


@dataclass(frozen=True)
class SleepMonPackage:
    source: str
    data: bytes
    manifest: dict
    application_version: int
    compression: str

    @property
    def version(self):
        return self.manifest.get("version", "")

    @property
    def sha256(self):
        return hashlib.sha256(self.data).hexdigest()


def lz4_decode(data):
    """Gecko 的 ProgLz4 是原始 LZ4 block；限制解压输出，拒绝越界回溯。"""
    output = bytearray()
    cursor = 0

    def length(initial):
        nonlocal cursor
        size = initial
        if initial == 15:
            while True:
                if cursor >= len(data):
                    raise ValueError("LZ4 长度字段被截断")
                value = data[cursor]
                cursor += 1
                size += value
                if size > APP_BYTES:
                    raise ValueError("LZ4 解压超过应用区容量")
                if value != 255:
                    break
        return size

    while cursor < len(data):
        token = data[cursor]
        cursor += 1
        literals = length(token >> 4)
        if literals > len(data) - cursor or len(output) + literals > APP_BYTES:
            raise ValueError("LZ4 字面量越界")
        output.extend(data[cursor : cursor + literals])
        cursor += literals
        if cursor == len(data):
            if not literals:
                raise ValueError("LZ4 结尾缺少字面量")
            return bytes(output)
        if cursor + 2 > len(data):
            raise ValueError("LZ4 回溯偏移被截断")
        distance = int.from_bytes(data[cursor : cursor + 2], "little")
        cursor += 2
        count = length(token & 15) + 4
        if not distance or distance > len(output) or len(output) + count > APP_BYTES:
            raise ValueError("LZ4 回溯或解压长度越界")
        # 按已存在窗口复制，支持 LZ4 重叠回溯且保持输出有界。
        while count:
            size = min(count, distance)
            start = len(output) - distance
            output.extend(output[start : start + size])
            count -= size
    raise ValueError("LZ4 数据缺少有效结尾")


def inspect_gbl(data):
    if not data or len(data) > SLOT_BYTES or len(data) % 4:
        raise ValueError("SleepMon GBL 须按 4 字节对齐且不超过 221184 字节")
    tags, offset = [], 0
    while offset + 8 <= len(data):
        kind, size = struct.unpack_from("<II", data, offset)
        start = offset
        offset += 8
        if size > len(data) - offset:
            raise ValueError("GBL 标签长度超出文件")
        payload = data[offset : offset + size]
        offset += size
        tags.append((kind, payload))
        if kind == END:
            if size != 4 or struct.unpack("<I", payload)[0] != zlib.crc32(
                data[: start + 8]
            ):
                raise ValueError("GBL END/CRC 校验失败")
            # 历史发布 LZ4 包在 END 后有 1～3 字节 FF 对齐，原样发送，不重算 CRC。
            if len(data) - offset > 3 or data[offset:] != b"\xff" * (
                len(data) - offset
            ):
                raise ValueError("GBL END 后存在不支持的数据")
            break
        if len(tags) > 3:
            raise ValueError("GBL 包含不支持的标签或多个应用")
    if (
        len(tags) != 4
        or [t[0] for t in tags[:2]] != [HEADER, APP]
        or tags[-1][0] != END
    ):
        raise ValueError("请选择仅包含应用的 SleepMon GBL；不支持 Bootloader/SE 更新")
    if tags[0][1] != struct.pack("<II", 0x03000000, 0) or len(tags[1][1]) != 28:
        raise ValueError("GBL 版本、加密/签名形式或应用字段不受支持")
    kind, program = tags[2]
    if kind not in (PROGRAM, ERASE_PROGRAM, LZ4) or len(program) < 8:
        raise ValueError("GBL 程序标签不受支持")
    address = struct.unpack_from("<I", program)[0]
    image = lz4_decode(program[4:]) if kind == LZ4 else program[4:]
    if address != ORIGIN or len(image) < 64 or len(image) > APP_BYTES:
        raise ValueError(
            "SleepMon 应用须位于 0x6000～0x3DFFF，不能覆盖 Bootloader 或升级槽"
        )
    stack, reset = struct.unpack_from("<II", image)
    if (
        not 0x20000000 <= stack <= 0x20008000
        or stack % 8
        or not reset & 1
        or not address <= reset - 1 < address + len(image)
    ):
        raise ValueError("SleepMon 应用向量表不匹配")
    props = struct.unpack_from("<I", image, 0x34)[0] - address
    if props < 64 or props + 56 > len(image) or image[props : props + 16] != MAGIC:
        raise ValueError("GBL 未找到有效的 ApplicationProperties")
    version, signature = struct.unpack_from("<II", image, props + 16)
    if (
        version & 255 != 1
        or signature != 0
        or image[props + 28 : props + 56] != tags[1][1]
    ):
        raise ValueError("GBL 应用属性与镜像不一致，或应用签名形式不受支持")
    app_type, app_version, capabilities = struct.unpack_from("<III", tags[1][1])
    if app_type != 0x20 or capabilities != 0:
        raise ValueError("GBL 应用类型不属于当前 SleepMon 发布配置")
    return app_version, "LZ4" if kind == LZ4 else "未压缩"


def safe_member(name):
    parts = PurePosixPath(name.replace("\\", "/"))
    if (
        parts.is_absolute()
        or not parts.parts
        or ".." in parts.parts
        or ":" in name
        or "\0" in name
        or any(
            PureWindowsPath(part).is_reserved() or part.endswith((".", " "))
            for part in parts.parts
        )
    ):
        raise ValueError("SleepMon 升级包包含不安全路径")
    return str(parts)


def is_sleepmon_package(path):
    if Path(path).stat().st_size > 4 << 20:
        return False
    with zipfile.ZipFile(path) as archive:
        manifests = [
            info for info in archive.infolist() if info.filename == "manifest.json"
        ]
        if not manifests:
            return False
        if len(manifests) != 1 or manifests[0].file_size > 65536:
            raise ValueError("SleepMon manifest 无效或重复")
        manifest = json.loads(archive.read(manifests[0]))
        return isinstance(manifest, dict) and manifest.get("product") == "YS-AID01"


def load_package(path, raw_version=""):
    path = Path(path)
    if path.stat().st_size > 4 << 20:
        raise ValueError("SleepMon 升级包超过允许大小")
    if path.suffix.lower() == ".gbl":
        with path.open("rb") as stream:
            data = stream.read(SLOT_BYTES + 1)
        manifest = {
            "product": "YS-AID01",
            "layout": "internal-216k",
            "hardware_revision": "V01",
            "protocol_major": 1,
            "protocol_minor": 3,
            "version": raw_version,
        }
    else:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 64 or sum(i.file_size for i in entries) > 2 << 20:
                raise ValueError("SleepMon ZIP 内容数量或尺寸超限")
            files = {}
            for info in entries:
                name = safe_member(info.filename)
                key = name.casefold()
                if (
                    key in files
                    or stat.S_ISLNK(info.external_attr >> 16)
                    or info.flag_bits & 1
                ):
                    raise ValueError("SleepMon ZIP 不支持重复名、链接或加密文件")
                files[key] = info
            info = files.get("manifest.json")
            if info is None or info.file_size > 65536:
                raise ValueError("SleepMon 包缺少有效 manifest.json")
            manifest = json.loads(archive.read(info))
            if (
                not isinstance(manifest, dict)
                or manifest.get("product") != "YS-AID01"
                or manifest.get("layout") != "internal-216k"
            ):
                raise ValueError("升级包不匹配 SleepMon YS-AID01 / internal-216k")
            firmware = manifest.get("firmware")
            if not isinstance(firmware, str) or Path(firmware).suffix.lower() != ".gbl":
                raise ValueError("manifest 缺少 GBL 文件路径")
            info = files.get(safe_member(firmware).casefold())
            if info is None or info.file_size > SLOT_BYTES:
                raise ValueError("manifest 引用的 GBL 缺失或超过升级槽容量")
            data = archive.read(info)
            digest = manifest.get("sha256")
            if (
                not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
                or digest.lower() != hashlib.sha256(data).hexdigest()
            ):
                raise ValueError("SleepMon GBL SHA-256 不匹配")
            if "firmware_bytes" in manifest and (
                type(manifest["firmware_bytes"]) is not int
                or manifest["firmware_bytes"] != len(data)
            ):
                raise ValueError("manifest 固件长度不匹配")
            if not isinstance(manifest.get("version"), str) or not manifest["version"]:
                raise ValueError("manifest 缺少目标版本")
    app_version, compression = inspect_gbl(data)
    if "application_version" in manifest and (
        type(manifest["application_version"]) is not int
        or manifest["application_version"] != app_version
    ):
        raise ValueError("manifest 应用编号与 GBL 不匹配")
    if (
        not isinstance(manifest.get("version"), str)
        or len(manifest["version"].encode("utf-8")) > 16
        or any(ord(c) < 32 for c in manifest["version"])
    ):
        raise ValueError("目标固件版本须为不超过 16 字节的有效字符串")
    if "hardware_revision" in manifest and (
        not isinstance(manifest["hardware_revision"], str)
        or not manifest["hardware_revision"]
    ):
        raise ValueError("manifest 硬件版本无效")
    protocol = [manifest.get(key) for key in ("protocol_major", "protocol_minor")]
    if any(value is not None for value in protocol) and any(
        type(value) is not int or not 0 <= value <= 255 for value in protocol
    ):
        raise ValueError("manifest 协议主次版本必须成对提供")
    return SleepMonPackage(
        str(path.resolve()), data, manifest, app_version, compression
    )
