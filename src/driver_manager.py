"""原始签名驱动离线安装入口。只有用户点击后才请求管理员权限。"""

from pathlib import Path
import ctypes
from ctypes import wintypes as W
import hashlib
import json
import os
import shutil
import subprocess
import threading
import tempfile
from datetime import datetime
from tkinter import filedialog
import tkinter as tk
from tkinter import ttk, messagebox


def driver_directory():
    from esp32_flasher_gui import resource_path

    return Path(resource_path("assets/drivers"))


def stage_driver(name, cache=None):
    if name not in ("stlink", "jlink", "ch340"):
        raise ValueError("未知驱动包")
    source = driver_directory() / name
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    base = Path(
        cache
        or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "YsFlasher" / "drivers"
    )
    base.mkdir(parents=True, exist_ok=True)
    # 每次使用独立目录，避免旧版本残留 INF 被通配符意外安装。
    destination = Path(tempfile.mkdtemp(prefix=name + "-", dir=base))
    for relative, digest in manifest["files"].items():
        path = (source / relative).resolve()
        if (
            not path.is_relative_to(source.resolve())
            or Path(relative).is_absolute()
            or ":" in relative
        ):
            raise ValueError("内置驱动清单路径无效")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("内置驱动校验失败，禁止安装")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError("驱动复制后校验失败，禁止安装")
    for name in ("NOTICE.txt", "ST-SLA0048.txt"):
        if (driver_directory() / name).is_file():
            shutil.copyfile(driver_directory() / name, destination / name)
    return destination


def driver_install_args(directory):
    return ["/add-driver", str(directory / "*.inf"), "/install"]


def setup_log_tail(path, offset):
    try:
        with path.open("rb") as log:
            bom = log.read(3)
            end = log.seek(0, os.SEEK_END)
            start = max(offset if offset <= end else 0, end - 32_768)
            if bom.startswith(b"\xff\xfe"):
                log.seek(start - start % 2)
                return log.read().decode("utf-16-le", errors="replace").lstrip("\ufeff")
            log.seek(start)
            return log.read().decode("utf-8-sig", errors="replace")
    except OSError:
        return ""


class DriverInstallError(RuntimeError):
    def __init__(self, message, log_path=None):
        super().__init__(message)
        self.log_path = str(log_path) if log_path else None


