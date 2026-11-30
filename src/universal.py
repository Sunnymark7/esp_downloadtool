"""通用烧录核心。枚举与写入分离；所有命令以参数数组运行，不执行用户脚本。"""

from dataclasses import dataclass
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import threading

DEVICE_LOCK = threading.RLock()
MAX_IMAGE_BYTES = 64 << 20

HEADBAND = "EFR32BG22C224F512GM32"
BACKENDS = {
    "ESP / UART": "esp",
    "Silicon Labs / Commander": "commander",
    "ARM / J-Link SWD": "jlink",
    "ARM / CMSIS-DAP、ST-Link (pyOCD)": "pyocd",
    "STM32 / CubeProgrammer": "stm32",
    "STC / UART ISP": "stc",
}
PRESETS = {
    "头环": ("jlink", HEADBAND, "0x6000"),
    "AirHand": ("esp", "esp32s3", "0x10000"),
    "ESP": ("esp", "auto", "0x0"),
    "STM32": ("stm32", "", "0x08000000"),
    "Nordic": ("pyocd", "", "0x0"),
    "其他 ARM": ("jlink", "", "0x08000000"),
    "STC": ("stc", "auto", "0x0"),
}


def internal_command(mode):
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-" + mode]
    return [
        sys.executable,
        str(Path(__file__).with_name("esp32_flasher_gui.py")),
        "--run-" + mode,
    ]


def tool_path(backend):
    from vendor_tools import find_tool

    return find_tool(backend)


@dataclass
class Image:
    path: str
    regions: list  # [(起点, bytes)]，保留 HEX/ELF 的真实地址，绝不补齐跨地址大空洞。
    kind: str


def inspect_image(path, base=""):
    from intelhex import IntelHex

    p = Path(path)
    if not p.is_file():
        raise ValueError("固件文件不存在")
    suffix = p.suffix.lower()
    if p.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("固件文件超过 64 MiB")
    regions = []
    if suffix == ".hex":
        ih = IntelHex(str(p))  # 校验每条记录、重叠地址与扩展地址。
        segments = ih.segments()
        if sum(b - a for a, b in segments) > 32 * 1024 * 1024:
            raise ValueError("HEX 有效数据超过 32 MiB")
        regions = [(a, ih.tobinstr(start=a, end=b - 1)) for a, b in segments]
    elif suffix in (".elf", ".axf"):
        from elftools.elf.elffile import ELFFile

        with p.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            elf = ELFFile(stream)
            if elf.num_segments() > 4096:
                raise ValueError("ELF 程序段数量超限")
            total = 0
            for segment in elf.iter_segments(type="PT_LOAD"):
                offset, length = segment["p_offset"], segment["p_filesz"]
                if not length:
                    continue
                total += length
                if offset > size or length > size - offset:
                    raise ValueError("ELF 程序段越过文件末尾")
                if total > MAX_IMAGE_BYTES:
                    raise ValueError("ELF 有效数据超过 64 MiB")
                data = segment.data()
                if len(data) != length:
                    raise ValueError("ELF 程序段读取不完整")
                regions.append((segment["p_paddr"], data))
    elif suffix == ".bin":
        if not base.strip():
            raise ValueError("BIN 不含地址，请明确填写起始地址")
        with p.open("rb") as stream:
            data = stream.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("固件文件超过 64 MiB")
        regions = [(int(base, 0), data)]
    else:
        raise ValueError("请选择 Intel HEX、BIN、ELF 或 AXF 固件；GBL 属于专用 OTA 包")
    if not regions or any(
        not data or address < 0 or address + len(data) > 0x100000000
        for address, data in regions
    ):
        raise ValueError("固件无有效地址段或地址超出 32 位范围")
    regions.sort()
    if any(a + len(d) > b for (a, d), (b, _) in zip(regions, regions[1:])):
        raise ValueError("固件地址段相互重叠")
    return Image(str(p.resolve()), regions, suffix[1:])


