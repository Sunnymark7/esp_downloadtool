import hashlib
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import airhand_serial as air
import universal as core
from esp_package import load_package
from test_ota import image_bytes


def partition_table():
    entries = [
        (1, 2, 0x9000, 0x5000),
        (1, 0, 0xE000, 0x2000),
        (0, 0x10, 0x10000, 0x640000),
        (0, 0x11, 0x650000, 0x640000),
    ]
    data = b"".join(
        struct.pack("<HBBII16sI", 0x50AA, kind, sub, addr, size, b"test", 0)
        for kind, sub, addr, size in entries
    )
    data += b"\xeb\xeb" + bytes(14) + hashlib.md5(data).digest()
    return data.ljust(air.TABLE_SIZE, b"\xff")


def ota_record(sequence, state=2):
    first = struct.pack("<I", sequence)
    return (
        first + b"\xff" * 20 + struct.pack("<II", state, zlib.crc32(first, 0xFFFFFFFF))
    )


def ota_data(first=None, second=None):
    return (first or b"\xff" * 32).ljust(4096, b"\xff") + (
        second or b"\xff" * 32
    ).ljust(4096, b"\xff")


def valid_application():
    data = bytearray(image_bytes())
    data[1] = 1
    data[23] = 1
    struct.pack_into("<II", data, 24, 0x3C000020, len(data) - 32)
    checksum = 0xEF
    for byte in data[32:]:
        checksum ^= byte
    data.extend(bytes(15) + bytes([checksum]))
    data.extend(hashlib.sha256(data).digest())
    return bytes(data)


class AirHandSerialTests(unittest.TestCase):
    def test_zip_single_application_uses_known_airhand_app_offset(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "airhand.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("firmware.bin", image_bytes())
            package = load_package(path)
            try:
                self.assertEqual(package.settings["chip"], "esp32s3")
                self.assertEqual(package.snapshot().regions[0][0], 0x10000)
            finally:
                package.close()

    def test_active_slot_matches_crc_and_sequence(self):
        self.assertEqual(air.selected_application(ota_data()), 0x10000)
        self.assertEqual(
            air.selected_application(ota_data(ota_record(1), ota_record(2))), 0x650000
        )

        self.assertEqual(
            air.selected_application(ota_data(ota_record(3), ota_record(2))), 0x10000
        )
        self.assertEqual(
            air.selected_application(ota_data(ota_record(1), ota_record(2, 3))), 0x10000
        )
        self.assertEqual(ota_record(1)[-4:], bytes.fromhex("9a984347"))

    def test_incomplete_pending_or_unknown_layout_stops_before_write(self):
        air.validate_partitions(partition_table())
        damaged = bytearray(partition_table())
        damaged[10] ^= 1
        for table in (b"\xff" * air.TABLE_SIZE, bytes(damaged), partition_table()[:-1]):
            with self.assertRaises(ValueError):
                air.validate_partitions(table)
        for metadata in (
            bytes(8192),
            ota_data(ota_record(2, 0)),
            ota_data(ota_record(2, 1)),
        ):
            with self.assertRaises(ValueError):
                air.selected_application(metadata)

    def test_prepare_reads_layout_and_writes_only_selected_slot(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            commands = []

            def run(command, **kwargs):
                commands.append(command)
                path = Path(command[-1])
                path.write_bytes(
                    partition_table()
                    if "partition-table" in path.name
                    else ota_data(ota_record(2))
                )

            data = valid_application()
            image = core.Image("firmware.bin", [(0x10000, data)], "bin")
            plan = air.prepare_serial_update(image, "COM7", {}, work, run=run)
            self.assertEqual(len(commands), 2)
            self.assertTrue(
                all(
                    "read-flash" in command and "no-reset" in command
                    for command in commands
                )
            )
            self.assertEqual(len(plan), 1)
            self.assertIn("write-flash", plan[0])
            self.assertEqual(plan[0][-2], "0x650000")
            self.assertNotIn("erase-flash", plan[0])
            self.assertEqual(Path(plan[0][-1]).read_bytes(), data)

    def test_bad_image_does_not_open_serial(self):
        with tempfile.TemporaryDirectory() as folder:
            from unittest.mock import Mock

            run = Mock()
            with self.assertRaises(Exception):
                air.prepare_serial_update(
                    core.Image("bad.bin", [(0x10000, image_bytes())], "bin"),
                    "COM7",
                    {},
                    folder,
                    run=run,
                )
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
