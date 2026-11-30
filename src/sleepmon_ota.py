"""SleepMon BLE 协议适配；不改固件、不修改 Bootloader，不盲目重发写入块。"""

import asyncio
import struct
import time

from sleepmon_package import load_package

CONTROL = "1f3e1f2b-cc1f-4f33-b2ca-b400ef9f1cfe"
RESPONSE = "9920f603-a947-4fdd-8b96-f78ddd8f9ae9"
STATUS = "a30f97b4-8669-4d45-8532-42a55c3b9db1"
PROTOCOL = "d75dc178-9166-4ba7-84e0-bc75df5c06f0"
OTA_CONTROL = "f7bf3564-fb6d-4e53-88a4-5e37e0326063"
OTA_DATA = "984227f3-34fc-4045-a5d0-2c581f81a153"


def standard_uuid(number):
    return "0000" + number + "-0000-1000-8000-00805f9b34fb"


async def read(client, uuid):
    return bytes(await asyncio.wait_for(client.read_gatt_char(uuid), 8))


async def read_identity(client):
    result = {"profile": "sleepmon", "displayProfile": "SleepMon"}
    for key, number in (
        ("name", "2a00"),
        ("model", "2a24"),
        ("version", "2a26"),
        ("hardware", "2a27"),
        ("systemId", "2a23"),
    ):
        value = await read(client, standard_uuid(number))
        if key == "systemId":
            if len(value) != 8 or value in (bytes(8), b"\xff" * 8):
                raise ValueError("设备缺少有效 System ID，未开始升级")
            result[key] = value.hex()
        else:
            result[key] = value.decode("utf-8").rstrip("\0 ")
    protocol = await read(client, PROTOCOL)
    if (
        len(protocol) != 8
        or protocol[0] != 1
        or struct.unpack_from("<H", protocol, 2)[0] != 1
        or result["model"] != "YS-AID01"
    ):
        raise ValueError("设备不是支持的 SleepMon YS-AID01 协议")
    result["protocolMajor"], result["protocolMinor"] = protocol[:2]
    return result


def check_identity(identity, manifest, expected_system_id=""):
    if identity["model"] != manifest["product"]:
        raise ValueError("固件产品型号与设备不匹配，未开始升级")
    if (
        expected_system_id
        and identity["systemId"].lower() != expected_system_id.lower()
    ):
        raise ValueError("System ID 与所选设备不一致，未开始升级")
    if (
        manifest.get("hardware_revision")
        and identity["hardware"] != manifest["hardware_revision"]
    ):
        raise ValueError("固件硬件版本与设备不匹配，未开始升级")
    if "protocol_major" in manifest and (
        identity["protocolMajor"],
        identity["protocolMinor"],
    ) != (manifest["protocol_major"], manifest["protocol_minor"]):
        raise ValueError("固件要求的设备协议版本不匹配，未开始升级")


async def write(client, uuid, data):
    try:
        await asyncio.wait_for(client.write_gatt_char(uuid, data, response=True), 10)
    except asyncio.TimeoutError as error:
        raise RuntimeError(
            "蓝牙确认写超时；已停止发送，未重传数据块。请重新连接后从头升级。"
        ) from error


class Commands:
    def __init__(self, client):
        self.client = client
        self.request_id = 0
        self.pending = {}

    def receive(self, _, data):
        if len(data) < 5 or data[0] != 1 or len(data) != 5 + data[4]:
            return
        future = self.pending.get((data[1], data[2]))
        if future and not future.done():
            if data[3]:
                future.set_exception(
                    RuntimeError(
                        f"设备拒绝命令 0x{data[1]:02X}，业务结果 0x{data[3]:02X}"
                    )
                )
            else:
                future.set_result(bytes(data[5:]))

    async def __aenter__(self):
        await asyncio.wait_for(self.client.start_notify(RESPONSE, self.receive), 8)
        return self

    async def __aexit__(self, *_):
        if self.client.is_connected:
            try:
                await asyncio.wait_for(self.client.stop_notify(RESPONSE), 3)
            except Exception:
                pass

    async def command(self, code):
        self.request_id = (self.request_id + 1) & 255
        key = code, self.request_id
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        try:
            await write(self.client, CONTROL, bytes((1, code, self.request_id, 0)))
            return await asyncio.wait_for(future, 6)
        finally:
            self.pending.pop(key, None)
            if future.done() and not future.cancelled():
                future.exception()
            else:
                future.cancel()