def combine_images(source, regions):
    regions = sorted(regions)
    if not regions or sum(len(d) for _, d in regions) > 64 * 1024 * 1024:
        raise ValueError("固件集合为空或超过 64 MiB")
    if any(not d or a < 0 or a + len(d) > 0x100000000 for a, d in regions):
        raise ValueError("固件集合包含无效地址或空文件")
    if any(a + len(d) > b for (a, d), (b, _) in zip(regions, regions[1:])):
        raise ValueError("固件地址段相互重叠")
    return Image(str(source), regions, "hex")


def validate_target(image, backend, target, headband=False):
    if not re.fullmatch(r"[A-Za-z0-9_.()+-]*", target):
        raise ValueError("芯片型号只能包含字母、数字及 ._()+-")
    if backend in ("jlink", "pyocd") and (
        not target or target.lower() in ("auto", "cortex_m")
    ):
        raise ValueError("此调试器无法确定具体 Flash 算法，请选择准确芯片型号")
    if headband:
        if target.upper() != HEADBAND:
            raise ValueError("头环配置必须使用 " + HEADBAND)
        if backend not in ("jlink", "commander"):
            raise ValueError("头环预设请使用 J-Link 或 Simplicity Commander")
        if any(a < 0x6000 or a + len(d) > 0x44000 for a, d in image.regions):
            raise ValueError(
                "头环应用必须位于 0x6000–0x43FFF；拒绝覆盖 Bootloader 或 OTA 存储"
            )
        if image.regions[0][0] != 0x6000:
            raise ValueError("头环镜像缺少 0x6000 应用起点")
    if backend == "stc" and image.kind not in ("hex", "bin"):
        raise ValueError("STC 仅支持 HEX/BIN")
    if backend == "esp" and image.kind not in ("hex", "bin"):
        raise ValueError("ESP 请提供可烧录 BIN/HEX，ELF 需先生成 ESP 镜像")
    if backend == "esp" and any(
        address == 0 and data[:1] == b"\xe9" and data[32:36] == b"\x32\x54\xcd\xab"
        for address, data in image.regions
    ):
        # ESP-IDF 应用描述符表示这是应用镜像，0x0 属于引导区；不能默认烧到这里。
        raise ValueError(
            "这是 ESP 应用镜像，不能写到 0x0；请使用带地址清单的 ZIP，或明确填写应用分区地址"
        )