def install_driver(name):
    from device_diagnostics import platform_info, install_summary

    architecture = platform_info()["nativeArchitecture"].upper()
    if os.name != "nt" or architecture not in ("AMD64", "X86_64"):
        raise RuntimeError(
            "内置驱动为 Windows x64，当前系统不匹配；请使用对应架构的官方驱动。"
        )
    directory = stage_driver(name)
    system = Path(os.environ["SystemRoot"]) / "System32" / "pnputil.exe"
    if not system.is_file():
        raise RuntimeError("Windows 系统驱动安装组件不可用")
    log_path = directory / "install.log"
    args = driver_install_args(directory)
    setup_log = Path(os.environ["SystemRoot"]) / "INF" / "setupapi.dev.log"
    try:
        offset = setup_log.stat().st_size
    except OSError:
        offset = 0

    def write_log(status, excerpt=False):
        tail = setup_log_tail(setup_log, offset) if excerpt else ""
        log_path.write_text(
            f"{datetime.now().astimezone().isoformat()}\n驱动包：{name}\n"
            f"命令：{subprocess.list2cmdline([str(system), *args])}\n{status}\n"
            + (
                "\n安装期间 Windows SetupAPI 日志（可能包含同期其他设备）：\n" + tail
                if tail
                else "\n此操作没有捕获到新的 Windows SetupAPI 日志。\n"
            ),
            encoding="utf-8",
        )

    class ExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("size", W.DWORD),
            ("mask", W.ULONG),
            ("hwnd", W.HWND),
            ("verb", W.LPCWSTR),
            ("file", W.LPCWSTR),
            ("parameters", W.LPCWSTR),
            ("directory", W.LPCWSTR),
            ("show", ctypes.c_int),
            ("instance", W.HINSTANCE),
            ("idlist", ctypes.c_void_p),
            ("class_name", W.LPCWSTR),
            ("class_key", W.HKEY),
            ("hotkey", W.DWORD),
            ("icon", W.HANDLE),
            ("process", W.HANDLE),
        ]

    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(ExecuteInfo)]
    shell.ShellExecuteExW.restype = W.BOOL
    kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    kernel.WaitForSingleObject.restype = W.DWORD
    kernel.GetExitCodeProcess.argtypes = [W.HANDLE, ctypes.POINTER(W.DWORD)]
    kernel.GetExitCodeProcess.restype = W.BOOL
    kernel.CloseHandle.argtypes = [W.HANDLE]
    info = ExecuteInfo()
    info.size = ctypes.sizeof(info)
    info.mask = 0x40
    info.verb = "runas"
    # 直接提权运行 Windows 工具，不受 PowerShell 执行策略和脚本输出转换影响。
    info.file = str(system)
    info.parameters = subprocess.list2cmdline(args)
    info.show = 0
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        code = ctypes.get_last_error()
        if code == 1223:
            raise RuntimeError("已取消管理员授权，驱动未安装")
        message = f"无法启动 Windows 驱动安装（{code}）：{ctypes.WinError(code)}"
        write_log(message)
        raise DriverInstallError(message, log_path)
    try:
        while True:
            wait = kernel.WaitForSingleObject(info.process, 500)
            if wait == 0:
                break
            if wait != 258:
                raise ctypes.WinError(ctypes.get_last_error())
        code = W.DWORD()
        if not kernel.GetExitCodeProcess(info.process, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        write_log(f"PnPUtil 返回代码：{code.value} (0x{code.value:08X})", excerpt=True)
        try:
            message = install_summary(code.value, name)
        except RuntimeError as error:
            raise DriverInstallError(
                str(error) + "\n日志：" + str(log_path), log_path
            ) from error
        return {"message": message, "exitCode": code.value, "log": str(log_path)}
    finally:
        kernel.CloseHandle(info.process)


class DriverDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("驱动与诊断")
        self.transient(parent)
        self.configure(bg="#f4f8f7")
        from display import work_area
        from layout import wrapping_label

        scale = parent.ui_scale
        left, top, right, bottom = work_area(parent)
        width = min(round(760 * scale), right - left - 24)
        height = min(round(570 * scale), bottom - top - 60)
        x = max(
            left + 8,
            min(
                parent.winfo_rootx() + (parent.winfo_width() - width) // 2,
                right - width - 8,
            ),
        )
        y = max(
            top + 8,
            min(
                parent.winfo_rooty() + (parent.winfo_height() - height) // 2,
                bottom - height - 32,
            ),
        )
        self.geometry(f"{width}x{height}+{x}+{y}")
        from esp32_flasher_gui import resource_path

        self.iconbitmap(resource_path("assets/icons/ys-flasher-app-v2.ico"))
        self.minsize(round(570 * scale), round(420 * scale))
        self.installing = False
        self.checking = False
        self.snapshot = None
        self.installed_family = None
        self.install_notice = ""
        self.last_log = None
        self.pending = None
        body = ttk.Frame(self, padding=18, style="App.TFrame")
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        ttk.Label(body, text="驱动与组件", style="PageTitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        actions = ttk.Frame(body, style="App.TFrame")
        actions.grid(row=0, column=1, sticky="e")
        self.check_button = ttk.Button(actions, text="重新检测", command=self.refresh)
        self.check_button.pack(side="left", padx=4)
        self.export_button = ttk.Button(actions, text="导出诊断", command=self.export)
        self.export_button.pack(side="left")
        wrapping_label(
            body,
            text="接入下载器后查看下方状态。显示未装驱动时，安装对应型号的驱动；显示缺组件时，打开厂商页面。",
            style="Status.TLabel",
        ).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 12))
        table = ttk.Frame(body, style="App.TFrame")
        table.grid(row=2, column=0, columnspan=2, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            table, columns=("name", "state", "detail"), show="headings", height=9
        )
        for column, title, width in [
            ("name", "设备 / 组件", 185),
            ("state", "状态", 165),
            ("detail", "详情", 300),
        ]:
            self.tree.heading(column, text=title)
            self.tree.column(column, width=round(width * scale), minwidth=80)
        self.tree.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(
            table, style="App.Vertical.TScrollbar", command=self.tree.yview
        )
        bar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.bind("<<TreeviewSelect>>", self.show_detail)
        self.detail = tk.StringVar(
            value="检测结果仅针对本机。可导出日志，在出现问题的电脑上定位缺失项目。"
        )
        wrapping_label(body, textvariable=self.detail, style="Status.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(8, 12)
        )
        install_row = ttk.Frame(body, style="App.TFrame")
        install_row.grid(row=4, column=0, columnspan=2, sticky="ew")
        self.buttons = []
        ttk.Label(install_row, text="安装驱动", style="Status.TLabel").pack(
            side="left", padx=(0, 8)
        )
        for label, key in [
            ("ST-Link", "stlink"),
            ("J-Link", "jlink"),
            ("CH340 / CH341", "ch340"),
        ]:
            b = ttk.Button(
                install_row,
                text=label,
                width=0,
                command=lambda name=key: self.install(name),
            )
            b.pack(side="left", padx=(0, 8))
            self.buttons.append(b)
        self.log_button = ttk.Button(
            install_row,
            text="安装日志",
            command=self.open_log,
            state="disabled",
            width=0,
        )
        self.log_button.pack(side="right")
        links = ttk.Frame(body, style="App.TFrame")
        links.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        from device_diagnostics import VENDOR_PAGES
        import webbrowser

        for label, key in [
            ("J-Link Software", "jlink"),
            ("ST 官方驱动", "stlink"),
            ("WCH 官方驱动", "ch340"),
            ("CubeProgrammer", "stm32"),
        ]:
            ttk.Button(
                links,
                text=label,
                width=0,
                command=lambda k=key: webbrowser.open(VENDOR_PAGES[k]),
            ).pack(side="left", padx=(0, 8))
        self.status = tk.StringVar(value="等待检测…")
        wrapping_label(body, textvariable=self.status, style="Status.TLabel").grid(
            row=6, column=0, columnspan=2, sticky="ew", pady=(10, 0)
        )
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.schedule(100, self.refresh)

    def cancel_pending(self):
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None

    def schedule(self, delay, action):
        self.cancel_pending()

        def invoke():
            self.pending = None
            action()

        self.pending = self.after(delay, invoke)

    def show_detail(self, _=None):
        selected = self.tree.selection()
        if selected:
            values = self.tree.item(selected[0], "values")
            self.detail.set(values[0] + " · " + values[1] + "\n" + values[2])

    def refresh(self):
        if self.checking or self.installing:
            return
        self.cancel_pending()
        app = self.master
        if app.running or app.ota_page.running or app.ota_page.scanning:
            if self.installed_family:
                self.status.set(self.install_notice + "\n等待当前设备任务结束后复查。")
                self.schedule(800, self.refresh)
            else:
                self.status.set("请等待当前设备任务结束后再检测。")
            return
        self.checking = True
        self.check_button.configure(state="disabled")
        self.status.set("正在检测 USB、驱动与组件…")
        result = {}
        jlink = (
            app.universal_page.executable.get()
            if app.universal_page.backend.get() == "ARM / J-Link SWD"
            else ""
        )

        def work():
            try:
                import universal

                result["data"] = universal.discovery_snapshot(jlink)
            except Exception as error:
                result["error"] = str(error)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def poll():
            if worker.is_alive():
                self.schedule(120, poll)
                return
            self.checking = False
            self.check_button.configure(state="normal")
            if "error" in result:
                self.status.set("检测失败：" + result["error"])
                return
            self.snapshot = result["data"]
            from device_diagnostics import diagnostic_rows, driver_status

            self.tree.delete(*self.tree.get_children())
            for row in diagnostic_rows(self.snapshot):
                self.tree.insert(
                    "", "end", values=(row["name"], row["state"], row["detail"])
                )
            self.master.universal_page.events.put(
                ("auto_devices", self.snapshot["devices"])
            )
            self.status.set(
                (self.install_notice + "\n" if self.install_notice else "")
                + (
                    driver_status(self.snapshot, self.installed_family)
                    if self.installed_family
                    else "检测完成。选中设备可查看处理建议。"
                )
            )

        poll()

    def install(self, name):
        app = self.master
        if self.installing or self.checking:
            return
        if app.running or app.ota_page.running or app.ota_page.scanning:
            self.status.set("请等待当前设备任务结束后再安装。")
            return
        self.cancel_pending()
        self.installing = True
        self.installed_family = None
        self.install_notice = ""
        app.external_busy = True
        app.running = True
        for button in self.buttons + [self.check_button]:
            button.configure(state="disabled")
        self.status.set("等待 Windows 授权并处理签名驱动包…")
        result = {}

        def work():
            try:
                import universal

                with universal.DEVICE_LOCK:
                    result["data"] = install_driver(name)
            except Exception as error:
                result["error"] = str(error)
                result["log"] = getattr(error, "log_path", None)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def poll():
            if worker.is_alive():
                self.schedule(200, poll)
                return
            self.installing = False
            app.external_busy = False
            app.running = False
            for button in self.buttons + [self.check_button]:
                button.configure(state="normal")
            if "error" in result:
                self.status.set(result["error"])
                self.last_log = result.get("log")
            else:
                self.last_log = result["data"]["log"]
                self.installed_family = name
                self.install_notice = result["data"]["message"]
                self.status.set(self.install_notice)
                self.schedule(800, self.refresh)
            self.log_button.configure(state="normal" if self.last_log else "disabled")

        poll()

    def export(self):
        from device_diagnostics import platform_info

        path = filedialog.asksaveasfilename(
            parent=self,
            title="保存本机诊断",
            defaultextension=".json",
            initialfile="YsFlasher-diagnostics.json",
            filetypes=(("JSON", "*.json"),),
        )
        if not path:
            return
        report = {
            "createdAt": datetime.now().astimezone().isoformat(),
            "platform": platform_info(),
            "snapshot": self.snapshot,
        }
        try:
            if self.last_log and Path(self.last_log).is_file():
                report["installLog"] = Path(self.last_log).read_text(
                    encoding="utf-8-sig", errors="replace"
                )
            Path(path).write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.status.set("诊断已保存到所选文件。")
        except OSError as error:
            messagebox.showerror("保存失败", str(error), parent=self)

    def open_log(self):
        if self.last_log and Path(self.last_log).is_file():
            try:
                os.startfile(self.last_log)
            except OSError as error:
                self.status.set("无法打开日志：" + str(error))

    def close(self):
        if self.installing:
            return
        self.cancel_pending()
        self.destroy()
        # Tcl 变量必须在 UI 线程释放，不能留给后续后台导入触发的循环 GC。
        self.detail = None
        self.status = None
