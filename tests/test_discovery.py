import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import universal as core
import probe_discovery as scan
import vendor_tools
from device_diagnostics import diagnostic_rows, driver_status, install_summary
from driver_manager import (
    driver_install_args,
    install_driver,
    setup_log_tail,
    stage_driver,
)


def raw_usb(family="jlink", problem=0, service="WinUSB", serial="000123"):
    vidpid = {
        "jlink": "1366&PID_0101",
        "stlink": "0483&PID_3748",
        "wch": "1A86&PID_7522",
    }[family]
    return {
        "instance": "USB\\VID_" + vidpid + "\\" + serial,
        "hardwareId": "",
        "name": family,
        "problem": problem,
        "service": service,
        "class": "USB",
    }


class DiscoveryTests(unittest.TestCase):
    def test_vendor_path_survives_backend_switch_and_corrupt_preferences(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            setting = root / "config" / "vendor-tools.json"
            jlink = root / "custom JLink.exe"
            jlink.touch()
            cube = root / "custom Cube.exe"
            cube.touch()
            with patch.object(vendor_tools, "tool_settings_path", return_value=setting):
                vendor_tools.remember_tool("jlink", jlink)
                vendor_tools.remember_tool("stm32", cube)
                self.assertEqual(vendor_tools.find_tool("jlink"), str(jlink.resolve()))
                self.assertEqual(vendor_tools.find_tool("stm32"), str(cube.resolve()))
                setting.write_text("{invalid", encoding="utf-8")
                self.assertEqual(vendor_tools.tool_settings(), {})
                vendor_tools.remember_tool("jlink", jlink)
                self.assertEqual(vendor_tools.find_tool("jlink"), str(jlink.resolve()))

    def test_multiple_physical_ports_require_selection_and_native_usb_is_diagnosed(
        self,
    ):
        rows = [
            {"id": "COM1", "kind": "串口", "physical": False},
            {"id": "COM7", "kind": "串口", "physical": True},
            {"id": "COM8", "kind": "串口", "physical": True},
        ]
        self.assertIsNone(core.automatic_device(rows))
        self.assertEqual(core.automatic_device(rows[:-1])["id"], "COM7")
        self.assertEqual(
            core.automatic_device(rows + [{"id": "stlink:123", "kind": "ST-Link SWD"}])[
                "id"
            ],
            "stlink:123",
        )
        usb = raw_usb()
        usb["instance"] = "USB\\VID_303A&PID_1001\\SERIAL"
        usb["service"] = ""
        usb["problem"] = 28
        found = scan.merge_usb([], [usb], {})
        self.assertEqual(found[0]["family"], "espusb")
        self.assertIn("esp", found[0]["backends"])

    def test_usb_without_sdk_or_driver_stays_visible_but_cannot_flash(self):
        for problem in (0, 28, 10):
            rows = scan.merge_usb(
                [], [raw_usb(problem=problem, service="" if problem else "WinUSB")], {}
            )
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0]["ready"])
            self.assertTrue(core.device_matches(rows[0], "jlink"))
            with self.assertRaises(ValueError):
                core.connection_for_device(rows, rows[0]["id"], "jlink")
            self.assertTrue(rows[0]["id"].startswith("pnp:"))

    def test_missing_serial_driver_is_visible_even_if_windows_class_is_ports(self):
        usb = raw_usb("wch", problem=28, service="")
        usb["class"] = "Ports"
        rows = scan.merge_usb([], [usb], {})
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["ready"])
        self.assertIn("esp", rows[0]["backends"])

    def test_composite_uart_is_not_counted_as_jlink_debug_probe(self):
        self.assertEqual(scan.merge_usb([], [raw_usb(service="usbser")], {}), [])
        self.assertFalse(
            core.device_matches(
                {"id": "COM5", "kind": "串口", "name": "JLink CDC UART"}, "jlink"
            )
        )

    def test_exact_padded_serial_merges_sdk_and_usb_without_suffix_match(self):
        row = {
            "id": "123",
            "family": "jlink",
            "usbSerial": "123",
            "kind": "J-Link SWD",
            "ready": True,
        }
        rows = scan.merge_usb([row], [raw_usb()], {})
        self.assertEqual(len(rows), 1)
        self.assertIn("usbInstance", rows[0])
        rows = scan.merge_usb([dict(row)], [raw_usb(serial="9123")], {})
        self.assertEqual(len(rows), 2)

    def test_system_problem_overrides_stale_sdk_ready_status(self):
        row = {
            "id": "123",
            "family": "jlink",
            "usbSerial": "123",
            "kind": "J-Link SWD",
            "ready": True,
        }
        rows = scan.merge_usb([row], [raw_usb(problem=28, service="")], {})
        self.assertFalse(rows[0]["ready"])
        self.assertIn("28", rows[0]["target"])

    def test_composite_probe_merges_by_real_parent_and_keeps_other_probes_distinct(
        self,
    ):
        parent = raw_usb(service="usbccgp")
        child = dict(raw_usb(service="jlink"), parent=parent["instance"])
        child["instance"] = (
            child["instance"].split("\\000123")[0] + "&MI_02\\6&158F21CE&0&0002"
        )
        uart = dict(child, service="JLinkCDC", problem=28, **{"class": "Ports"})
        uart["instance"] = child["instance"].replace("MI_02", "MI_00")
        second = raw_usb(serial="000321", problem=52, service="")
        rows = scan.merge_usb(
            [scan.jlink_row("123", "J-Link")],
            [parent, child, uart, second],
            {"jlink": "found"},
        )
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["ready"])
        self.assertEqual(rows[0]["usbInstance"], child["instance"])
        self.assertEqual(rows[1]["driverProblem"], 52)

    def test_ch340_family_uses_supported_ids_and_matches_com_port(self):
        usb = raw_usb("wch", serial="5&123&0&3", service="CH341SER_A64")
        usb["name"] = "USB-SERIAL CH340K (COM16)"
        self.assertEqual(scan.usb_family(usb), "ch340")
        self.assertEqual(
            scan.usb_family(
                dict(usb, instance=usb["instance"].replace("7522", "55D3"))
            ),
            "wch",
        )
        rows = scan.merge_usb(
            [
                {
                    "id": "COM16",
                    "kind": "串口",
                    "name": "CH340K",
                    "family": "ch340",
                    "ready": True,
                }
            ],
            [usb],
            {},
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["usbInstance"], usb["instance"])
        self.assertIn("COM16", driver_status({"devices": rows}, "ch340"))

    def test_jlink_uart_does_not_count_as_swd_ready(self):
        self.assertIn(
            "未检测到",
            driver_status(
                {
                    "devices": [
                        {
                            "id": "COM10",
                            "family": "jlink",
                            "kind": "串口",
                            "ready": True,
                        }
                    ]
                },
                "jlink",
            ),
        )

    def test_stlink_missing_optional_usb_interface_does_not_hide_debug_probe(self):
        parent = raw_usb("stlink", service="usbccgp")
        dev_id = parent["instance"].split("\\000123")[0]
        debug = dict(
            raw_usb("stlink"),
            instance=dev_id + "&MI_00\\CHILD",
            parent=parent["instance"],
        )
        bridge = dict(debug, instance=dev_id + "&MI_01\\BRIDGE", problem=28, service="")
        probe = dict(
            scan.jlink_row("123", "ST-Link"), kind="ST-Link SWD", family="stlink"
        )
        rows = scan.merge_usb([probe], [parent, debug, bridge], {})
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ready"])
        self.assertEqual(rows[0]["usbInstance"], debug["instance"])

    def test_stlink_backend_connection_uses_port_swd_and_serial_separately(self):
        row = {
            "id": "ABC123",
            "kind": "ST-Link SWD",
            "backends": ["pyocd", "stm32"],
            "connections": {"pyocd": "ABC123", "stm32": "stlink:ABC123"},
            "ready": True,
        }
        self.assertFalse(core.device_matches(row, "commander"))
        self.assertEqual(core.connection_for_device([row], "ABC123", "pyocd"), "ABC123")
        identifier = core.connection_for_device([row], "ABC123", "stm32")
        self.assertEqual(
            core.stm32_connection(identifier), ["-c", "port=SWD", "sn=ABC123"]
        )
        self.assertEqual(
            core.probe_command("stm32", "", identifier, "cube.exe"),
            ["cube.exe", "-c", "port=SWD", "sn=ABC123"],
        )
        with self.assertRaises(ValueError):
            core.stm32_connection("stlink:ABC\nBAD")

    def test_missing_external_program_is_not_ready_even_when_usb_works(self):
        row = {
            "id": "123",
            "backends": ["jlink"],
            "ready": True,
            "missingTools": ["jlink"],
        }
        with self.assertRaisesRegex(ValueError, "缺少"):
            core.connection_for_device([row], "123", "jlink")
        rows = diagnostic_rows(
            {"devices": [dict(row, name="J-Link")], "tools": {}, "usb": []}
        )
        self.assertEqual(
            next(r for r in rows if r["name"] == "J-Link")["state"], "接口可用，缺组件"
        )

    def test_one_probe_plugin_failure_does_not_hide_other_families(self):
        broken = MagicMock()
        broken.get_all_connected_probes.side_effect = OSError("driver missing")
        good = MagicMock()
        probe = types.SimpleNamespace(unique_id="DAP-ID", description="CMSIS-DAP")
        good.get_all_connected_probes.return_value = [probe]
        with patch(
            "pyocd.probe.aggregator.PROBE_CLASSES", {"stlink": broken, "cmsisdap": good}
        ):
            rows = scan.collect_pyocd()
        self.assertTrue(
            any(
                r.get("connections", {}).get("pyocd") == "cmsisdap:DAP-ID" for r in rows
            )
        )
        self.assertTrue(
            any(not r["id"] and "driver missing" in r["name"] for r in rows)
        )

    def test_missing_pyocd_does_not_prevent_serial_or_usb_diagnostics(self):
        serial = {"id": "COM8", "kind": "串口", "name": "UART"}
        with patch.object(scan, "find_tool", return_value=""), patch.object(
            scan, "find_jlink_dll", return_value=""
        ), patch.object(scan, "collect_serial", return_value=[serial]), patch.object(
            scan, "collect_pyocd", side_effect=ImportError("missing pyocd")
        ), patch.object(
            scan, "collect_jlink", return_value=[]
        ), patch.object(
            scan, "present_usb_devices", return_value=[raw_usb(problem=28, service="")]
        ):
            snapshot = scan.discover()
        self.assertIn(serial, snapshot["devices"])
        self.assertTrue(any(r.get("driverProblem") == 28 for r in snapshot["devices"]))

    def test_stlink_latest_driver_product_id_is_recognized(self):
        row = raw_usb("stlink")
        row["instance"] = row["instance"].replace("3748", "3757")
        self.assertEqual(scan.usb_family(row), "stlink")

    def test_isolated_response_requires_own_marker_not_sdk_noise(self):
        data = {"devices": [{"id": "COM1"}], "tools": {}}
        with patch.object(
            core, "run_cli", return_value="SDK log\n" + scan.MARKER + json.dumps(data)
        ):
            self.assertEqual(core.discovery_snapshot(), data)
        with patch.object(core, "run_cli", return_value="SDK log without result"):
            with self.assertRaises(RuntimeError):
                core.discovery_snapshot()

    def test_crashed_probe_component_preserves_usb_and_serial_results(self):
        def crashed(*args, on_line, **kwargs):
            on_line(
                scan.MARKER
                + json.dumps({"pendingSource": "pyOCD", "devices": [{"id": "COM7"}]})
            )
            raise RuntimeError("3221225477")

        with patch.object(core, "run_cli", side_effect=crashed):
            rows = core.discovery_snapshot()["devices"]
        self.assertEqual(rows[0]["id"], "COM7")
        self.assertIn("pyOCD", rows[1]["name"])

    def test_vendor_fallback_only_reports_supported_interfaces(self):
        with patch.object(
            scan,
            "vendor_output",
            return_value="J-Link[0]: Connection: USB, Serial number: 69409821, ProductName: J-Link CE, Nickname: <not set>",
        ):
            self.assertEqual(
                scan.collect_jlink_commander("JLink.exe")[0]["id"], "69409821"
            )
        with patch.object(
            scan, "vendor_output", return_value="ST-LINK SN : 002A003333\n"
        ) as output:
            self.assertEqual(
                scan.collect_stlink_cube("Cube.exe")[0]["backends"], ["stm32"]
            )
            output.assert_called_once_with(["Cube.exe", "-l"])

    def test_vendor_fallback_adds_missing_second_probe_without_duplicating_first(self):
        first = scan.jlink_row("123", "First")
        second = scan.jlink_row("456", "Second")
        with patch.object(
            scan,
            "present_usb_devices",
            return_value=[raw_usb(), raw_usb(serial="000456")],
        ), patch.object(
            scan,
            "find_tool",
            side_effect=lambda key, _: "JLink.exe" if key == "jlink" else "",
        ), patch.object(
            scan, "find_jlink_dll", return_value="JLink_x64.dll"
        ), patch.object(
            scan, "collect_serial", return_value=[]
        ), patch.object(
            scan, "collect_jlink", return_value=[first]
        ), patch.object(
            scan, "collect_pyocd", return_value=[]
        ), patch.object(
            scan, "collect_jlink_commander", return_value=[first, second]
        ) as fallback:
            result = scan.discover()
        fallback.assert_called_once_with("JLink.exe")
        self.assertEqual(
            [(row["id"], row["ready"]) for row in result["devices"]],
            [("123", True), ("456", True)],
        )

    def test_custom_install_and_dll_paths_work_without_developer_machine_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "RenamedCommander.exe"
            executable.touch()
            dll = root / "JLink_x64.dll"
            dll.touch()
            with patch.object(
                vendor_tools, "registry_directories", return_value=[]
            ), patch.object(vendor_tools.shutil, "which", return_value=None):
                self.assertEqual(
                    vendor_tools.find_tool("jlink", str(executable)),
                    str(executable.resolve()),
                )
                self.assertEqual(vendor_tools.find_jlink_dll(str(executable)), str(dll))
        versions = [
            Path("SEGGER/JLink_V9.9/JLink.exe"),
            Path("SEGGER/JLink_V9.10/JLink.exe"),
        ]
        self.assertEqual(
            sorted(versions, key=vendor_tools.version_key)[-1], versions[1]
        )

    def test_driver_staging_uses_unique_directories_and_reverifies_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            first = stage_driver("jlink", directory)
            (first / "unlisted.inf").write_text("should never install")
            second = stage_driver("jlink", directory)
            self.assertNotEqual(first, second)
            self.assertFalse((second / "unlisted.inf").exists())

    def test_install_result_never_claims_device_ready_and_preserves_reboot(self):
        self.assertIn("预安装", install_summary(0, "jlink"))
        self.assertIn("重启", install_summary(3010, "stlink"))
        self.assertIn("CH340", install_summary(0, "ch340"))
        with self.assertRaises(RuntimeError):
            install_summary(5, "jlink")
        self.assertEqual(
            driver_install_args(Path("C:/驱动 Driver's Folder")),
            ["/add-driver", str(Path("C:/驱动 Driver's Folder/*.inf")), "/install"],
        )

    def test_install_log_only_reads_new_entries_from_windows_log(self):
        with tempfile.TemporaryDirectory(prefix="Ys 驱动's ") as directory:
            log = Path(directory) / "setupapi.dev.log"
            log.write_bytes("历史日志\n".encode("utf-16"))
            offset = log.stat().st_size
            with log.open("ab") as stream:
                stream.write("安装错误 0x52\n".encode("utf-16-le"))
            self.assertEqual(setup_log_tail(log, offset), "安装错误 0x52\n")
            bundle = stage_driver("ch340", directory)
            self.assertTrue((bundle / "CH341SER.CAT").is_file())

    @unittest.skipUnless(os.name == "nt", "Windows 安装入口")
    def test_install_requests_native_uac_and_preserves_reboot_code(self):
        with tempfile.TemporaryDirectory(prefix="驱动 安装 ") as directory:
            root = Path(directory)
            pnputil = root / "System32" / "pnputil.exe"
            pnputil.parent.mkdir()
            pnputil.touch()
            shell, kernel = MagicMock(), MagicMock()

            def launch(pointer):
                info = pointer._obj
                self.assertEqual(info.verb, "runas")
                self.assertEqual(info.file, str(pnputil))
                self.assertIn('"' + str(root / "*.inf") + '"', info.parameters)
                self.assertNotIn("/reboot", info.parameters)
                info.process = 5
                return True

            def get_exit_code(handle, pointer):
                pointer._obj.value = 3010
                return True

            shell.ShellExecuteExW.side_effect = launch
            kernel.WaitForSingleObject.return_value = 0
            kernel.GetExitCodeProcess.side_effect = get_exit_code
            with patch.dict(os.environ, {"SystemRoot": directory}), patch(
                "device_diagnostics.platform_info",
                return_value={"nativeArchitecture": "AMD64"},
            ), patch("driver_manager.stage_driver", return_value=root), patch(
                "driver_manager.ctypes.WinDLL", side_effect=[shell, kernel]
            ):
                result = install_driver("ch340")
            self.assertEqual(result["exitCode"], 3010)
            self.assertIn("需要重启", result["message"])
            self.assertIn(
                "PnPUtil 返回代码：3010",
                Path(result["log"]).read_text(encoding="utf-8"),
            )
            kernel.CloseHandle.assert_called_once_with(5)


if __name__ == "__main__":
    unittest.main()
