"""把 USB、驱动和烧录组件分层诊断，避免“安装成功”等同“可烧录”。"""

from pathlib import Path
import os
import platform
import struct

from probe_discovery import usb_family

DRIVER_NAMES = {"jlink": "J-Link", "stlink": "ST-Link", "ch340": "CH340 / CH341"}
VENDOR_PAGES = {
    "jlink": "https://www.segger.com/downloads/jlink/",
    "stlink": "https://www.st.com/en/development-tools/stsw-link009.html",
    "stm32": "https://www.st.com/en/development-tools/stm32cubeprog.html",
    "ch340": "https://www.wch.cn/downloads/CH341SER_ZIP.html",
    "commander": "https://www.silabs.com/developers/simplicity-studio/simplicity-commander",
}


def diagnostic_rows(snapshot):
    rows = []
    for device in snapshot.get("devices", []):
        if not device.get("id"):
            rows.append(
                {"name": "枚举来源", "state": "部分失败", "detail": device["name"]}
            )
            continue
        if device.get("ready") is False:
            problem = device.get("driverProblem")
            if problem == 28:
                state = "未安装驱动"
            elif problem == 52:
                state = "驱动签名被拒"
            elif problem:
                state = f"设备异常（{problem}）"
            elif device.get("driverBound"):
                state = "驱动已绑定，接口未就绪"
            else:
                state = "USB 已连接，接口未就绪"
            detail = device.get("target", "")
        elif device.get("missingTools"):
            state = (
                "接口可用"
                if set(device.get("backends", [])) - set(device["missingTools"])
                else "接口可用，缺组件"
            )
            labels = {
                "jlink": "J-Link Commander",
                "stm32": "CubeProgrammer",
                "commander": "Simplicity Commander",
            }
            detail = "缺少 " + " / ".join(
                labels.get(key, key) for key in device["missingTools"]
            )
        else:
            state, detail = (
                "接口可调用",
                device.get("kind", "") + "；芯片型号仍需选择或握手",
            )
        rows.append({"name": device["name"], "state": state, "detail": detail})
    tools = snapshot.get("tools", {})
    for key, title in (
        ("jlink", "J-Link Commander"),
        ("stm32", "CubeProgrammer"),
        ("commander", "Simplicity Commander"),
    ):
        path = tools.get(key, "")
        rows.append(
            {
                "name": title,
                "state": "已找到" if path else "未安装或未找到",
                "detail": path or "仅该接口需要；USB 驱动不能代替厂商程序。",
            }
        )
    dll = snapshot.get("jlinkDll", "")
    rows.append(
        {
            "name": "J-Link SDK DLL",
            "state": "已找到" if dll else "未找到",
            "detail": dll
            or "安装 J-Link Software 后可扫描其探针；无需另行替换 USB 驱动。",
        }
    )
    known_instances = {d.get("usbInstance") for d in snapshot.get("devices", [])}
    known_ports = {
        d["id"] for d in snapshot.get("devices", []) if d.get("kind") == "串口"
    }
    for device in snapshot.get("usb", []):
        family = usb_family(device)
        if not family or device["instance"] in known_instances:
            continue
        problem = device.get("problem")
        service = device.get("service", "")
        if not problem and (
            service.lower() == "usbccgp"
            or any(device.get("name", "").endswith(f"({port})") for port in known_ports)
        ):
            continue
        if problem:
            state = f"Windows 代码 {problem}"
        else:
            state = "Windows 驱动正常" if device.get("service") else "未绑定驱动"
        rows.append(
            {
                "name": device.get("name") or family,
                "state": state,
                "detail": "系统接口："
                + device.get("service", "未绑定")
                + "；"
                + device.get("class", ""),
            }
        )
    priority = {
        "未安装驱动": 0,
        "驱动签名被拒": 0,
        "驱动已绑定，接口未就绪": 0,
        "USB 已连接，接口未就绪": 0,
        "接口可用，缺组件": 1,
        "未安装或未找到": 2,
        "未找到": 2,
        "部分失败": 3,
        "接口可调用": 1,
        "接口可用": 1,
        "已找到": 4,
    }
    return sorted(rows, key=lambda row: priority.get(row["state"], 6))


def platform_info():
    return {
        "windows": platform.platform(),
        "machine": platform.machine(),
        "processBits": struct.calcsize("P") * 8,
        "nativeArchitecture": os.environ.get("PROCESSOR_ARCHITEW6432")
        or os.environ.get("PROCESSOR_ARCHITECTURE", ""),
    }


def install_summary(code, name):
    title = DRIVER_NAMES[name]
    if code == 0:
        return f"{title} 驱动包已由 Windows 处理；正在重新检测实际接口，未连接设备时只表示预安装。"
    if code in (3010, 1641):
        return f"{title} 驱动包已处理，需要重启 Windows 后再检测；软件不会自动重启。"
    raise RuntimeError(f"Windows 驱动处理返回 {code}；请查看安装日志。")


def driver_status(snapshot, name):
    title = DRIVER_NAMES[name]
    devices = [
        d
        for d in snapshot.get("devices", [])
        if d.get("family") == name and (name == "ch340" or d.get("kind") != "串口")
    ]
    ready = [
        d
        for d in devices
        if d.get("ready")
        and (name != "jlink" or "jlink" not in d.get("missingTools", []))
    ]
    if ready:
        ports = ", ".join(d["id"] for d in ready if d.get("kind") == "串口")
        result = f"{title}：" + (
            f"已识别串口 {ports}" if ports else f"已识别 {len(ready)} 台 SWD 下载器"
        )
        pending = len(devices) - len(ready)
        return result + (
            f"；另有 {pending} 个接口需处理，详见列表。" if pending else "。"
        )
    if devices:
        if any(d.get("ready") for d in devices):
            return f"{title}：USB 已识别，仍缺少 J-Link Software 烧录组件。"
        return f"{title}：{devices[0].get('target', '已连接，接口未就绪')}。"
    return f"{title}：未检测到对应设备，请插入后重新检测。"
