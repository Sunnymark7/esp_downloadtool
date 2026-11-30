"""应用外壳：统一导入、顶层导航、DPI 与任务关闭管理。烧录计划由 universal 负责。"""

import os
from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import zipfile

APP_TITLE = "Ys元思烧录平台"
APP_VERSION = "3.2.0"
USER_MODE = "标准模式"
DEVELOPER_MODE = "开发者模式"


def resource_path(relative):
    root = getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parents[1]))
    return os.path.join(root, relative)


class Esp32FlasherApp(tk.Tk):
    def __init__(self, auto_discovery=True):
        from display import enable_high_dpi, work_area

        enable_high_dpi()
        super().__init__()
        self.title(f"{APP_TITLE} · {APP_VERSION}")
        self.iconbitmap(resource_path("assets/icons/ys-flasher-app-v2.ico"))
        self.ui_scale = self.winfo_fpixels("1i") / 96.0
        left, top, right, bottom = work_area(self)
        width = min(round(880 * self.ui_scale), right - left - 32)
        height = min(
            round(730 * self.ui_scale), bottom - top - round(50 * self.ui_scale)
        )
        self.geometry(f"{width}x{height}+{left+max(0,(right-left-width)//2)}+{top+16}")
        self.minsize(
            min(round(580 * self.ui_scale), width),
            min(round(460 * self.ui_scale), height),
        )
        self.running = False
        self.external_busy = False
        self.configure(bg="#f4f8f7")
        self._configure_style()
        self._build_ui()
        from brand_ui import PageWatermark

        self.page_watermark = PageWatermark(
            self, resource_path("assets/ysneuro-logo-teal.png"), self.ui_scale
        )
        from file_drop import WindowsFileDrop

        self.file_drop = WindowsFileDrop(self, self.load_dropped_files)
        self.resize_timer = None
        self.resize_signature = None
        self.bind("<Configure>", self.schedule_responsive, add="+")
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        from ui_icons import decorate

        decorate(self)
        if auto_discovery:
            self.after(750, self.universal_page.auto_discover)

    def _build_ui(self):
        from brand_ui import BrandHeader
        from universal_ui import UniversalPage
        from ota_ui import OtaPage
        from layout import PageSelector

        shell = ttk.Frame(self, padding=(16, 8, 16, 10), style="App.TFrame")
        shell.pack(fill="both", expand=True)
        header = BrandHeader(
            shell, resource_path("assets/ysneuro-logo-teal.png"), self.ui_scale
        )
        header.pack(fill="x", pady=(0, 4))
        ttk.Button(header, text="驱动与诊断", command=self.show_drivers).place(
            relx=1, x=-8, y=12, anchor="ne"
        )
        self.notebook = ttk.Notebook(shell)
        self.notebook.pack(fill="both", expand=True)
        self.universal_page = UniversalPage(self.notebook)
        self.wired = self.universal_page
        self.notebook.add(self.wired, text="通用烧录")
        self.wireless = PageSelector(self.notebook, "设备类型")
        self.notebook.add(self.wireless, text="无线升级")
        self.ota_page = OtaPage(self.wireless.host)
        self.wireless.add("Wi-Fi OTA", self.ota_page)
        self.headband_page = UniversalPage(self.wireless.host, ble=True)
        self.wireless.add("蓝牙 OTA", self.headband_page)

    def schedule_responsive(self, event):
        if event.widget is not self:
            return
        signature = (event.width, event.height)
        if signature == self.resize_signature:
            return
        self.resize_signature = signature
        if self.resize_timer is not None:
            self.after_cancel(self.resize_timer)
        self.resize_timer = self.after(80, self.apply_responsive)

    def apply_responsive(self):
        self.resize_timer = None
        width = self.winfo_width() / self.ui_scale
        size = 10 if width < 680 else 12 if width > 1150 else 11
        if size != getattr(self, "font_size", 11):
            self.font_size = size
            self._configure_style()
            for page in (self.universal_page, self.headband_page):
                page.log.configure(font=("Microsoft YaHei UI", size))

    def _configure_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        font_size = getattr(self, "font_size", 11)
        scale = self.ui_scale
        px = lambda value: round(value * scale)
        self.option_add("*Font", ("Microsoft YaHei UI", font_size))
        self.option_add("*TCombobox*Listbox.font", ("Microsoft YaHei UI", font_size))
        style.configure(".", font=("Microsoft YaHei UI", font_size))
        style.configure(
            "Section.TLabel",
            background="#f4f8f7",
            foreground="#183b39",
            font=("Microsoft YaHei UI", font_size + 1, "bold"),
        )
        style.configure("App.TCheckbutton", background="#f4f8f7", foreground="#31504c")
        style.configure("App.TFrame", background="#f4f8f7")
        style.configure("Panel.TFrame", background="#ffffff")
        style.configure(
            "PageTitle.TLabel",
            background="#f4f8f7",
            foreground="#183b39",
            font=("Microsoft YaHei UI", 15, "bold"),
        )
        style.configure(
            "Card.TLabelframe",
            background="#ffffff",
            bordercolor="#dce7e3",
            relief="solid",
            borderwidth=1,
        )
        style.configure(
            "Card.TLabelframe.Label",
            background="#ffffff",
            foreground="#234f49",
            font=("Microsoft YaHei UI", font_size, "bold"),
        )
        style.configure("TLabel", background="#ffffff", foreground="#263747")
        style.configure("Muted.TLabel", background="#ffffff", foreground="#626267")
        style.configure("Status.TLabel", background="#f4f8f7", foreground="#526c69")
        style.configure(
            "Primary.TButton",
            background="#007e78",
            foreground="#ffffff",
            padding=(px(16), px(9)),
            width=10,
            font=("Microsoft YaHei UI", font_size, "bold"),
            borderwidth=0,
        )
        style.map(
            "Primary.TButton",
            background=[("disabled", "#c8dcd8"), ("active", "#006a65")],
            foreground=[("disabled", "#536d68")],
        )
        style.configure(
            "Danger.TButton",
            background="#b42318",
            foreground="#ffffff",
            padding=(px(12), px(8)),
            borderwidth=0,
        )
        style.map(
            "Danger.TButton",
            background=[("disabled", "#eef1f0"), ("active", "#982218")],
            foreground=[("disabled", "#6a7773")],
        )
        style.configure(
            "TButton",
            padding=(px(10), px(8)),
            width=8,
            background="#e7efed",
            foreground="#234f49",
            borderwidth=0,
        )
        style.map(
            "TButton",
            background=[
                ("disabled", "#eef2f0"),
                ("pressed", "#c8dfd8"),
                ("active", "#d8e7e3"),
            ],
            foreground=[("disabled", "#6c7c77")],
        )
        style.configure("Compact.TButton", width=5, padding=(px(8), px(8)))
        style.configure("TCheckbutton", background="#ffffff", foreground="#263747")
        style.configure(
            "TEntry",
            fieldbackground="#ffffff",
            foreground="#183b39",
            bordercolor="#b5c9c1",
            padding=px(6),
        )
        style.configure(
            "TCombobox",
            fieldbackground="#ffffff",
            background="#ffffff",
            foreground="#183b39",
            bordercolor="#b5c9c1",
            padding=px(6),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", "#ffffff")],
            selectbackground=[("readonly", "#ffffff")],
            selectforeground=[("readonly", "#183b39")],
        )
        style.configure("TRadiobutton", background="#f4f8f7", foreground="#263747")
        from ui_theme import configure_controls

        configure_controls(self, style)
        style.configure("TNotebook", background="#f4f8f7", borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            padding=(px(20), px(8)),
            background="#e8f0ed",
            foreground="#526c69",
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", "#ffffff")],
            foreground=[("selected", "#007e78")],
        )
        style.configure(
            "Treeview",
            rowheight=round(32 * self.winfo_fpixels("1i") / 96),
            background="#ffffff",
            fieldbackground="#ffffff",
            foreground="#1d1d1f",
            borderwidth=0,
        )
        style.map(
            "Treeview",
            background=[("selected", "#d5ebe5")],
            foreground=[("selected", "#18564d")],
        )
        style.configure(
            "Treeview.Heading",
            background="#f1f1f4",
            foreground="#626267",
            padding=(8, 8),
        )
        style.configure(
            "Green.Horizontal.TProgressbar",
            troughcolor="#dfe7ef",
            background="#007e78",
            lightcolor="#007e78",
            darkcolor="#006a65",
            bordercolor="#dfe7ef",
        )

    def show_page(self, page):
        if page is self.universal_page:
            self.notebook.select(page)
        else:
            self.notebook.select(self.wireless)
            self.wireless.select(page)

    def show_drivers(self):
        from driver_manager import DriverDialog

        dialog = getattr(self, "driver_dialog", None)
        if dialog is not None and dialog.winfo_exists():
            dialog.deiconify()
            dialog.lift()
            dialog.focus_set()
        else:
            self.driver_dialog = DriverDialog(self)

    def choose_firmware(self):
        if self.running or self.ota_page.running or self.ota_page.scanning:
            messagebox.showinfo("任务进行中", "请等待当前任务结束后再导入固件。")
            return
        paths = filedialog.askopenfilenames(
            title="选择固件或一组头环文件",
            filetypes=(
                ("固件与工程", "*.zip *.smpkg *.bin *.hex *.elf *.axf *.gbl *.jflash"),
                ("所有文件", "*.*"),
            ),
        )
        if paths:
            self.load_dropped_files(list(paths))

    def load_dropped_files(self, paths):
        if self.running or self.ota_page.running or self.ota_page.scanning:
            messagebox.showinfo("任务进行中", "请等待当前任务结束后再导入固件。")
            return
        from file_drop import firmware_drop_target

        try:
            target, path = firmware_drop_target(paths)
            if target == "headband_bundle":
                if self.universal_page.load_bundle(path):
                    self.show_page(self.universal_page)
            elif target == "serial":
                if self.universal_page.load_firmware_zip(path):
                    self.show_page(self.universal_page)
            elif target == "headband":
                if self.headband_page.load_image(path):
                    self.show_page(self.headband_page)
            elif target == "universal":
                if self.universal_page.load_image(path):
                    self.show_page(self.universal_page)
            else:
                from batch_ota import image_identity, BatchOtaError

                try:
                    with Path(path).open("rb") as stream:
                        image_identity(stream.read(336))
                except (BatchOtaError, ValueError, OSError):
                    if self.universal_page.load_image(path):
                        self.show_page(self.universal_page)
                else:
                    if self.universal_page.load_image(path):
                        # AirHand 应用可串口更新，也保留到无线页供选择 OTA。
                        self.ota_page.load_firmware(path)
                        self.show_page(self.universal_page)
        except (ValueError, OSError, zipfile.BadZipFile) as error:
            messagebox.showerror("无法导入固件", str(error))

    def on_close(self):
        if self.running or self.ota_page.running or self.ota_page.scanning:
            messagebox.showinfo(
                "任务进行中", "请等待任务结束后关闭，ESP 串口任务可先点击停止。"
            )
            return
        self.universal_page.close_resources()
        self.headband_page.close_resources()
        self.destroy()


