import json
import os
import subprocess
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import universal as core
from esp_package import load_package


class EspPackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def package(self, files):
        path = self.root / "firmware.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        return path

    def test_manifest_keeps_every_segment_and_settings(self):
        manifest = {
            "flash_files": {
                "0x0": "boot.bin",
                "0x8000": "part.bin",
                "0x10000": "app.bin",
            },
            "flash_settings": {
                "flash_mode": "dio",
                "flash_freq": "80m",
                "flash_size": "16MB",
            },
            "extra_esptool_args": {"chip": "esp32s3"},
        }
        path = self.package(
            {
                "flasher_args.json": json.dumps(manifest),
                "boot.bin": b"boot",
                "part.bin": b"part",
                "app.bin": b"app",
            }
        )
        package = load_package(path)
        try:
            self.assertEqual(
                [a for a, _ in package.snapshot().regions], [0, 0x8000, 0x10000]
            )
            self.assertEqual(package.settings["chip"], "esp32s3")
            commands = core.build_plan(
                "esp",
                package.snapshot(),
                "esp32s3",
                "COM1",
                "",
                self.root,
                esp_settings=package.settings,
            )
            self.assertEqual(len(commands), 1)
            self.assertIn("80m", commands[0])
            self.assertNotIn("erase-flash", commands[0])
        finally:
            package.close()

    def test_missing_manifest_member_is_rejected_instead_of_partial_flash(self):
        path = self.package(
            {
                "flasher_args.json": json.dumps(
                    {"flash_files": {"0": "boot.bin", "65536": "missing.bin"}}
                ),
                "boot.bin": b"boot",
            }
        )
        with self.assertRaisesRegex(ValueError, "缺失"):
            load_package(path)

    def test_manifest_cannot_read_external_file(self):
        secret = self.root / "external.bin"
        secret.write_bytes(b"external-only")
        path = self.package(
            {
                "flasher_args.json": json.dumps({"flash_files": {"0": str(secret)}}),
                "other.bin": b"inside",
            }
        )
        with self.assertRaises(ValueError):
            load_package(path)

    def test_uppercase_extensionless_flash_args_preserves_address(self):
        path = self.package(
            {"FLASH_ARGS": b"0x10000 firmware.bin\n", "firmware.bin": b"test"}
        )
        package = load_package(path)
        try:
            self.assertEqual(package.snapshot().regions, [(0x10000, b"test")])
        finally:
            package.close()

    def test_portable_absolute_reference_matches_only_archive_member(self):
        path = self.package(
            {
                "flasher_args.json": json.dumps(
                    {"flash_files": {"0": "C:\\old-computer\\app.bin"}}
                ),
                "app.bin": b"inside",
            }
        )
        package = load_package(path)
        try:
            self.assertEqual(package.snapshot().regions, [(0, b"inside")])
        finally:
            package.close()

    def test_overlap_and_unsafe_zip_path_rejected(self):
        for files in (
            {
                "flasher_args.json": json.dumps(
                    {"flash_files": {"0": "app.bin", "1": "other.bin"}}
                ),
                "app.bin": b"aaaa",
                "other.bin": b"bbbb",
            },
            {"../app.bin": b"x"},
            {"app.bin:stream": b"x"},
        ):
            with self.subTest(files=list(files)):
                with self.assertRaises(ValueError):
                    load_package(self.package(files))

    def test_inferred_boot_address_uses_chip_library_not_fixed_zero(self):
        for chip_id, offset in ((0, 0x1000), (9, 0), (23, 0x2000)):
            header = bytearray(32)
            header[0] = 0xE9
            struct.pack_into("<H", header, 12, chip_id)
            package = load_package(
                self.package(
                    {
                        "bootloader.bin": bytes(header),
                        "partitions.bin": b"part",
                        "firmware.bin": b"app",
                    }
                )
            )
            try:
                self.assertEqual(package.entries[0].address, offset)
            finally:
                package.close()

    def test_esp_zip_with_debug_elf_is_not_misrouted_as_headband(self):
        from headband_package import is_headband_zip

        path = self.package(
            {
                "flasher_args.json": json.dumps({"flash_files": {"0": "app.bin"}}),
                "app.bin": b"app",
                "app.elf": b"debug",
            }
        )
        self.assertFalse(is_headband_zip(path))
        self.assertFalse(is_headband_zip(path, prefer_headband=True))
        raw = self.package({"firmware.bin": b"\xe9" + bytes(31)})
        self.assertFalse(is_headband_zip(raw, prefer_headband=True))

    def test_application_only_bin_cannot_inherit_zero_address(self):
        image = b"\xe9" + bytes(31) + b"\x32\x54\xcd\xab" + bytes(100)
        with self.assertRaisesRegex(ValueError, "不能写到 0x0"):
            load_package(self.package({"firmware.bin": image}))
        package = load_package(
            self.package(
                {
                    "flasher_args.json": json.dumps(
                        {"flash_files": {"0x10000": "firmware.bin"}}
                    ),
                    "firmware.bin": image,
                }
            )
        )
        try:
            self.assertEqual(package.snapshot().regions, [(0x10000, image)])
        finally:
            package.close()

    def test_cancel_cli_terminates_worker_without_success(self):
        cancelled = threading.Event()
        with self.assertRaises(InterruptedError):
            core.run_cli(
                [
                    sys.executable,
                    "-c",
                    "import time;print('READY',flush=True);time.sleep(10)",
                ],
                timeout=5,
                on_line=lambda line: cancelled.set(),
                cancel_event=cancelled,
            )

    @unittest.skipUnless(os.name == "nt", "Windows 作业对象")
    def test_cli_timeout_also_terminates_child_holding_the_output_pipe(self):
        import psutil

        script = (
            "import subprocess,sys,time; "
            "child=subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)']); "
            "print(child.pid, flush=True); time.sleep(5)"
        )
        children = []
        with self.assertRaises(TimeoutError):
            core.run_cli(
                [sys.executable, "-c", script],
                timeout=1,
                on_line=lambda line: children.append(psutil.Process(int(line))),
            )
        self.assertEqual(len(children), 1)
        children[0].wait(timeout=1)
        self.assertFalse(children[0].is_running())

    @unittest.skipUnless(os.name == "nt", "Windows 作业对象")
    def test_windows_releases_cli_when_the_controller_exits_unexpectedly(self):
        import psutil
        import time

        pid_file = self.root / "pid.txt"
        child_code = "import os,time; print(os.getpid(),flush=True); time.sleep(12)"
        controller_code = (
            f"import sys; sys.path.insert(0,{str(Path(core.__file__).parent)!r}); "
            "from pathlib import Path; from universal import run_cli; "
            f"run_cli([sys.executable,'-c',{child_code!r}],on_line=Path({str(pid_file)!r}).write_text)"
        )
        child = None
        with subprocess.Popen(
            [sys.executable, "-c", controller_code],
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as controller:
            try:
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline:
                    if pid_file.is_file() and (pid := pid_file.read_text()):
                        child = psutil.Process(int(pid))
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(child, "测试进程未启动")
                controller.kill()
                controller.wait(timeout=2)
                child.wait(timeout=2)
                self.assertFalse(child.is_running())
            finally:
                if child and child.is_running():
                    child.kill()
                if controller.poll() is None:
                    controller.kill()


if __name__ == "__main__":
    unittest.main()
