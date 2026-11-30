"""AirHand 单应用的串口更新：读取现有分区和启动槽，只写选定应用区。"""

import hashlib
from pathlib import Path
import struct
import zlib

from batch_ota import BatchOtaError, image_identity, MAX_IMAGE_SIZE

APP_OFFSETS = (0x10000, 0x650000)
TABLE_OFFSET, TABLE_SIZE = 0x8000, 0xC00
OTA_OFFSET, OTA_SIZE = 0xE000, 0x2000


def application_info(data):
    """镜像自身的身份用于识别，文件名不能决定芯片或烧录地址。"""
    try:
        _, version = image_identity(data)
    except BatchOtaError:
        return None
    return {"chip": "esp32s3", "version": version, "address": APP_OFFSETS[0]}


def validate_application(data):
    from esptool.bin_image import LoadFirmwareImage

    if not application_info(data) or len(data) > MAX_IMAGE_SIZE:
        raise ValueError("AirHand 应用镜像不匹配或超过应用分区容量")
    image = LoadFirmwareImage("esp32s3", data)
    if image.checksum != image.calculate_checksum() or (
        image.append_digest and image.stored_digest != image.calc_digest
    ):
        raise ValueError("AirHand 应用镜像校验失败，请重新导入完整固件")


def validate_partitions(data):
    if len(data) != TABLE_SIZE:
        raise ValueError("设备分区表读取不完整，未写入固件")
    parts = {}
    ranges = []
    for offset in range(0, len(data), 32):
        record = data[offset : offset + 32]
        magic = struct.unpack_from("<H", record)[0]
        if magic == 0xEBEB:
            if hashlib.md5(data[:offset]).digest() != record[16:32]:
                raise ValueError("设备分区表 MD5 不匹配，未写入固件")
            break
        if record == b"\xff" * 32:
            break
        if magic != 0x50AA:
            raise ValueError("设备分区表无效；首次部署请使用完整固件包")
        _, kind, subtype, address, size, _, flags = struct.unpack("<HBBII16sI", record)
        if (
            not size
            or address < 0x9000
            or address % 4096
            or size % 4096
            or address + size > 0x1000000
        ):
            raise ValueError("设备分区地址超出 AirHand 范围，未写入固件")
        if (
            flags
            or (kind == 0 and subtype not in (0x10, 0x11))
            or (kind, subtype) in parts
        ):
            raise ValueError("设备分区布局不是支持的 AirHand 布局，未写入固件")
        parts[kind, subtype] = (address, size)
        ranges.append((address, address + size))
    ranges.sort()
    if any(end > start for (_, end), (start, _) in zip(ranges, ranges[1:])):
        raise ValueError("设备分区存在重叠，未写入固件")
    expected = {
        (0, 0x10): (APP_OFFSETS[0], MAX_IMAGE_SIZE),
        (0, 0x11): (APP_OFFSETS[1], MAX_IMAGE_SIZE),
        (1, 0): (OTA_OFFSET, OTA_SIZE),
    }
    if any(parts.get(key) != value for key, value in expected.items()):
        raise ValueError("设备应用分区与 AirHand 固件不匹配；首次部署请使用完整固件包")


def selected_application(otadata):
    if len(otadata) != OTA_SIZE:
        raise ValueError("设备启动信息读取不完整，未写入固件")
    entries = [otadata[start : start + 32] for start in (0, 4096)]
    if all(entry == b"\xff" * 32 for entry in entries):
        return APP_OFFSETS[0]
    valid = []
    for entry in entries:
        sequence, _, state, checksum = struct.unpack("<I20sII", entry)
        if sequence == 0xFFFFFFFF or state in (3, 4):
            continue
        # ESP-IDF bootloader_common_ota_select_crc 使用 UINT32_MAX 初始值。
        if sequence == 0 or checksum != zlib.crc32(entry[:4], 0xFFFFFFFF):
            continue
        if state in (0, 1):
            raise ValueError(
                "设备尚有未完成验证的 OTA，请先正常启动设备后再进行串口更新"
            )
        if state not in (2, 0xFFFFFFFF):
            raise ValueError("设备启动状态不受支持，未写入固件")
        valid.append(sequence)
    if not valid:
        raise ValueError("无法确定设备启动槽，未写入固件；可使用完整固件包恢复")
    return APP_OFFSETS[(max(valid) - 1) % 2]


def prepare_serial_update(
    image,
    connection,
    settings,
    work,
    *,
    run,
    selected=None,
    on_line=None,
    cancel_event=None,
    on_address=None,
):
    import universal as core

    if len(image.regions) != 1:
        raise ValueError("AirHand 单应用更新只接受一个完整应用镜像")
    data = image.regions[0][1]
    validate_application(data)
    if settings.get("erase"):
        raise ValueError("AirHand 单应用更新不能整片擦除；首次部署请导入完整固件包")
    # 先校验全部参数；任何参数错误均在进入下载模式之前报告。
    checked = core.Image(image.path, [(APP_OFFSETS[0], data)], "bin")
    core.build_plan(
        "esp", checked, "esp32s3", connection, "", work, esp_settings=settings
    )
    layout = {}
    for name, address, size in (
        ("partition-table", TABLE_OFFSET, TABLE_SIZE),
        ("otadata", OTA_OFFSET, OTA_SIZE),
    ):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("已停止 AirHand 串口更新，未执行后续命令")
        core.check_serial_selection(selected)
        path = Path(work) / (name + ".bin")
        command = core.internal_command("esptool") + [
            "--chip",
            "esp32s3",
            "--port",
            connection,
            "--baud",
            str(settings.get("baud", "460800")),
            "--after",
            "no-reset",
            "read-flash",
            hex(address),
            hex(size),
            str(path),
        ]
        run(command, timeout=45, on_line=on_line, cancel_event=cancel_event)
        layout[name] = path.read_bytes()
        if name == "partition-table":
            validate_partitions(layout[name])
    address = selected_application(layout["otadata"])
    if on_address:
        on_address(address)
    if on_line:
        on_line(
            f"AirHand 串口更新：当前启动槽 app{APP_OFFSETS.index(address)}，写入地址 {hex(address)}；保留 Bootloader、分区表和用户数据。"
        )
    return core.build_plan(
        "esp",
        core.Image(image.path, [(address, data)], "bin"),
        "esp32s3",
        connection,
        "",
        work,
        esp_settings=settings,
    )
