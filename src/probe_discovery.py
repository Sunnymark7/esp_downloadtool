"""隔离进程内枚举下载器，各来源独立失败，USB 身份与可调用接口分别报告。"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from vendor_tools import find_tool, find_jlink_dll
from windows_devices import present_usb_devices

MARKER = "YS_DISCOVERY_JSON:"
SWD_FAMILIES = {"jlink", "stlink", "cmsisdap"}


def notice(source, error):
    return {
        "id": "",
        "kind": "提示",
        "name": source + "：" + str(error),
        "target": "",
        "ready": False,
    }


def usb_family(device):
    identity = (device.get("instance", "") + " " + device.get("hardwareId", "")).upper()
    name = device.get("name", "").lower()
    if "VID_1366" in identity or "j-link" in name:
        return "jlink"
    if (
        re.search(r"VID_0483&PID_(374[4-BDEF]|375[2-57])", identity)
        or "st-link" in name
        or "stlink" in name
    ):
        return "stlink"
    if "cmsis-dap" in name or "daplink" in name:
        return "cmsisdap"
    if re.search(r"VID_(?:1A86&PID_(?:752[23]|5523|E523)|4348&PID_5523)\b", identity):
        return "ch340"
    if "VID_1A86" in identity:
        return "wch"
    if "VID_10C4&PID_EA60" in identity:
        return "cp210x"
    if "VID_303A" in identity:
        return "espusb"
    if "VID_0403" in identity:
        return "ftdi"
    return ""


def collect_serial():
    from serial.tools import list_ports

    return [
        {
            "id": p.device,
            "kind": "串口",
            "name": p.description or p.device,
            "target": "待握手识别",
            "backends": ["esp", "stc", "stm32"],
            "ready": True,
            "connections": {"stm32": p.device},
            "usbSerial": p.serial_number or "",
            "hardwareId": p.hwid,
            "physical": p.vid is not None,
            "transport": (
                "USB"
                if p.vid is not None
                else "蓝牙" if p.hwid.upper().startswith("BTH") else "虚拟/系统"
            ),
            "family": (
                usb_family({"instance": f"VID_{p.vid:04X}&PID_{p.pid:04X}"})
                if p.vid is not None and p.pid is not None
                else ""
            ),
        }
        for p in list_ports.comports()
    ]


def collect_pyocd():
    from pyocd.probe.aggregator import PROBE_CLASSES

    rows = []
    for family, plugin in PROBE_CLASSES.items():
        # J-Link 统一使用下面显式加载的厂商 DLL，避免可选插件/系统 PATH 的差异。
        if family not in ("stlink", "cmsisdap", "picoprobe"):
            continue
        try:
            probes = plugin.get_all_connected_probes(None, False)
        except Exception as error:
            rows.append(notice(family, error))
            continue
        for probe in probes:
            try:
                identifier = str(probe.unique_id)
                rows.append(
                    {
                        "id": family + ":" + identifier,
                        "kind": (
                            "ST-Link SWD" if family == "stlink" else "CMSIS-DAP SWD"
                        ),
                        "name": str(probe.description),
                        "target": "需选择具体型号",
                        "ready": True,
                        "backends": (
                            ["pyocd", "stm32"] if family == "stlink" else ["pyocd"]
                        ),
                        "connections": {
                            "pyocd": family + ":" + identifier,
                            **(
                                {"stm32": "stlink:" + identifier}
                                if family == "stlink"
                                else {}
                            ),
                        },
                        "usbSerial": identifier,
                        "family": family,
                    }
                )
            except Exception as error:
                rows.append(notice(family, error))
            # 不读取 associated_board_info：某些探针会在此阶段打开 USB 查询板卡。
    return rows


def jlink_row(serial, product):
    return {
        "id": serial,
        "kind": "J-Link SWD",
        "name": product,
        "target": "需选择具体型号",
        "ready": True,
        "backends": ["jlink", "commander"],
        "family": "jlink",
        "usbSerial": serial,
    }


def collect_jlink(executable=""):
    dll = find_jlink_dll(executable)
    if not dll:
        return []
    import pylink

    # JLink 析构时还会访问 DLL。由它持有 Library，避免提前卸载 DLL 后访问失效地址。
    link = pylink.JLink(lib=pylink.library.Library(dllpath=dll))
    return [
        jlink_row(
            str(probe.SerialNumber),
            bytes(probe.acProduct).split(b"\0")[0].decode(errors="replace") or "J-Link",
        )
        for probe in link.connected_emulators()
    ]


def vendor_output(args):
    # PyInstaller 的 DLL 目录会被子进程继承，厂商程序应加载自己的依赖。
    set_directory = None
    if os.name == "nt" and getattr(sys, "frozen", False):
        import ctypes

        set_directory = ctypes.windll.kernel32.SetDllDirectoryW
        set_directory.argtypes = [ctypes.c_wchar_p]
        set_directory(None)
    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            text=True,
            errors="replace",
        )
    finally:
        if set_directory:
            set_directory(sys._MEIPASS)
    with process:
        try:
            output, _ = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
    if process.returncode:
        raise RuntimeError(
            f"厂商扫描程序退出代码 {process.returncode}：{output.strip()[-300:]}"
        )
    return output


def collect_jlink_commander(executable):
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / "list.jlink"
        # 只列出 USB 下载器，不连接目标芯片。
        script.write_text("ShowEmuList USB\nexit\n", encoding="ascii")
        output = vendor_output(
            [executable, "-NoGui", "1", "-CommanderScript", str(script)]
        )
    return [
        jlink_row(serial, product.strip())
        for serial, product in re.findall(
            r"Connection:\s*USB,\s*Serial number:\s*(\d+),\s*ProductName:\s*([^\r\n,]+)",
            output,
            re.IGNORECASE,
        )
    ]


def collect_stlink_cube(executable):
    # CubeProgrammer 能识别探针并不表示 pyOCD 也能访问它。
    output = vendor_output([executable, "-l"])
    return [
        {
            "id": "stlink:" + serial,
            "kind": "ST-Link SWD",
            "name": "ST-Link",
            "target": "需选择具体型号",
            "ready": True,
            "family": "stlink",
            "backends": ["stm32"],
            "connections": {"stm32": "stlink:" + serial},
            "usbSerial": serial,
        }
        for serial in re.findall(
            r"^\s*ST-LINK SN\s*:\s*([A-Za-z0-9]+)\s*$", output, re.M | re.I
        )
    ]


def usb_serial(value):
    value = value.upper()
    return (value.lstrip("0") or "0") if value.isdecimal() else value


def usb_problem(problem):
    return {
        28: "未安装驱动（Windows 代码 28）；安装对应厂商驱动后重新检测",
        52: "驱动签名未通过（Windows 代码 52）；请安装厂商的签名驱动",
        22: "设备已禁用（Windows 代码 22）；请在设备管理器中启用",
        10: "设备无法启动（Windows 代码 10）；请检查驱动、USB 线与端口",
    }.get(problem, f"Windows 设备异常（代码 {problem}）；检查驱动与设备状态")


def merge_usb(rows, devices, tools):
    """缺驱动设备保留为待修复项，但不能把 PnP 实例 ID 当作探针序列号烧录。"""
    usb_nodes = {d["instance"].upper(): d for d in devices}
    groups = {}
    rows = [dict(row) for row in rows]
    for device in devices:
        family = usb_family(device)
        if not family:
            continue
        identity = device["instance"].upper()
        service = device.get("service", "").lower()
        # CDC/大容量存储为复合设备的附属接口，不再冒充一个下载器。
        auxiliary = service in {
            "usbser",
            "usbstor",
            "disk",
            "jlinkcdc",
        } or device.get(
            "class", ""
        ).lower() in {"ports", "diskdrive"}
        # ST-Link 的调试功能在接口 0；驱动缺失时，桥接/串口子接口也会是未知 USB 设备。
        interface = re.search(r"&MI_([0-9A-F]{2})\\", identity)
        if family == "stlink" and interface and interface[1] != "00":
            continue
        if "VID_1366&PID_0105&MI_00\\" in identity:
            continue  # J-Link CE 的 CDC 接口，即使未绑定驱动也不是 SWD。
        swd = family in SWD_FAMILIES
        if swd and (
            auxiliary or re.search(r"\(COM\d+\)", device.get("name", ""), re.I)
        ):
            continue
        root = identity
        # 只沿相同 VID/PID 的父链向上，不会将不同探针归并到 USB Hub。
        vidpid = re.search(r"VID_[0-9A-F]{4}&PID_[0-9A-F]{4}", identity)
        seen = {root}
        while (
            vidpid
            and (parent := usb_nodes[root].get("parent", "").upper()) in usb_nodes
        ):
            if parent in seen or vidpid.group() not in parent:
                break
            root = parent
            seen.add(root)
        groups.setdefault((family, root), []).append(device)

    for (family, root), members in groups.items():
        interfaces = [d for d in members if d.get("service", "").lower() != "usbccgp"]
        # 健康的复合父设备只用于关联；缺失调试接口时仍显示 USB 已连接。
        device = next((d for d in interfaces if d.get("problem")), None) or (
            interfaces[0] if interfaces else members[0]
        )
        problem = device.get("problem")
        serial = usb_serial(root.rsplit("\\", 1)[-1])
        port = re.search(r"\((COM\d+)\)", device.get("name", ""), re.I)
        swd = family in SWD_FAMILIES
        matching = [
            r
            for r in rows
            if r.get("family") == family
            and r.get("id")
            and (r.get("kind") != "串口" if swd else r.get("kind") == "串口")
        ]
        matched = next(
            (
                r
                for r in matching
                if (r.get("usbSerial") and usb_serial(r["usbSerial"]) == serial)
                or (port and r["id"].upper() == port[1].upper())
            ),
            None,
        )
        # SDK 中有多个探针时绝不凭厂商名合并；精确序列号才能关联驱动状态。
        if matched:
            matched["usbInstance"] = device["instance"]
            matched["driverProblem"] = problem
            matched["driverBound"] = bool(device.get("service"))
            if problem:
                matched["ready"] = False
                matched["target"] = usb_problem(problem)
            continue
        if family == "jlink":
            backends = ["jlink", "commander"]
            action = (
                "USB 已连接，SDK 未识别；检查调试接口驱动、占用和 USB 连接"
                if tools.get("jlink")
                else "USB 已连接；安装 J-Link Software（驱动 + 厂商组件）后重新检测"
            )
        elif family == "stlink":
            backends = ["pyocd", "stm32"]
            action = "USB 已连接；检查 ST-Link 调试接口驱动、占用及 USB 连接"
        elif family == "cmsisdap":
            backends = ["pyocd"]
            action = "USB 已连接；检查 HID / WinUSB 接口与其他程序占用"
        else:
            backends = ["esp", "stc", "stm32"]
            action = "驱动已绑定，但系统未提供 COM 端口；请重新插拔并检测"
        if problem:
            action = usb_problem(problem)
        elif not device.get("service"):
            action = "USB 已连接，但 Windows 未绑定驱动；安装对应驱动后重新检测"
        elif device.get("service", "").lower() == "usbccgp":
            action = "USB 已连接，但未发现调试接口；请重新插拔并检查厂商驱动"
        rows.append(
            {
                "id": "pnp:" + usb_nodes[root]["instance"],
                "kind": "USB 待修复",
                "name": device.get("name") or family.upper(),
                "target": action,
                "ready": False,
                "backends": backends,
                "family": family,
                "usbInstance": device["instance"],
                "driverProblem": problem,
                "driverBound": bool(device.get("service"))
                and device["service"].lower() != "usbccgp",
            }
        )
    # 同一来源重复枚举才去重；不同类型串口/探针即使 ID 相同也不能互相吞掉。
    merged = {}
    for row in rows:
        key = (
            row.get("kind"),
            row.get("id"),
            row.get("name") if not row.get("id") else "",
        )
        if key not in merged:
            merged[key] = row
    return list(merged.values())


def discover(jlink="", progress=None):
    tools = {
        key: find_tool(key, jlink if key == "jlink" else "")
        for key in ("jlink", "commander", "stm32")
    }
    rows, usb = [], []
    dll = find_jlink_dll(tools["jlink"])

    def collect(source, operation):
        try:
            return operation()
        except Exception as error:
            rows.append(notice(source, error))
            return []

    def snapshot():
        devices = merge_usb(rows, usb, tools)
        for row in devices:
            if (
                row.get("ready")
                and row.get("kind") != "串口"
                and row.get("family") in ("jlink", "stlink")
            ):
                row["missingTools"] = [
                    b for b in row["backends"] if b in tools and not tools[b]
                ]
        return {
            "devices": devices,
            "usb": usb,
            "tools": tools,
            "jlinkDll": dll,
            "platform": sys.platform,
            "pythonBits": 64 if sys.maxsize > 2**32 else 32,
        }

    usb = collect("Windows USB", present_usb_devices)
    rows.extend(collect("串口", collect_serial))

    def unresolved(family):
        return any(
            row.get("family") == family
            and row.get("ready") is False
            and not row.get("driverProblem")
            for row in merge_usb(rows, usb, tools)
        )

    def extend_probes(found):
        existing = {
            (row.get("family"), usb_serial(row.get("usbSerial", "")))
            for row in rows
            if row.get("kind") in ("J-Link SWD", "ST-Link SWD")
        }
        rows.extend(
            row
            for row in found
            if (row.get("family"), usb_serial(row.get("usbSerial", ""))) not in existing
        )

    if progress:
        progress(snapshot(), "J-Link")
    rows.extend(collect("J-Link SDK", lambda: collect_jlink(tools["jlink"])))
    if tools["jlink"] and unresolved("jlink"):
        if progress:
            progress(snapshot(), "J-Link Commander")
        extend_probes(
            collect("J-Link Commander", lambda: collect_jlink_commander(tools["jlink"]))
        )
    if progress:
        progress(snapshot(), "pyOCD")
    rows.extend(collect("pyOCD", collect_pyocd))
    if tools["stm32"] and unresolved("stlink"):
        if progress:
            progress(snapshot(), "CubeProgrammer")
        extend_probes(
            collect("CubeProgrammer", lambda: collect_stlink_cube(tools["stm32"]))
        )
    return snapshot()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--jlink", default="")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()

    def emit(data, stage=""):
        if stage:
            data["pendingSource"] = stage
        print(MARKER + json.dumps(data, ensure_ascii=True), flush=True)

    emit(discover(args.jlink, emit if args.progress else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