async def preflight(client):
    async with Commands(client) as commands:
        await commands.command(0x31)
        for _ in range(20):
            status = await read(client, STATUS)
            if len(status) != 16 or status[0] != 1:
                raise ValueError("设备状态数据无效，未开始升级")
            if not struct.unpack_from("<H", status, 1)[0] & 1:
                break
            await asyncio.sleep(0.1)
        else:
            raise ValueError("设备尚未停止采集，未开始升级")
        for attempt in range(6):
            battery = await commands.command(0x22)
            if len(battery) != 8 or battery[0] != 1:
                raise ValueError("设备电量数据无效，未开始升级")
            flags, mv, percent, age = (
                battery[1],
                int.from_bytes(battery[2:4], "little"),
                battery[4],
                int.from_bytes(battery[6:8], "little"),
            )
            if flags & 3 == 3 and 0 < mv < 65535 and percent <= 100 and age <= 90:
                if mv <= 3200:
                    raise ValueError("设备电压不高于 3.2 V，请充电后再升级")
                return {"millivolts": mv, "percent": percent, "ageSeconds": age}
            if attempt < 5:
                await asyncio.sleep(2)
        raise ValueError("未取得新鲜有效电量，未开始升级；请恢复供电后重试")


async def update(args, *, package=None):
    from bleak import BleakClient, BleakScanner

    package = package or load_package(args.image, args.version)
    if not package.version or package.version != args.version:
        raise ValueError("目标版本缺失或与升级包不一致，未连接设备")
    expected = getattr(args, "expected_system_id", "") or ""
    device = await BleakScanner.find_device_by_address(args.address, timeout=12)
    if device is None:
        raise RuntimeError("未发现所选蓝牙设备，请开机并释放其他客户端连接")
    options = {"timeout": 15, "winrt": {"use_cached_services": False}}
    before = None
    acked = 0
    phase = "核对设备"
    try:
        async with BleakClient(device, **options) as client:
            before = await read_identity(client)
            check_identity(before, package.manifest, expected)
            print(
                f"IDENTITY SleepMon · {before['name']} · {before['version']} · System ID {before['systemId']}",
                flush=True,
            )
            if before["version"] == package.version:
                print(f"SKIPPED 设备已是目标版本 {package.version}；未写入", flush=True)
                return {
                    "before": before,
                    "after": before,
                    "skipped": True,
                    "ackedBytes": 0,
                }
            for uuid in (OTA_CONTROL, OTA_DATA):
                characteristic = client.services.get_characteristic(uuid)
                if characteristic is None or "write" not in characteristic.properties:
                    raise ValueError("设备不支持带应答的蓝牙 OTA 写入，未开始升级")
            chunk = min(244, client.mtu_size - 3) // 4 * 4
            if chunk < 4:
                raise ValueError("协商 MTU 无法发送对齐数据块，未开始升级")
            battery = await preflight(client)
            print(
                f"PREFLIGHT 已停采 · {battery['millivolts']} mV · {battery['percent']}% · {package.compression} · {chunk} 字节/块",
                flush=True,
            )
            phase = "BEGIN"
            await write(client, OTA_CONTROL, b"\x00")
            phase = "固件传输"
            last_progress = -1
            for offset in range(0, len(package.data), chunk):
                await write(client, OTA_DATA, package.data[offset : offset + chunk])
                acked = min(offset + chunk, len(package.data))
                percent = acked * 100 // len(package.data)
                if percent != last_progress:
                    print(f"OTA {percent}% ({acked}/{len(package.data)})", flush=True)
                    last_progress = percent
            phase = "END"
            # END 应答完成才主动断开；不发送当前集成未支持的 04 命令。
            await write(client, OTA_CONTROL, b"\x03")
    except Exception as error:
        raise RuntimeError(
            f"{phase}失败，已确认 {acked}/{len(package.data)} 字节：{error}"
        ) from error
    print("WAITING FOR REBOOT · 已断开，等待安装并读回同一设备版本", flush=True)
    deadline = time.monotonic() + 90
    last_error = "设备尚未重新广播"
    while time.monotonic() < deadline:
        try:
            device = await BleakScanner.find_device_by_address(args.address, timeout=5)
            if device is not None:
                async with BleakClient(device, **options) as client:
                    after = await read_identity(client)
                    check_identity(after, package.manifest, before["systemId"])
                    if after["version"] == package.version:
                        print(
                            f"PASS: 已读回同一设备版本 {package.version}，System ID {after['systemId']}",
                            flush=True,
                        )
                        return {
                            "before": before,
                            "after": after,
                            "ackedBytes": acked,
                            "battery": battery,
                        }
                    last_error = f"仍读到旧版本 {after['version']}"
        except Exception as error:
            last_error = str(error)
        await asyncio.sleep(2)
    raise RuntimeError(
        f"固件已发送，尚未确认安装成功：{last_error}；请重新开机后读取版本，勿把传输完成当作升级成功"
    )