def build_plan(
    backend,
    image,
    target,
    connection,
    executable,
    work,
    headband=False,
    esp_settings=None,
):
    """生成有限命令；没有 mass erase、unlock/recover、选项字节或熔丝操作。"""
    validate_target(image, backend, target, headband)
    # 校验后即固定镜像内容，防止原文件在任务排队/写入间被覆盖。
    if backend in ("stc", "stm32", "pyocd"):
        from intelhex import IntelHex

        if image.kind == "bin":
            staged = Path(work) / "validated.bin"
            staged.write_bytes(image.regions[0][1])
            image = Image(str(staged), image.regions, "bin")
        else:
            staged = Path(work) / "validated.hex"
            ih = IntelHex()
            for address, data in image.regions:
                ih.puts(address, data)
            ih.write_hex_file(str(staged))
            image = Image(str(staged), image.regions, "hex")
    if not connection.strip():
        raise ValueError("请选择或填写目标串口/调试器序列号")
    if any(c in connection for c in '\r\n"'):
        raise ValueError("连接标识包含非法字符")
    if backend == "esp":
        settings = dict(esp_settings or {})
        baud = str(settings.get("baud", "460800"))
        mode = str(settings.get("flash_mode", "keep"))
        frequency = str(settings.get("flash_freq", "keep"))
        size = str(settings.get("flash_size", "keep"))
        after = str(settings.get("after_flash", "hard-reset"))
        if not baud.isdigit() or not 9600 <= int(baud) <= 4000000:
            raise ValueError("串口速率须为 9600–4000000")
        if mode not in {"keep", "dio", "qio", "dout", "qout"} or not re.fullmatch(
            r"keep|[0-9]{1,3}m", frequency
        ):
            raise ValueError("ESP Flash 模式或频率无效")
        if not re.fullmatch(r"keep|detect|[0-9]{1,3}MB", size) or after not in {
            "hard-reset",
            "soft-reset",
            "no-reset",
            "no-reset-stub",
        }:
            raise ValueError("ESP Flash 大小或复位方式无效")
        base = internal_command("esptool") + [
            "--chip",
            target or "auto",
            "--port",
            connection,
            "--baud",
            baud,
            "--after",
            after,
        ]
        command = base + [
            "write-flash",
            "--flash-mode",
            mode,
            "--flash-freq",
            frequency,
            "--flash-size",
            size,
        ]
        for index, (address, data) in enumerate(image.regions):
            path = Path(work) / f"esp-{index}.bin"
            path.write_bytes(data)
            command += [hex(address), str(path)]
        return ([base + ["erase-flash"]] if settings.get("erase", False) else []) + [
            command
        ]
    if backend == "stc":
        if (
            image.regions[0][0] != 0
            or max(a + len(d) for a, d in image.regions) > 0x40000
        ):
            raise ValueError(
                "STC 固件须从 0 开始，且不超过 256 KiB；拒绝写入未知 EEPROM 范围"
            )
        return [
            internal_command("stcgal")
            + ["-P", target or "auto", "-p", connection, image.path]
        ]
    if backend == "pyocd":
        return [
            internal_command("pyocd")
            + [
                "load",
                "--no-config",
                "--no-wait",
                "-O",
                "auto_unlock=false",
                "-O",
                "allow_no_cores=false",
                "-O",
                "user_script=",
                "-u",
                connection,
                "-t",
                target,
                "-e",
                "sector",
                "--format",
                image.kind,
                *(["-a", hex(image.regions[0][0])] if image.kind == "bin" else []),
                image.path,
            ]
        ]
    if not executable or not Path(executable).is_file():
        raise ValueError("未找到厂商烧录工具，请选择已安装的 exe")
    if backend == "commander":
        args = ["--serialno", connection] + (["--device", target] if target else [])
        # 转为分段 BIN，以便统一核对地址并显式 verify。
        plan = []
        for i, (address, data) in enumerate(image.regions):
            path = Path(work) / f"region-{i}.bin"
            path.write_bytes(data)
            plan += [
                [executable, "flash", str(path), "--address", hex(address)] + args,
                [executable, "verify", str(path), "--address", hex(address)] + args,
            ]
        return plan
    if backend == "stm32":
        connect = stm32_connection(connection)
        return [
            [executable]
            + connect
            + ["-w", image.path]
            + ([hex(image.regions[0][0])] if image.kind == "bin" else [])
            + ["-v"]
        ]
    if backend == "jlink":
        lines = ["ExitOnError 1", "r", "h"]
        for i, (address, data) in enumerate(image.regions):
            path = Path(work) / f"region-{i}.bin"
            path.write_bytes(data)
            lines += [
                f'loadfile "{path}" {hex(address)}',
                "h",
                f'verifybin "{path}" {hex(address)}',
            ]
        lines += ["r", "g", "exit"]
        script = Path(work) / "program.jlink"
        script.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return [
            [
                executable,
                "-NoGui",
                "1",
                "-ExitOnError",
                "1",
                "-Device",
                target,
                "-If",
                "SWD",
                "-Speed",
                "1000",
                "-SelectEmuBySN",
                connection,
                "-AutoConnect",
                "1",
                "-CommanderScript",
                str(script),
            ]
        ]
    raise ValueError("未支持的烧录方式")


def discovery_snapshot(jlink=""):
    import json
    from probe_discovery import MARKER, notice

    command = (
        internal_command("discovery")
        + ["--progress"]
        + (["--jlink", jlink] if jlink else [])
    )
    result = None

    def read_result(line):
        nonlocal result
        if line.startswith(MARKER):
            try:
                candidate = json.loads(line[len(MARKER) :])
            except ValueError:
                return
            if isinstance(candidate, dict) and isinstance(
                candidate.get("devices"), list
            ):
                result = candidate

    try:
        with DEVICE_LOCK:
            output = run_cli(command, timeout=22, on_line=read_result)
    except (RuntimeError, TimeoutError, subprocess.TimeoutExpired) as error:
        if result is None:
            raise
        source = result.pop("pendingSource", "探针组件")
        reason = (
            "响应超时"
            if isinstance(error, (TimeoutError, subprocess.TimeoutExpired))
            else "异常退出"
        )
        result["devices"].append(
            notice(source, reason + "；已保留 USB、串口和先前识别的下载器")
        )
        return result
    if result is None:
        for line in output.splitlines():
            read_result(line)
    if result is None:
        raise RuntimeError("枚举组件未返回有效结果，请打开驱动与诊断查看组件状态")
    return result


