import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import patch, AsyncMock
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import sleepmon_package as package
import sleepmon_ota as ota
import ble_ota


def fixture_gbl(compressed=False):
    image = bytearray(256)
    struct.pack_into("<II", image, 0, 0x20008000, 0x6081)
    struct.pack_into("<I", image, 0x34, 0x6040)
    image[64:80] = package.MAGIC
    struct.pack_into("<II", image, 80, 1, 0)
    struct.pack_into("<III", image, 92, 0x20, 98, 0)
    image[160:174] = b"1.0.72-idname\0"
    payload = b"\xf0\xf1" + image if compressed else image
    kind = package.LZ4 if compressed else package.PROGRAM

    def tag(kind, body):
        return struct.pack("<II", kind, len(body)) + body

    data = (
        tag(package.HEADER, struct.pack("<II", 0x03000000, 0))
        + tag(package.APP, image[92:120])
        + tag(kind, struct.pack("<I", 0x6000) + payload)
        + struct.pack("<II", package.END, 4)
    )
    data += struct.pack("<I", zlib.crc32(data))
    return data + b"\xff" * (-len(data) % 4)


def make_package(folder, *, compressed=False, manifest_values=None, members=None):
    data = fixture_gbl(compressed)
    manifest = {
        "product": "YS-AID01",
        "version": "1.0.72-idname",
        "firmware": "firmware.gbl",
        "sha256": hashlib.sha256(data).hexdigest(),
        "firmware_bytes": len(data),
        "application_version": 98,
        "layout": "internal-216k",
        "hardware_revision": "V01",
        "protocol_major": 1,
        "protocol_minor": 3,
        "allowed_source_versions": ["not-the-current-version"],
    }
    manifest.update(manifest_values or {})
    path = Path(folder) / "SleepMon 升级.smpkg"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("firmware.gbl", data)
        for name, content in (members or {}).items():
            archive.writestr(name, content)
    return path


