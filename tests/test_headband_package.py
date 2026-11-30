import tempfile
from pathlib import Path
import struct
import sys
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from intelhex import IntelHex
from headband_package import load_bundle, is_headband_zip


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.boot = self.hex("引导.hex", 0, True)
        self.app = self.hex("应用.hex", 0x6000, False)
        self.project = self.root / "版本.jflash"
        self.project.write_text(
            '[GENERAL]\nTargetIF = 1\nCurrentFile = "C:\\external\\应用.hex"\n[CPU]\nChipName = "Silicon Labs EFR32BG22CxxxF512"\nScriptFile = "untrusted.script"\n[PRODUCTION]\nAutoPerformsErase = 1\n',
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def hex(self, name, start, boot):
        data = bytearray(64)
        struct.pack_into("<II", data, 0, 0x20008000, start + 0x21)
        ih = IntelHex()
        ih.puts(start, bytes(data))
        path = self.root / name
        ih.write_hex_file(str(path))
        return path

    def archive(self, files):
        path = self.root / "头环 固件.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files:
                z.writestr(name, data)
        return path

    def test_zip_components_identified_by_address_and_project_metadata_only(self):
        path = self.archive(
            [
                (f"固件/{p.name}", p.read_bytes())
                for p in (self.app, self.project, self.boot)
            ]
        )
        self.assertTrue(is_headband_zip(path))
        bundle = load_bundle([path])
        try:
            self.assertEqual(bundle.bootloader.regions[0][0], 0)
            self.assertEqual(bundle.application.regions[0][0], 0x6000)
            self.assertEqual(bundle.project["interface"], "SWD")
            self.assertNotIn("ScriptFile", bundle.project)
            extracted = Path(bundle.application.path)
            self.assertTrue(extracted.exists())
        finally:
            bundle.close()
        self.assertFalse(extracted.exists())

    def test_zip_rejects_unsafe_paths_and_windows_aliases(self):
        for name in ("../app.hex", "C:/app.hex", "folder/CON.hex"):
            with self.subTest(name=name):
                path = self.archive([(name, self.app.read_bytes())])
                with self.assertRaises(ValueError):
                    load_bundle([path])

    def test_multiple_applications_are_rejected_without_guessing_version(self):
        other = self.hex("second.hex", 0x6000, False)
        with self.assertRaisesRegex(ValueError, "多个同类"):
            load_bundle([self.boot, self.app, other])

    def test_project_reads_only_same_directory_application(self):
        bundle = load_bundle([self.project])
        try:
            self.assertEqual(bundle.application.path, str(self.app))
        finally:
            bundle.close()
        self.app.unlink()
        bundle = load_bundle([self.project])
        try:
            self.assertIsNone(bundle.application)
        finally:
            bundle.close()

    def test_wrong_project_chip_rejected(self):
        self.project.write_text('ChipName = "STM32F103C8"\nTargetIF = 1')
        with self.assertRaisesRegex(ValueError, "不匹配"):
            load_bundle([self.project, self.app])

    def test_zip_member_size_is_limited_before_extracting(self):
        path = self.archive([("app.hex", b"0" * (8 * 1024 * 1024 + 1))])
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            load_bundle([path])

    def test_esp_bin_zip_keeps_existing_route(self):
        path = self.archive([("bootloader.bin", b"ESP"), ("app.bin", b"ESP")])
        self.assertFalse(is_headband_zip(path))


if __name__ == "__main__":
    unittest.main()