def enumerate_devices(jlink=""):
    return discovery_snapshot(jlink)["devices"]


def device_matches(device, backend):
    if not device.get("id"):
        return False
    if "backends" in device:
        return backend in device["backends"]
    kind = device.get("kind", "串口")
    text = (kind + device.get("name", "")).lower().replace("-", "")
    if backend == "jlink":
        return kind != "串口" and "jlink" in text
    if backend == "commander":
        return kind != "串口" and "jlink" in text
    if backend == "pyocd":
        return kind != "串口" and "jlink" not in text
    if backend == "stm32":
        return kind == "串口" or "stlink" in text
    return kind == "串口"


def preferred_devices(devices):
    """实体 USB 串口优先，虚拟和蓝牙串口仍保留给用户手动选择。"""

    def rank(device):
        if device.get("ready") is False:
            return 3
        if device.get("physical") is True or device.get("kind") != "串口":
            return 0
        return 2 if device.get("physical") is False else 1

    return sorted(devices, key=rank)


def automatic_device(devices):
    usable = [d for d in devices if d.get("ready", True)]
    probes = [d for d in usable if d.get("kind", "串口") != "串口"]
    if probes:
        return probes[0] if len(probes) == 1 else None
    physical = [d for d in usable if d.get("physical") is True]
    if physical:
        return physical[0] if len(physical) == 1 else None
    return usable[0] if len(usable) == 1 else None


def connection_for_device(rows, identifier, backend):
    device = next(
        (d for d in rows if d.get("id") == identifier and device_matches(d, backend)),
        None,
    )
    if device is None:
        if identifier.startswith("pnp:"):
            raise ValueError("USB 设备尚不可调用，请先安装驱动或组件并重新检测")
        return identifier  # 允许开发者手动填写可信接口标识。
    if device.get("ready") is False:
        raise ValueError(device.get("target") or "下载器尚不可调用")
    if backend in device.get("missingTools", []):
        raise ValueError(
            "USB 驱动可用，但缺少厂商烧录组件；请在驱动与诊断中安装对应软件"
        )
    return device.get("connections", {}).get(backend, identifier)


def check_serial_selection(device):
    if not device or device.get("kind") != "串口" or not device.get("hardwareId"):
        return
    from probe_discovery import collect_serial

    current = next(
        (
            row
            for row in collect_serial()
            if row["id"].casefold() == device["id"].casefold()
        ),
        None,
    )
    if (
        not current
        or current.get("hardwareId", "").casefold() != device["hardwareId"].casefold()
    ):
        raise ValueError("所选串口已断开或已被其他设备占用，请重新扫描并选择")


def stm32_connection(connection):
    if connection.startswith("stlink:"):
        serial = connection.split(":", 1)[1]
        if not re.fullmatch(r"[A-Za-z0-9]+", serial):
            raise ValueError("ST-Link 序列号无效")
        return ["-c", "port=SWD", "sn=" + serial]
    return ["-c", "port=" + connection]


def exact_pyocd_probes(enumerate_probes, unique_id=None):
    # pyOCD 默认在完整 ID 消失后回退为子串匹配；烧录时必须停下而不是改选另一台。
    if not unique_id:
        return []
    serial = unique_id.split(":", 1)[-1].casefold()
    if not serial:
        return []
    return [p for p in enumerate_probes(unique_id) if p.unique_id.casefold() == serial]