class PackageTests(unittest.TestCase):
    def test_plain_and_lz4_packages_preserve_original_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            for compressed in (False, True):
                path = make_package(folder, compressed=compressed)
                image = package.load_package(path)
                self.assertEqual(image.version, "1.0.72-idname")
                self.assertEqual(image.application_version, 98)
                self.assertEqual(image.data, fixture_gbl(compressed))
                generic = ble_ota.load_image(path)
                self.assertEqual(generic.profiles, ("sleepmon",))
                self.assertEqual(generic.version, image.version)

    def test_manifest_and_archive_errors_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            for values in (
                {"sha256": "0" * 64},
                {"application_version": 99},
                {"layout": "internal-192k"},
                {"product": "other"},
                {"firmware": "../firmware.gbl"},
                {"protocol_minor": None},
                {"firmware_bytes": 1},
                {"version": "a" * 17},
            ):
                with self.subTest(values=values):
                    with self.assertRaises(ValueError):
                        package.load_package(
                            make_package(folder, manifest_values=values)
                        )
            for members in ({"../outside.gbl": b"x"}, {"FIRMWARE.GBL": b"x"}):
                with self.assertRaises(ValueError):
                    package.load_package(make_package(folder, members=members))

    def test_corrupt_gbl_and_lz4_are_rejected(self):
        for compressed in (False, True):
            data = bytearray(fixture_gbl(compressed))
            data[100] ^= 1
            with self.assertRaises(ValueError):
                package.inspect_gbl(data)
        for data in (b"", b"\xf0\xff", b"\x00\x00\x00", b"\x00\x01\x00"):
            with self.assertRaises(ValueError):
                package.lz4_decode(data)

    def test_raw_gbl_is_supported_but_version_must_be_given_before_upgrade(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "app.gbl"
            path.write_bytes(fixture_gbl())
            image = ble_ota.load_image(path)
            self.assertEqual(image.profiles, ("sleepmon",))
            self.assertEqual(image.version, "")


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def scenario(
        self,
        *,
        data_failure=False,
        voltage=4000,
        sid_after=None,
        sid_expected="",
        hardware="V01",
        same_version=False
    ):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = make_package(temporary.name)
        calls, sessions = [], []

        class Client:
            def __init__(self, *args, **kwargs):
                self.services = self
                self.mtu_size = 247
                self.is_connected = True
                self.number = len(sessions)
                sessions.append(self)
                self.data_calls = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                self.is_connected = False
                calls.append(("disconnect", self.number))

            def get_characteristic(self, uuid):
                return types.SimpleNamespace(properties=["write"])

            async def read_gatt_char(self, uuid):
                data = {
                    ota.standard_uuid("2a00"): b"SleepMon8B",
                    ota.standard_uuid("2a24"): b"YS-AID01",
                    ota.standard_uuid("2a26"): (
                        b"1.0.72-idname"
                        if self.number or same_version
                        else b"1.0.71-idname"
                    ),
                    ota.standard_uuid("2a27"): hardware.encode(),
                    ota.standard_uuid("2a23"): bytes.fromhex(
                        sid_after if self.number and sid_after else "88ba74fffe1ac98b"
                    ),
                    ota.PROTOCOL: bytes.fromhex("010301009f410000"),
                    ota.STATUS: b"\x01" + bytes(15),
                }
                return data[uuid]

            async def start_notify(self, uuid, receive):
                self.receive = receive

            async def stop_notify(self, uuid):
                pass

            async def write_gatt_char(self, uuid, data, response):
                self_outer.assertTrue(response)
                calls.append((uuid, bytes(data)))
                if uuid == ota.CONTROL:
                    payload = (
                        struct.pack("<BBHBBH", 1, 3, voltage, 80, 0, 1)
                        if data[1] == 0x22
                        else b""
                    )
                    self.receive(
                        None, bytes((1, data[1], data[2], 0, len(payload))) + payload
                    )
                if uuid == ota.OTA_DATA:
                    self.data_calls += 1
                    if data_failure:
                        raise RuntimeError("simulated write failure")

        self_outer = self
        args = argparse.Namespace(
            image=path,
            address="88:BA:74:1A:C9:8B",
            version="1.0.72-idname",
            expected_system_id=sid_expected,
            report=None,
            current=None,
        )
        with patch("bleak.BleakClient", Client), patch(
            "bleak.BleakScanner.find_device_by_address",
            new=AsyncMock(return_value=types.SimpleNamespace(address=args.address)),
        ), patch.object(ota.asyncio, "sleep", new=AsyncMock()):
            if data_failure or voltage <= 3200 or sid_expected or hardware != "V01":
                with self.assertRaises((RuntimeError, ValueError)):
                    await ota.update(args)
                self.assertNotIn((ota.OTA_CONTROL, b"\x03"), calls)
                if data_failure:
                    self.assertEqual(sum(uuid == ota.OTA_DATA for uuid, _ in calls), 1)
                else:
                    self.assertNotIn((ota.OTA_CONTROL, b"\x00"), calls)
            elif sid_after:
                from unittest.mock import Mock

                with patch.object(
                    ota,
                    "time",
                    types.SimpleNamespace(monotonic=Mock(side_effect=[0, 1, 100])),
                ):
                    with self.assertRaisesRegex(RuntimeError, "尚未确认安装成功"):
                        await ota.update(args)
            else:
                result = await ota.update(args)
                if same_version:
                    self.assertTrue(result["skipped"])
                    self.assertFalse(any(uuid == ota.OTA_CONTROL for uuid, _ in calls))
                else:
                    self.assertEqual(
                        result["after"]["systemId"], result["before"]["systemId"]
                    )
                    self.assertEqual(
                        b"".join(data for uuid, data in calls if uuid == ota.OTA_DATA),
                        fixture_gbl(),
                    )
                    self.assertLess(
                        calls.index((ota.OTA_CONTROL, b"\x03")),
                        calls.index(("disconnect", 0)),
                    )
        return calls

    async def test_success_requires_same_identity_and_version_after_disconnect(self):
        await self.scenario()

    async def test_failed_data_block_is_not_retried_and_never_sends_end(self):
        await self.scenario(data_failure=True)

    async def test_low_battery_and_wrong_hardware_or_identity_never_send_begin(self):
        await self.scenario(voltage=3100)
        await self.scenario(hardware="V02")
        await self.scenario(sid_expected="88ba74fffe1ac994")

    async def test_readback_from_different_device_is_not_success(self):
        await self.scenario(sid_after="88ba74fffe1ac994")

    async def test_already_current_version_skips_without_sending_begin(self):
        await self.scenario(same_version=True)


if __name__ == "__main__":
    unittest.main()
