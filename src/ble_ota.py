"""统一蓝牙 OTA 入口：共用文件/发现/日志，按已验证协议选择适配器。"""

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import tempfile

from build_ota_gbl import read_gbl
from sleepmon_package import load_package as load_sleepmon

PROFILE_NAMES = {"headband": "头环", "sleepmon": "SleepMon"}
OTA_SERVICE = "1d14d6ee-fd63-4fa1-bfa4-8f47b42119f0"
EEG_SERVICE = "4880c12c-fdcb-4077-8920-a450d7f9b907"


@dataclass(frozen=True)
class OtaImage:
    source: str
    content: bytes
    profiles: tuple
    version: str
    size: int
    description: str

    @property
    def fingerprint(self):
        return hashlib.sha256(self.content).hexdigest()


def load_image(path):
    path = Path(path)
    limit = 4 << 20 if path.suffix.lower() in (".smpkg", ".zip") else 221184
    if path.stat().st_size > limit:
        raise ValueError("蓝牙 OTA 固件包超过允许大小")
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("蓝牙 OTA 固件包超过允许大小")
    profiles, version, size, descriptions = [], "", 0, []
    # 两种协议共用 GBL 标签，并不能仅按扩展名断定兼容设备。
    # 用同一份快照解析和执行，避免导入期间源文件变化。
    with tempfile.TemporaryDirectory(prefix="ys-ota-import-") as folder:
        staged = Path(folder) / ("image" + path.suffix.lower())
        staged.write_bytes(content)
        if path.suffix.lower() == ".gbl":
            try:
                data, payload = read_gbl(staged)
            except ValueError:
                pass
            else:
                profiles.append("headband")
                size = len(data)
                match = re.search(rb"V\d+\.\d+\.\d+(?:-[A-Za-z0-9]+)?", payload)
                version = match[0].decode() if match else ""
                descriptions.append("头环应用 GBL")
        try:
            package = load_sleepmon(staged)
        except (ValueError, OSError, json.JSONDecodeError) as error:
            if not profiles:
                raise ValueError(f"未找到兼容的蓝牙 OTA 适配器：{error}") from error
        else:
            profiles.append("sleepmon")
            size = len(package.data)
            version = package.version or version
            descriptions.append(
                f"SleepMon {package.compression} · 应用编号 {package.application_version}"
            )
    return OtaImage(
        str(path.resolve()),
        content,
        tuple(profiles),
        version,
        size,
        " / ".join(descriptions) + " · CRC/镜像校验通过",
    )


async def discover():
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=8, return_adv=True)
    rows = []
    for device, advertisement in found.values():
        name = advertisement.local_name or device.name or "未命名蓝牙设备"
        services = {uuid.lower() for uuid in advertisement.service_uuids}
        if name.startswith(("YSFR_", "Motren", "Whale", "SleepMon")) or services & {
            OTA_SERVICE,
            EEG_SERVICE,
        }:
            rows.append(
                {
                    "id": device.address,
                    "name": name,
                    "kind": "蓝牙设备",
                    "ready": True,
                    "target": "连接后核对协议与固件兼容性",
                    "rssi": advertisement.rssi,
                }
            )
    return sorted(rows, key=lambda row: row.get("rssi", -127), reverse=True)


async def read_identity(client):
    from sleepmon_ota import PROTOCOL, read_identity as sleepmon_identity
    from headband_ota import INFO, read_version

    if client.services.get_characteristic(PROTOCOL) is not None:
        return await sleepmon_identity(client)
    if client.services.get_characteristic(INFO) is not None:
        return {
            "profile": "headband",
            "displayProfile": "头环",
            "version": await read_version(client),
        }
    raise ValueError("设备未提供已支持的身份查询协议；不能仅凭 OTA UUID 选择固件")


async def update(args):
    from bleak import BleakClient, BleakScanner
    from sleepmon_ota import update as sleepmon_update
    from headband_ota import update as headband_update

    image = load_image(args.image)
    if not args.version or image.version and args.version != image.version:
        raise ValueError("目标版本缺失或与固件包版本不一致")
    profile = image.profiles[0] if len(image.profiles) == 1 else None
    if profile is None:
        device = await BleakScanner.find_device_by_address(args.address, timeout=12)
        if device is None:
            raise RuntimeError("未发现所选蓝牙设备")
        async with BleakClient(
            device, timeout=15, winrt={"use_cached_services": False}
        ) as client:
            identity = await read_identity(client)
        profile = identity["profile"]
        if profile not in image.profiles:
            raise ValueError("所选设备与固件不兼容")
    print(
        f"ADAPTER {PROFILE_NAMES[profile]} · {image.size} 字节 · SHA256 {hashlib.sha256(image.content).hexdigest()}",
        flush=True,
    )
    report = {
        "startedAt": datetime.now().astimezone().isoformat(),
        "profile": profile,
        "address": args.address,
        "version": args.version,
        "packageSha256": image.fingerprint,
        "source": str(args.image),
        "status": "failed",
    }
    try:
        with tempfile.TemporaryDirectory(prefix="ys-ble-update-") as folder:
            snapshot = Path(folder) / ("firmware" + Path(args.image).suffix.lower())
            snapshot.write_bytes(image.content)
            local = argparse.Namespace(**vars(args))
            local.image = snapshot
            adapters = {"sleepmon": sleepmon_update, "headband": headband_update}
            result = await adapters[profile](local)
            if result is not None:
                report["result"] = result
        report["status"] = (
            "skipped" if report.get("result", {}).get("skipped") else "verified"
        )
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        report["finishedAt"] = datetime.now().astimezone().isoformat()
        if args.report:
            try:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                print("REPORT " + str(args.report), flush=True)
            except OSError as error:
                print("WARNING 无法保存升级日志：" + str(error), flush=True)


def main():
    parser = argparse.ArgumentParser(
        description="统一蓝牙 OTA，自动匹配已支持的设备协议"
    )
    parser.add_argument("image", type=Path, nargs="?")
    parser.add_argument("--address")
    parser.add_argument("--version", default="")
    parser.add_argument("--current")
    parser.add_argument("--expected-system-id", default="")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    if args.inspect:
        if not args.image:
            parser.error("请选择固件包")
        image = load_image(args.image)
        print(
            json.dumps(
                {
                    "profiles": image.profiles,
                    "version": image.version,
                    "size": image.size,
                    "description": image.description,
                    "sha256": image.fingerprint,
                },
                ensure_ascii=True,
            ),
            flush=True,
        )
        return 0
    if not args.image or not args.address:
        parser.error("请选择固件和目标设备")
    try:
        asyncio.run(update(args))
    except Exception as error:
        print("ERROR " + str(error), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