def run_cli(command, timeout=25, on_line=None, cancel_event=None):
    import queue
    import threading
    import time

    options = dict(
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
    )
    stop_job = None
    if os.name == "nt":
        from windows_process import start_cli

        process, stop_job = start_cli(command, **options)
    else:
        process = subprocess.Popen(command, **options)
    lines = queue.Queue()
    output = []

    def reader():
        try:
            # 读取线程自己关闭管道；主线程关闭正在读取的缓冲流会等待其锁。
            with process.stdout as stream:
                for line in stream:
                    lines.put(line)
        finally:
            lines.put(None)

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("串口任务已停止，请重新连接设备确认状态")
            if time.monotonic() > deadline:
                raise TimeoutError("任务超时，停止等待；请重新连接设备确认状态")
            try:
                line = lines.get(
                    timeout=min(0.2, max(0.0, deadline - time.monotonic()))
                )
            except queue.Empty:
                continue
            if line is None:
                break
            output.append(line)
            if on_line:
                on_line(line.rstrip())
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("串口任务已停止，请重新连接设备确认状态")
            if time.monotonic() >= deadline:
                raise TimeoutError("任务超时，停止等待；请重新连接设备确认状态")
            time.sleep(0.05)
        code = process.returncode
        if code:
            raise RuntimeError(
                "烧录组件返回 " + str(code) + "：" + "".join(output)[-2000:]
            )
        return "".join(output)
    finally:
        if stop_job is not None:
            stop_job()
        if process.poll() is None:
            process.kill()
            process.wait()
        reader_thread.join(timeout=0.5)


def probe_command(backend, target, connection, executable):
    if backend == "esp":
        return internal_command("esptool") + [
            "--chip",
            "auto",
            "--port",
            connection,
            "--before",
            "default-reset",
            "--after",
            "hard-reset",
            "read-mac",
        ]
    if backend == "commander":
        return [executable, "device", "info", "--serialno", connection]
    if backend == "stm32":
        return [executable] + stm32_connection(connection)
    if backend == "stc":
        return internal_command("stcgal") + ["-P", target or "auto", "-p", connection]
    raise ValueError(
        "当前接口仅能自动枚举调试器。请在型号框中选择或填写准确型号后烧录。"
    )


def detected_target(backend, output):
    """只解析真实握手结果，不解析 J-Link 的用户选择提示作为已识别芯片。"""
    if backend == "commander":
        match = re.search(r"Part Number\s*:\s*([A-Za-z0-9]+)", output, re.I)
        return match[1] if match else ""
    if backend == "esp":
        match = re.search(
            r"(?:Chip (?:is|type:)|Connected to)\s+(ESP(?:32(?:-[A-Z0-9]+)?|8266))",
            output,
            re.I,
        )
        return match[1].lower().replace("-", "") if match else ""
    if backend == "stc":
        match = re.search(r"Protocol detected:\s*(stc[a-z0-9]+)", output, re.I)
        return match[1].lower() if match else ""
    return ""


def validate_bootloader(image):
    """头环 Bootloader 只允许写入独立的 0x0000–0x5FFF 区域。"""
    import struct

    if not image.regions or image.regions[0][0] != 0:
        raise ValueError("Bootloader 必须从 0x0000 开始")
    if any(address + len(data) > 0x6000 for address, data in image.regions):
        raise ValueError("Bootloader 超出 0x0000–0x5FFF，拒绝覆盖应用或 OTA 存储")
    vector = image.regions[0][1]
    if len(vector) < 8:
        raise ValueError("Bootloader 缺少完整向量表")
    stack, reset = struct.unpack_from("<II", vector)
    if (
        not 0x20000000 <= stack <= 0x20008000
        or stack % 8
        or not reset & 1
        or not 0 <= reset - 1 < 0x6000
    ):
        raise ValueError("Bootloader 向量表与头环芯片内存范围不匹配")
    if not any(
        address <= reset - 1 < address + len(data) for address, data in image.regions
    ):
        raise ValueError("Bootloader 复位入口不在镜像有效数据内")


def build_headband_plan(
    image, target, connection, executable, work, backend="jlink", bootloader=None
):
    # 只有明确传入 Bootloader 才允许首次部署；正常更新始终保留引导区。
    validate_target(image, backend, target, True)
    if bootloader is None:
        return build_plan(backend, image, target, connection, executable, work, True)
    validate_bootloader(bootloader)
    # 地址升序保证 Bootloader 写入/校验在应用之前；任一步失败由调用方中止。
    combined = Image(image.path, bootloader.regions + image.regions, "hex")
    return build_plan(backend, combined, target, connection, executable, work, False)