if __name__ == "__main__":
    for mode in ("pyocd", "stcgal", "headband", "bleota", "discovery"):
        marker = "--run-" + mode
        if marker in sys.argv:
            # 内部 CLI 的输出统一为 UTF-8，主进程按该编码读取；不依赖系统中文代码页。
            for stream in (sys.stdout, sys.stderr):
                if hasattr(stream, "reconfigure"):
                    stream.reconfigure(encoding="utf-8", errors="replace")
            sys.argv = [sys.argv[0]] + sys.argv[sys.argv.index(marker) + 1 :]
            if mode == "pyocd":
                from pyocd.__main__ import main

                if sys.argv[1:2] == ["load"]:
                    from functools import partial
                    from pyocd.probe.aggregator import DebugProbeAggregator
                    from universal import exact_pyocd_probes

                    DebugProbeAggregator.get_all_connected_probes = staticmethod(
                        partial(
                            exact_pyocd_probes,
                            DebugProbeAggregator.get_all_connected_probes,
                        )
                    )
            elif mode == "stcgal":
                import stcgal.frontend

                original = stcgal.frontend.StcGal.program_mcu

                def checked_program(programmer):
                    from universal import inspect_image

                    image = inspect_image(programmer.opts.code_image.name, "0x0")
                    if (
                        max(a + len(d) for a, d in image.regions)
                        > programmer.protocol.model.code
                    ):
                        raise ValueError("固件超过已识别 STC 程序区容量；未擦写")
                    return original(programmer)

                stcgal.frontend.StcGal.program_mcu = checked_program
                from stcgal.frontend import cli as main
            elif mode == "discovery":
                from probe_discovery import main
            elif mode == "bleota":
                from ble_ota import main
            else:
                from headband_ota import main
            raise SystemExit(main())
    if "--run-esptool" in sys.argv:
        import esptool

        marker = sys.argv.index("--run-esptool")
        result = esptool.main(sys.argv[marker + 1 :])
        raise SystemExit(result if isinstance(result, int) else 0)
    app = Esp32FlasherApp()
    app.mainloop()
