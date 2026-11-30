"""按 Gecko SDK 4.5.0 的公开 GBL v3 格式生成未签名的应用升级包。

仅支持本工程的无应用签名配置；拒绝超出内部 OTA 槽、无属性表或损坏镜像。
不会包含/更新 Bootloader。格式依据 SDK btl_gbl_format.h；标签顺序与原仓库 GBL 相同。
"""

import argparse
from pathlib import Path
import struct
import zlib

HEADER, APP, PROGRAM, END = 0x03A617EB, 0xF40A0AF4, 0xFD0303FD, 0xFC0404FC
MAGIC = bytes.fromhex("13b779fac925ddb7adf3cfe0f1b614b8")
SLOT_SIZE = 196608


def tag(kind, data):
    return struct.pack("<II", kind, len(data)) + data


def inspect_gbl(data):
    """检查标签边界、顺序、长度及文件 CRC；不代替设备端的镜像验证。"""
    records, offset = [], 0
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError("截断的 GBL 标签")
        kind, length = struct.unpack_from("<II", data, offset)
        offset += 8
        if length > len(data) - offset:
            raise ValueError("GBL 标签长度越界")
        records.append((kind, data[offset : offset + length]))
        offset += length
    if [kind for kind, _ in records] != [HEADER, APP, PROGRAM, END]:
        raise ValueError("不是本工具支持的未签名应用 GBL")
    if records[0][1] != struct.pack("<II", 0x03000000, 0):
        raise ValueError("GBL 版本或类型不受支持")
    if len(records[1][1]) != 28 or len(records[2][1]) < 8 or len(records[3][1]) != 4:
        raise ValueError("GBL 必需字段长度错误")
    if zlib.crc32(data[:-4]) != struct.unpack_from("<I", data, len(data) - 4)[0]:
        raise ValueError("GBL CRC32 不匹配")
    return records


def build_gbl(image, *, address=0x6000, slot_address=0x44000, slot_size=SLOT_SIZE):
    if address != 0x6000 or len(image) < 64 or address + len(image) > slot_address:
        raise ValueError("应用地址/长度错误，或与 OTA 槽重叠")
    stack, reset = struct.unpack_from("<II", image)
    if not 0x20000000 <= stack <= 0x20008000 or stack % 8:
        raise ValueError("应用初始栈指针错误")
    if reset & 1 == 0 or not address <= reset - 1 < address + len(image):
        raise ValueError("应用复位向量错误")
    props = struct.unpack_from("<I", image, 0x34)[0] - address
    if props < 64 or props + 56 > len(image) or image[props : props + 16] != MAGIC:
        raise ValueError("未找到向量表指向的 ApplicationProperties")
    version, signature = struct.unpack_from("<II", image, props + 16)
    if version & 0xFF != 1 or signature != 0:
        raise ValueError("仅支持 ApplicationProperties v1、无应用签名配置")
    payload = image + b"\xff" * (-len(image) % 4)
    data = (
        tag(HEADER, struct.pack("<II", 0x03000000, 0))
        + tag(APP, image[props + 28 : props + 56])
        + tag(PROGRAM, struct.pack("<I", address) + payload)
        + struct.pack("<II", END, 4)
    )
    data += struct.pack("<I", zlib.crc32(data))
    if len(data) > slot_size:
        raise ValueError(f"GBL {len(data)} 字节超过 OTA 槽 {slot_size} 字节；拒绝生成")
    inspect_gbl(data)
    return data


def read_gbl(path):
    with Path(path).open("rb") as stream:
        data = stream.read(SLOT_SIZE + 1)
    if len(data) > SLOT_SIZE:
        raise ValueError("GBL 超过头环升级槽容量")
    image = inspect_gbl(data)[2][1][4:]
    if build_gbl(image) != data:
        raise ValueError("GBL 应用地址、属性或镜像不一致")
    return data, image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = build_gbl(args.image.read_bytes())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(f"PASS: {args.output} ({len(data)} / 196608 bytes), GBL v3 CRC32 checked")


if __name__ == "__main__":
    main()
