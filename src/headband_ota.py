"""向明确指定的头环写入应用 GBL，再重连核对固件版本；不更新 Bootloader。

需要 Python 3.10+ 和 bleak。升级期间请关闭占用该头环的采集软件。
单块写入失败立即中止，不能重传不确定是否已写入的块，以免破坏顺序偏移。
"""

import argparse
import asyncio
from pathlib import Path
import time

from build_ota_gbl import read_gbl

CONTROL = "7812a8f6-515a-4698-8bdc-a751b65c8e2c"
INFO = "e314c2f5-d144-4ede-b52b-57f8646aeef6"
OTA_CONTROL = "f7bf3564-fb6d-4e53-88a4-5e37e0326063"
OTA_DATA = "984227f3-34fc-4045-a5d0-2c581f81a153"


async def read_version(client):
    if client.services.get_characteristic(INFO) is None:
        raise RuntimeError(
            "缺少应用版本查询特征；此旧固件需先通过 SWD/J-Link 有线部署匹配固件"
        )
    result = asyncio.get_running_loop().create_future()

    def receive(_, data):
        if (
            len(data) >= 2
            and data[0] == 1
            and 0 < data[1] <= 11
            and len(data) >= 2 + data[1]
        ):
            if not result.done():
                try:
                    version = bytes(data[2 : 2 + data[1]]).decode("ascii")
                except UnicodeDecodeError:
                    result.set_exception(ValueError("头环返回了无效的版本字符串"))
                else:
                    result.set_result(version)

    await asyncio.wait_for(client.start_notify(INFO, receive), 5)
    try:
        await write_response(client, CONTROL, b"\x22")
        return await asyncio.wait_for(result, 5)
    finally:
        if result.done() and not result.cancelled():
            result.exception()
        else:
            result.cancel()
        if client.is_connected:
            try:
                await asyncio.wait_for(client.stop_notify(INFO), 3)
            except Exception:
                # 连接由调用方关闭，清理通知失败不覆盖已收到的版本或原始读错。
                pass


async def write_response(client, uuid, data):
    try:
        await asyncio.wait_for(client.write_gatt_char(uuid, data, response=True), 10)
    except asyncio.TimeoutError as error:
        raise RuntimeError("头环未应答蓝牙写入；已停止发送，未重传数据块") from error


async def update(args):
    from bleak import BleakClient, BleakScanner

    data, image = read_gbl(args.image)
    if args.version.encode("ascii") not in image:
        raise ValueError("目标版本字符串不在应用镜像中")
    device = await BleakScanner.find_device_by_address(args.address, timeout=10)
    if device is None:
        raise RuntimeError("未发现指定头环，请开机并关闭其他采集连接")
    started = time.monotonic()
    async with BleakClient(
        device, timeout=20, winrt={"use_cached_services": False}
    ) as client:
        for uuid in (OTA_CONTROL, OTA_DATA):
            characteristic = client.services.get_characteristic(uuid)
            if characteristic is None or "write" not in characteristic.properties:
                raise RuntimeError(
                    "此头环缺少支持应答写入的 BLE OTA 特征；需先通过 SWD/J-Link 有线部署匹配固件，未写入"
                )
        before = await read_version(client)
        print(
            f"CONNECTED {device.address}: {before} -> {args.version}, {len(data)} bytes",
            flush=True,
        )
        if args.current and before != args.current:
            raise ValueError(f"当前版本 {before} 与预期 {args.current} 不同，未写入")
        if before == args.version:
            raise ValueError("设备已是目标版本，未写入")
        chunk = min(244, max(4, ((client.mtu_size - 3) // 4) * 4))
        await write_response(client, OTA_CONTROL, b"\x00")
        last_progress = -1
        for offset in range(0, len(data), chunk):
            await write_response(client, OTA_DATA, data[offset : offset + chunk])
            progress = min(100, (offset + chunk) * 100 // len(data))
            if progress // 5 != last_progress:
                print(
                    f"OTA {progress}% ({min(offset + chunk, len(data))}/{len(data)})",
                    flush=True,
                )
                last_progress = progress // 5
        try:
            await write_response(client, OTA_CONTROL, b"\x03")
        except Exception:
            # 安装阶段可能先关闭连接；只有后续读回目标版本才报告成功。
            if client.is_connected:
                raise
    print("WAITING FOR REBOOT", flush=True)
    deadline = time.monotonic() + 45
    last_error = None
    while time.monotonic() < deadline:
        try:
            device = await BleakScanner.find_device_by_address(args.address, timeout=5)
            if device is None:
                continue
            async with BleakClient(
                device, timeout=10, winrt={"use_cached_services": False}
            ) as client:
                actual = await read_version(client)
                if actual == args.version:
                    print(
                        f"PASS: OTA installed and read back {actual}; elapsed {time.monotonic()-started:.1f}s",
                        flush=True,
                    )
                    return
                last_error = f"读回旧版本 {actual}"
        except Exception as error:
            last_error = str(error)
        await asyncio.sleep(1)
    raise RuntimeError(f"没有确认升级成功：{last_error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--address", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--current", help="写入前必须匹配的当前版本")
    asyncio.run(update(parser.parse_args()))


if __name__ == "__main__":
    main()
