import asyncio
import struct
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import universal as u
import headband_ota as ota
from intelhex import IntelHex
from build_ota_gbl import build_gbl, MAGIC


def valid_gbl():
    image = bytearray(256)
    struct.pack_into("<II", image, 0, 0x20008000, 0x6081)
    struct.pack_into("<I", image, 0x34, 0x6040)
    image[64:80] = MAGIC
    struct.pack_into("<II", image, 80, 1, 0)
    image[160:170] = b"V1.0.6-imu"
    return build_gbl(bytes(image))


class UniversalTests(unittest.TestCase):
    def test_truncated_elf_program_segment_is_rejected(self):
        path = self.root / "app.elf"
        header = (
            b"\x7fELF\x01\x01\x01"
            + bytes(9)
            + struct.pack("<HHIIIIIHHHHHH", 2, 40, 1, 0, 52, 0, 0, 52, 32, 1, 0, 0, 0)
        )

        def write_elf(size):
            path.write_bytes(
                header
                + struct.pack("<IIIIIIII", 1, 84, 0x6000, 0x6000, size, size, 5, 4)
                + b"test"
            )

        write_elf(4)
        self.assertEqual(u.inspect_image(path).regions, [(0x6000, b"test")])
        write_elf(4096)
        with self.assertRaisesRegex(ValueError, "程序段越过文件末尾"):
            u.inspect_image(path)

    def test_serial_port_reuse_by_other_hardware_is_rejected(self):
        selected = {
            "id": "COM10",
            "kind": "串口",
            "hardwareId": "USB VID:PID=1234:5678 SER=A",
        }
        with patch("probe_discovery.collect_serial", return_value=[selected]):
            u.check_serial_selection(selected)
        changed = dict(
            selected, hardwareId=selected["hardwareId"].replace("SER=A", "SER=B")
        )
        for found in ([], [changed]):
            with patch("probe_discovery.collect_serial", return_value=found):
                with self.assertRaisesRegex(ValueError, "重新扫描"):
                    u.check_serial_selection(selected)

    def test_pyocd_must_not_write_to_partial_serial_match(self):
        from types import SimpleNamespace

        wrong = SimpleNamespace(unique_id="AB12345")
        target = SimpleNamespace(unique_id="123")
        self.assertEqual(u.exact_pyocd_probes(lambda _: [wrong], "stlink:123"), [])
        self.assertEqual(
            u.exact_pyocd_probes(lambda _: [wrong, target], "stlink:123"), [target]
        )
        self.assertEqual(u.exact_pyocd_probes(lambda _: [wrong]), [])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def image(self, regions):
        path = self.root / "固件.hex"
        ih = IntelHex()
        for a, d in regions:
            ih.puts(a, d)
        ih.write_hex_file(str(path))
        return u.inspect_image(path)

    def test_bundled_drivers_stage_without_installing(self):
        from driver_manager import stage_driver

        for name in ("stlink", "jlink"):
            staged = stage_driver(name, self.root)
            self.assertTrue(list(staged.rglob("*.inf")))
            self.assertTrue(list(staged.rglob("*.cat")))
            self.assertTrue((staged / "NOTICE.txt").is_file())

    def boot_image(self, address=0, size=64):
        data = bytearray(size)
        if size >= 8:
            struct.pack_into("<II", data, 0, 0x20008000, 0x21)
        return u.Image("boot.bin", [(address, bytes(data))], "bin")

    def test_initial_headband_plan_writes_boot_then_app_with_verification(self):
        app = self.image([(0x6000, b"abcd")])
        exe = self.root / "JLink.exe"
        exe.touch()
        u.build_headband_plan(
            app, u.HEADBAND, "123", str(exe), self.root, bootloader=self.boot_image()
        )
        script = (self.root / "program.jlink").read_text()
        self.assertLess(
            script.index("verifybin"),
            script.index("loadfile", script.index("verifybin")),
        )
        self.assertIn("0x0", script)
        self.assertIn("0x6000", script)
        self.assertEqual(script.count("verifybin"), 2)
        self.assertNotIn("erase", script.lower())

    def test_regular_headband_plan_does_not_include_bootloader(self):
        app = self.image([(0x6000, b"abcd")])
        exe = self.root / "JLink.exe"
        exe.touch()
        u.build_headband_plan(app, u.HEADBAND, "123", str(exe), self.root)
        script = (self.root / "program.jlink").read_text()
        self.assertEqual(script.count("loadfile"), 1)
        self.assertIn("0x6000", script)
        self.assertNotIn(" 0x0\n", script)

    def test_bootloader_refuses_application_or_ota_overlap(self):
        for boot in (
            self.boot_image(0x6000),
            self.boot_image(0, 0x6001),
            self.boot_image(0, 4),
        ):
            with self.assertRaises(ValueError):
                u.validate_bootloader(boot)
        invalid = self.boot_image()
        invalid.regions[0] = (0, b"\xff" * 64)
        with self.assertRaises(ValueError):
            u.validate_bootloader(invalid)

    def test_detected_target_uses_handshake_not_selected_jlink_part(self):
        self.assertEqual(
            u.detected_target("commander", "Part Number : EFR32BG22C224F512GM32"),
            u.HEADBAND,
        )
        self.assertEqual(
            u.detected_target("esp", "Chip type: ESP32-S3 (QFN56)"), "esp32s3"
        )
        self.assertEqual(
            u.detected_target("jlink", 'Device "STM32F103C8" selected'), ""
        )

    def test_sparse_hex_preserves_addresses_without_gigantic_padding(self):
        image = self.image([(0x6000, b"abcd"), (0x20000000, b"ram")])
        self.assertEqual(image.regions, [(0x6000, b"abcd"), (0x20000000, b"ram")])

    def test_headband_boundaries_and_chip_checks(self):
        for address in [0, 0x5FFF, 0x44000]:
            with self.assertRaises(ValueError):
                u.validate_target(
                    self.image([(address, b"1234")]), "jlink", u.HEADBAND, True
                )
        image = self.image([(0x6000, b"1234")])
        u.validate_target(image, "jlink", u.HEADBAND, True)
        with self.assertRaises(ValueError):
            u.validate_target(image, "jlink", "STM32F103C8", True)

    def test_jlink_plan_verifies_each_region_without_full_erase(self):
        image = self.image([(0x6000, b"abcd"), (0x7000, b"efgh")])
        exe = self.root / "jlink.exe"
        exe.write_bytes(b"test")
        plan = u.build_plan(
            "jlink", image, u.HEADBAND, "123", str(exe), self.root, True
        )
        text = (self.root / "program.jlink").read_text()
        self.assertEqual(text.count("verifybin"), 2)
        self.assertNotIn("erase", text.lower())
        self.assertIn("-SelectEmuBySN", plan[0])
        self.assertIn("123", plan[0])

    def test_bin_requires_address_and_hex_checksum_rejected(self):
        p = self.root / "app.bin"
        p.write_bytes(b"123")
        with self.assertRaises(ValueError):
            u.inspect_image(p)
        p = self.root / "bad.hex"
        p.write_text(":040000003132333400\n:00000001FF\n")
        with self.assertRaises(Exception):
            u.inspect_image(p)

    def test_target_must_be_explicit_and_script_injection_rejected(self):
        image = self.image([(0x6000, b"abcd")])
        for target in ["auto", "Cortex_M", "device\nr\nerase"]:
            with self.assertRaises(ValueError):
                u.validate_target(image, "jlink", target)

    def test_flash_uses_validated_snapshot(self):
        image = self.image([(0x8000000, b"abcd")])
        Path(image.path).write_text("modified")
        exe = self.root / "stm.exe"
        exe.touch()
        plan = u.build_plan("stm32", image, "", "SWD", str(exe), self.root)
        self.assertEqual(u.inspect_image(plan[0][4]).regions, image.regions)

    def test_stc_rejects_unsafe_origin(self):
        with self.assertRaises(ValueError):
            u.build_plan(
                "stc", self.image([(0x8000000, b"abcd")]), "auto", "COM1", "", self.root
            )

    def test_ota_rejects_corrupt_package_before_bluetooth(self):
        p = self.root / "app.gbl"
        p.write_bytes(valid_gbl()[:-1] + b"0")
        from bleak import BleakScanner

        with patch.object(
            BleakScanner, "find_device_by_address", new_callable=AsyncMock
        ) as scan:
            with self.assertRaises(ValueError):
                asyncio.run(
                    ota.update(
                        types.SimpleNamespace(
                            image=p, version="V1.0.6-imu", address="test"
                        )
                    )
                )
            scan.assert_not_called()


class OtaProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_version_notification_with_invalid_ascii_fails_explicitly(self):
        class Client:
            is_connected = True

            def __init__(self):
                self.services = self

            def get_characteristic(self, _):
                return True

            async def start_notify(self, _, callback):
                self.callback = callback

            async def write_gatt_char(self, *args, **kwargs):
                self.callback(None, b"\x01\x01\xff")

            async def stop_notify(self, _):
                raise RuntimeError("disconnect during cleanup")

        with self.assertRaisesRegex(ValueError, "无效的版本字符串"):
            await ota.read_version(Client())

    async def scenario(self, fail=False, after="V1.0.6-imu"):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "app.gbl"
        path.write_bytes(valid_gbl())
        calls = []

        class Client:
            def __init__(self, *a, **kw):
                self.mtu_size = 23
                self.is_connected = True
                self.services = self

            def get_characteristic(self, uuid):
                return types.SimpleNamespace(properties=["write"])

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def write_gatt_char(self, uuid, data, response):
                calls.append((uuid, bytes(data), response))
                if fail and uuid == ota.OTA_DATA:
                    raise RuntimeError("write failed")

        from bleak import BleakScanner

        versions = AsyncMock(side_effect=["V1.0.5-imu", after])
        with patch("bleak.BleakClient", Client), patch.object(
            BleakScanner,
            "find_device_by_address",
            new_callable=AsyncMock,
            return_value=types.SimpleNamespace(address="test"),
        ), patch.object(ota, "read_version", versions):
            args = types.SimpleNamespace(
                image=path, version="V1.0.6-imu", address="test", current=None
            )
            if fail:
                with self.assertRaises(RuntimeError):
                    await ota.update(args)
                self.assertNotIn((ota.OTA_CONTROL, b"\x03", True), calls)
            else:
                await ota.update(args)
                self.assertEqual(versions.await_count, 2)
                self.assertEqual(
                    b"".join(d for uuid, d, _ in calls if uuid == ota.OTA_DATA),
                    path.read_bytes(),
                )
                self.assertEqual(calls[-1], (ota.OTA_CONTROL, b"\x03", True))

    async def test_ota_success_requires_version_readback(self):
        await self.scenario()

    async def test_failed_chunk_does_not_install(self):
        await self.scenario(fail=True)


if __name__ == "__main__":
    unittest.main()
