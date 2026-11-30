"""查询本机厂商工具；支持安装注册表、自定义路径与非系统盘，不依赖开发机目录。"""

import os
import json
from pathlib import Path
import re
import shutil
import tempfile

NAMES = {
    "jlink": "JLink.exe",
    "commander": "commander.exe",
    "stm32": "STM32_Programmer_CLI.exe",
}
PATTERNS = {
    "jlink": (
        "SEGGER/JLink*/JLink.exe",
        "SEGGER/JLink*/JLink_x64.dll",
        "SEGGER/JLink*/JLinkARM.dll",
    ),
    "commander": (
        "SiliconLabs/commander/commander.exe",
        "SiliconLabs/SimplicityStudio*/developer/adapter_packs/commander/commander.exe",
    ),
    "stm32": (
        "STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin/STM32_Programmer_CLI.exe",
    ),
}


def tool_settings_path():
    return (
        Path(os.environ.get("LOCALAPPDATA", Path.home()))
        / "YsFlasher"
        / "vendor-tools.json"
    )


def tool_settings():
    try:
        with tool_settings_path().open("rb") as stream:
            data = json.loads(stream.read(64 * 1024))
        return (
            {
                key: value
                for key, value in data.items()
                if key in NAMES and isinstance(value, str)
            }
            if isinstance(data, dict)
            else {}
        )
    except (OSError, ValueError):
        return {}


def remember_tool(backend, executable):
    path = Path(executable).resolve()
    if backend not in NAMES or not path.is_file() or path.suffix.lower() != ".exe":
        raise ValueError("请选择当前接口对应的厂商 EXE")
    settings = tool_settings()
    settings[backend] = str(path)
    destination = tool_settings_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=destination.parent,
            prefix="vendor-tools-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            pending = Path(stream.name)
            json.dump(settings, stream, ensure_ascii=False, indent=2)
        pending.replace(destination)
    finally:
        if pending:
            pending.unlink(missing_ok=True)


def version_key(path):
    return tuple(int(n) for n in re.findall(r"\d+", str(path.parent)))


def registry_directories(backend):
    if os.name != "nt":
        return []
    import winreg

    result = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(
                    hive,
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    0,
                    winreg.KEY_READ | view,
                ) as key:
                    for index in range(winreg.QueryInfoKey(key)[0]):
                        try:
                            with winreg.OpenKey(
                                key, winreg.EnumKey(key, index)
                            ) as item:
                                title = str(
                                    winreg.QueryValueEx(item, "DisplayName")[0]
                                ).lower()
                                expected = {
                                    "jlink": ("j-link", "jlink"),
                                    "stm32": ("stm32cubeprogrammer",),
                                    "commander": (
                                        "simplicity commander",
                                        "simplicity studio",
                                    ),
                                }[backend]
                                if any(word in title for word in expected):
                                    result.append(
                                        Path(
                                            str(
                                                winreg.QueryValueEx(
                                                    item, "InstallLocation"
                                                )[0]
                                            ).strip('"')
                                        )
                                    )
                        except OSError:
                            continue
            except OSError:
                pass
            if backend == "jlink":
                try:
                    with winreg.OpenKey(
                        hive, r"SOFTWARE\SEGGER\J-Link", 0, winreg.KEY_READ | view
                    ) as key:
                        for value in ("InstallPath", "InstallDir"):
                            try:
                                result.append(
                                    Path(
                                        str(winreg.QueryValueEx(key, value)[0]).strip(
                                            '"'
                                        )
                                    )
                                )
                            except OSError:
                                pass
                except OSError:
                    pass
    return result


def candidates(backend, override=""):
    if backend not in NAMES:
        return []
    result = []

    def add(path):
        path = Path(path)
        if path.is_file() and path not in result:
            result.append(path)

    if override:
        add(override)
    override_env = os.environ.get(
        {
            "jlink": "YSFLASH_JLINK",
            "commander": "YSFLASH_COMMANDER",
            "stm32": "YSFLASH_STM32",
        }[backend]
    )
    if override_env:
        add(override_env)
    if remembered := tool_settings().get(backend):
        add(remembered)
    found = shutil.which(NAMES[backend])
    if found:
        add(found)
    for directory in registry_directories(backend):
        for relative in (NAMES[backend], "bin/" + NAMES[backend]):
            add(directory / relative)
        if backend == "jlink":
            add(directory / "JLink_x64.dll")
    roots = [
        Path(value)
        for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA")
        if (value := os.environ.get(key))
    ]
    # 只检查每盘的常规安装目录，不遍历用户磁盘文件。
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
        kernel.GetDriveTypeW.restype = ctypes.c_uint
        mask = kernel.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                drive = Path(chr(65 + i) + ":/")
                if kernel.GetDriveTypeW(str(drive)) == 3:
                    roots.extend(
                        (drive / "Program Files", drive / "Program Files (x86)")
                    )
    for root in dict.fromkeys(roots):
        for pattern in PATTERNS[backend]:
            try:
                for path in sorted(root.glob(pattern), key=version_key, reverse=True):
                    add(path)
            except OSError:
                continue
    return result


def find_tool(backend, override=""):
    if (
        backend in NAMES
        and override
        and Path(override).is_file()
        and Path(override).suffix.lower() == ".exe"
    ):
        return str(Path(override).resolve())
    # 用户选过的文件可能改过名字；按对应接口保存，避免切换页面后被自动路径覆盖。
    if backend in NAMES:
        remembered = tool_settings().get(backend, "")
        if (
            remembered
            and Path(remembered).is_file()
            and Path(remembered).suffix.lower() == ".exe"
        ):
            return str(Path(remembered).resolve())
    return (
        next(
            (
                str(p)
                for p in candidates(backend, override)
                if p.name.lower() == NAMES[backend].lower()
            ),
            "",
        )
        if backend in NAMES
        else ""
    )


def find_jlink_dll(override=""):
    import struct

    names = ("JLink_x64.dll",) if struct.calcsize("P") == 8 else ("JLinkARM.dll",)
    for candidate in candidates("jlink", override):
        for name in names:
            path = candidate.parent / name
            if path.is_file():
                return str(path)
    return ""
