"""通用 MCU 烧录与头环 BLE OTA 页面，共用任务互斥和后台日志。"""

import asyncio
import json
from pathlib import Path
import queue
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from layout import ScrollableContent, wrapping_label
import universal as core


class UniversalPage(ttk.Frame):
    def __init__(self, master, ble=False):
        super().__init__(master, padding=12, style="App.TFrame")
        self.writing = False
        self.ble = ble
        self.events = queue.Queue()
        self.busy = False
        self.devices = []
        self.image = tk.StringVar()
        self.ble_digest = ""
        self.ble_image = None
        self.ble_identities = {}
        self.backend = tk.StringVar(value=next(iter(core.BACKENDS)))
        self.preset = tk.StringVar(value="ESP")
        self.target = tk.StringVar(value=core.HEADBAND)
        self.base = tk.StringVar(value="0x6000")
        self.connection = tk.StringVar()  # 内部连接标识，界面展示名称。
        self.lost_connection = ""
        self.last_backend = None
        self.connection_name = tk.StringVar()
        self.connection_labels = {}
        self.syncing_connection = False
        self.connection.trace_add("write", self.sync_connection_name)
        self.connection_name.trace_add("write", self.sync_connection_id)
        self.bundle = None
        self.esp_package = None
        self.airhand_application = False
        self.cancel_event = threading.Event()
        self.developer_mode = tk.BooleanVar(value=False)
        self.esp_options = {
            name: tk.StringVar(value=value)
            for name, value in {
                "baud": "460800",
                "flash_mode": "keep",
                "flash_freq": "keep",
                "flash_size": "keep",
                "after_flash": "hard-reset",
            }.items()
        }
        self.erase = tk.BooleanVar(value=False)
        self.project = None
        self.queue_rows = []
        self.executable = tk.StringVar()
        self.version = tk.StringVar()
        self.initial_setup = tk.BooleanVar(value=False)
        self.bootloader = tk.StringVar()
        self.bootloader_name = tk.StringVar(value="未选择 Bootloader")
        self.status = tk.StringVar(
            value=(
                "选择或拖入 OTA 包，扫描设备后自动匹配已支持的蓝牙协议。"
                if ble
                else "先选择接口与设备，再校验固件。"
            )
        )
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.scroll = ScrollableContent(self)
        self.scroll.grid(row=0, column=0, sticky="nsew")
        body = self.scroll.content
        body.columnconfigure(0, weight=1)

        if not ble:
            modes = ttk.Frame(body, style="App.TFrame")
            modes.grid(row=0, column=0, sticky="ew", pady=(0, 12))
            for column, (label, value) in enumerate(
                (("标准模式", False), ("开发者模式", True))
            ):
                ttk.Radiobutton(
                    modes,
                    text=label,
                    variable=self.developer_mode,
                    value=value,
                    command=self.developer_changed,
                    style="Choice.TRadiobutton",
                ).grid(row=0, column=column, sticky="w", padx=(0, 8))
        connection = ttk.Frame(body, style="App.TFrame")
        connection.grid(row=1, column=0, sticky="ew")
        connection.columnconfigure(0, weight=1)
        ttk.Label(connection, text="连接设备", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 10)
        )
        row = 1
        if not ble:
            pair = ttk.Frame(connection, style="App.TFrame")
            pair.grid(row=row, column=0, sticky="ew")
            row += 1
            pair.columnconfigure(0, weight=1, uniform="choice")
            pair.columnconfigure(1, weight=1, uniform="choice")
            self.profile_label = ttk.Label(pair, text="芯片系列", style="Status.TLabel")
            self.profile_label.grid(row=0, column=0, sticky="w")
            self.backend_label = ttk.Label(pair, text="连接方式", style="Status.TLabel")
            self.backend_label.grid(row=0, column=1, sticky="w", padx=(12, 0))
            self.profile_box = ttk.Combobox(
                pair,
                textvariable=self.preset,
                values=list(core.PRESETS),
                state="readonly",
                width=1,
            )
            self.profile_box.grid(row=1, column=0, sticky="ew", pady=(4, 8))
            self.profile_box.bind("<<ComboboxSelected>>", self.profile_changed)
            self.backend_box = ttk.Combobox(
                pair,
                textvariable=self.backend,
                values=list(core.BACKENDS),
                state="readonly",
                width=1,
            )
            self.backend_box.grid(
                row=1, column=1, sticky="ew", padx=(12, 0), pady=(4, 8)
            )
            self.backend_box.bind("<<ComboboxSelected>>", self.backend_changed)
            self.choice_pair = pair
            self.narrow = None
            pair.bind("<Configure>", lambda event: self.reflow(event.width))
            ttk.Label(connection, text="芯片型号", style="Status.TLabel").grid(
                row=row, column=0, sticky="w"
            )
            row += 1
            self.target_box = ttk.Combobox(
                connection, textvariable=self.target, values=[], width=1
            )
            self.target_box.grid(row=row, column=0, sticky="ew", pady=(4, 8))
            row += 1
        ttk.Label(
            connection,
            text="蓝牙设备" if ble else "串口 / 下载器",
            style="Status.TLabel",
        ).grid(row=row, column=0, sticky="w")
        row += 1
        devices = ttk.Frame(connection, style="App.TFrame")
        devices.grid(row=row, column=0, sticky="ew", pady=(4, 0))
        row += 1
        devices.columnconfigure(0, weight=1)
        self.connection_box = ttk.Combobox(
            devices, textvariable=self.connection_name, values=[], width=1
        )
        self.connection_box.grid(row=0, column=0, sticky="ew")
        self.connection_box.bind(
            "<<ComboboxSelected>>", lambda _: self.device_summary()
        )
        self.scan_button = ttk.Button(
            devices, text="扫描", command=self.scan, style="Compact.TButton"
        )
        self.scan_button.grid(row=0, column=1, padx=(8, 0))
        self.probe_button = ttk.Button(
            devices,
            text="读取信息" if ble else "识别",
            command=self.probe,
            style="Compact.TButton",
        )
        self.probe_button.grid(row=0, column=2, padx=(8, 0))
        self.device_info = wrapping_label(
            connection,
            text=(
                "支持头环与 SleepMon；连接后核对实际设备身份。"
                if ble
                else "自动识别不成功时，可手动选择型号。"
            ),
            style="Status.TLabel",
        )
        self.device_info.grid(row=row, column=0, sticky="ew", pady=(6, 0))

        ttk.Separator(body).grid(row=2, column=0, sticky="ew", pady=16)
        firmware = ttk.Frame(body, style="App.TFrame")
        firmware.grid(row=3, column=0, sticky="ew")
        firmware.columnconfigure(0, weight=1)
        ttk.Label(
            firmware, text="升级固件" if ble else "烧录固件", style="Section.TLabel"
        ).grid(row=0, column=0, sticky="w")
        ttk.Button(
            firmware,
            text="选择 OTA 包" if ble else "选择文件",
            command=self.choose_image,
        ).grid(row=0, column=1, sticky="e")
        self.image_name = tk.StringVar(value="拖入固件文件，或点击选择")
        wrapping_label(
            firmware, textvariable=self.image_name, style="Status.TLabel"
        ).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        if ble:
            ttk.Label(firmware, text="目标版本", style="Status.TLabel").grid(
                row=2, column=0, sticky="w", pady=(12, 4)
            )
            self.version_entry = ttk.Entry(firmware, textvariable=self.version, width=1)
            self.version_entry.grid(row=3, column=0, columnspan=2, sticky="ew")
            wrapping_label(
                firmware,
                text="SMPKG / ZIP 自动读取版本；裸 GBL 未提供版本时需填写升级后应读到的版本。",
                style="Muted.TLabel",
            ).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        else:
            self.headband_setup = ttk.Frame(firmware, style="App.TFrame")
            self.headband_setup.grid(
                row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0)
            )
            self.headband_setup.columnconfigure(0, weight=1)
            ttk.Label(self.headband_setup, text="烧录模式", style="Status.TLabel").grid(
                row=0, column=0, columnspan=2, sticky="w", pady=(0, 6)
            )
            self.mode_buttons = []
            for column, (label, value) in enumerate(
                (("仅更新应用", False), ("完整烧录", True))
            ):
                self.headband_setup.columnconfigure(
                    column, weight=1, uniform="deployment"
                )
                button = ttk.Radiobutton(
                    self.headband_setup,
                    text=label,
                    value=value,
                    variable=self.initial_setup,
                    command=self.deployment_changed,
                    style="Mode.TRadiobutton",
                )
                button.grid(
                    row=1,
                    column=column,
                    sticky="ew",
                    padx=(0, 4) if column == 0 else (4, 0),
                )
                self.mode_buttons.append(button)
            self.boot_files = ttk.Frame(self.headband_setup, style="App.TFrame")
            self.boot_files.columnconfigure(0, weight=1)
            self.boot_files.grid(
                row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0)
            )
            wrapping_label(
                self.boot_files,
                textvariable=self.bootloader_name,
                style="Status.TLabel",
            ).grid(row=0, column=0, sticky="ew")
            ttk.Button(
                self.boot_files, text="选择引导", command=self.choose_bootloader
            ).grid(row=0, column=1, padx=(8, 0))
            self.boot_files.grid_remove()
            self.headband_setup.grid_remove()
            self.queue_frame = ttk.Frame(firmware, style="App.TFrame")
            self.queue_frame.grid(
                row=3, column=0, columnspan=2, sticky="ew", pady=(12, 0)
            )
            self.queue_frame.columnconfigure(0, weight=1)
            ttk.Label(self.queue_frame, text="烧录队列", style="Status.TLabel").grid(
                row=0, column=0, sticky="w"
            )
            ttk.Button(
                self.queue_frame,
                text="清空",
                style="Compact.TButton",
                command=self.clear_queue,
            ).grid(row=0, column=1, sticky="e")
            self.queue_tools = ttk.Frame(self.queue_frame, style="App.TFrame")
            self.queue_tools.grid(row=0, column=0, sticky="e")
            for text, command in [
                ("添加固件", self.add_firmware),
                ("编辑地址", self.edit_address),
                ("移除", self.remove_firmware),
            ]:
                button = ttk.Button(
                    self.queue_tools,
                    text=text,
                    command=command,
                    style="Compact.TButton",
                )
                button.pack(side="left", padx=(4, 0))
                if text == "添加固件":
                    self.add_button = button
                elif text == "编辑地址":
                    self.edit_button = button
            self.queue_tree = ttk.Treeview(
                self.queue_frame,
                columns=("role", "file", "address", "state"),
                show="headings",
                height=3,
                selectmode="browse",
            )
            for column, title, width, stretch in [
                ("role", "类型", 85, False),
                ("file", "文件", 180, True),
                ("address", "地址", 75, False),
                ("state", "状态", 70, False),
            ]:
                self.queue_tree.heading(column, text=title)
                self.queue_tree.column(
                    column,
                    width=round(width * self.app().ui_scale),
                    minwidth=round(55 * self.app().ui_scale),
                    stretch=stretch,
                )
            self.queue_tree.grid(
                row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0)
            )
            self.queue_tree.bind(
                "<Configure>", lambda event: self.fit_queue(event.width)
            )
            self.queue_tree.bind("<Double-1>", lambda event: self.edit_address())
            self.queue_frame.grid_remove()
            self.advanced_open = tk.BooleanVar(value=False)
            self.advanced_toggle = ttk.Checkbutton(
                firmware,
                text="高级设置 · 已收起",
                variable=self.advanced_open,
                command=self.toggle_advanced,
                style="Toggle.TCheckbutton",
            )
            self.advanced_toggle.grid(
                row=4, column=0, columnspan=2, sticky="w", pady=(10, 0)
            )
            self.advanced = ttk.Frame(firmware, style="App.TFrame")
            self.advanced.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(8, 0))
            self.advanced.columnconfigure(0, weight=1)
            ttk.Label(self.advanced, text="BIN 起始地址", style="Status.TLabel").grid(
                row=0, column=0, sticky="w"
            )
            ttk.Entry(self.advanced, textvariable=self.base, width=1).grid(
                row=1, column=0, columnspan=2, sticky="ew", pady=(4, 10)
            )
            self.developer_fields = ttk.Frame(self.advanced, style="App.TFrame")
            self.developer_fields.grid(row=2, column=0, columnspan=2, sticky="ew")
            self.developer_fields.columnconfigure(0, weight=1)
            ttk.Label(
                self.developer_fields, text="烧录组件", style="Status.TLabel"
            ).grid(row=2, column=0, sticky="w")
            ttk.Entry(
                self.developer_fields, textvariable=self.executable, width=1
            ).grid(row=3, column=0, sticky="ew", pady=(4, 8))
            ttk.Button(
                self.developer_fields, text="选择", command=self.choose_tool
            ).grid(row=3, column=1, padx=(8, 0), pady=(4, 8))
            self.targets_button = ttk.Button(
                self.developer_fields, text="查看支持型号", command=self.targets
            )
            self.targets_button.grid(row=4, column=0, sticky="w")
            self.esp_fields = ttk.Frame(self.developer_fields, style="App.TFrame")
            self.esp_fields.grid(
                row=5, column=0, columnspan=2, sticky="ew", pady=(10, 0)
            )
            for i, (name, label, values) in enumerate(
                [
                    (
                        "baud",
                        "串口速率",
                        ("115200", "230400", "460800", "921600", "1500000"),
                    ),
                    (
                        "flash_mode",
                        "Flash 模式",
                        ("keep", "dio", "qio", "dout", "qout"),
                    ),
                    ("flash_freq", "Flash 频率", ("keep", "20m", "26m", "40m", "80m")),
                    (
                        "flash_size",
                        "Flash 容量",
                        ("keep", "detect", "2MB", "4MB", "8MB", "16MB", "32MB", "64MB"),
                    ),
                    (
                        "after_flash",
                        "写后复位",
                        ("hard-reset", "soft-reset", "no-reset", "no-reset-stub"),
                    ),
                ]
            ):
                row, column = divmod(i, 2)
                self.esp_fields.columnconfigure(column, weight=1, uniform="esp-options")
                ttk.Label(self.esp_fields, text=label, style="Status.TLabel").grid(
                    row=row * 2, column=column, sticky="w", pady=(6, 3)
                )
                ttk.Combobox(
                    self.esp_fields,
                    textvariable=self.esp_options[name],
                    values=values,
                    width=1,
                ).grid(row=row * 2 + 1, column=column, sticky="ew", padx=(0, 8))
            ttk.Checkbutton(
                self.esp_fields,
                text="整片擦除（仅在开启时执行）",
                variable=self.erase,
                style="Danger.Toggle.TCheckbutton",
            ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))
            self.advanced.grid_remove()
        self.log_button = ttk.Button(body, text="查看日志", command=self.toggle_log)
        self.log_button.grid(row=5, column=0, sticky="w", pady=(4, 0))
        self.log = tk.Text(
            body,
            height=7,
            width=1,
            wrap="word",
            state="disabled",
            bg="#ffffff",
            fg="#31504c",
            relief="flat",
            padx=10,
            pady=10,
        )
        self.log.grid(row=6, column=0, sticky="ew", pady=(8, 0))
        self.log.grid_remove()
        footer = ttk.Frame(self, style="App.TFrame", padding=(0, 12, 0, 0))
        footer.grid(row=1, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        wrapping_label(footer, textvariable=self.status, style="Status.TLabel").grid(
            row=0, column=0, sticky="ew", padx=(0, 12)
        )
        self.start = ttk.Button(
            footer,
            text="开始升级" if ble else "开始烧录",
            command=self.flash,
            style="Primary.TButton",
        )
        self.start.grid(row=0, column=1, sticky="e")
        self.stop_button = ttk.Button(
            footer, text="停止", style="Danger.TButton", command=self.cancel_event.set
        )
        self.stop_button.grid(row=0, column=2, padx=(8, 0))
        self.stop_button.grid_remove()
        self.activity = ttk.Progressbar(
            footer, mode="indeterminate", style="Green.Horizontal.TProgressbar"
        )
        self.activity.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.activity.grid_remove()
        if not ble:
            self.profile_changed()
            self.developer_changed()
        self.drain_timer = self.after(80, self.drain)

    def lock_inputs(self):
        # 锁定当前页面参数，防止任务期间显示的目标与实际执行快照不一致。
        self.input_states = []

        def visit(widget):
            for child in widget.winfo_children():
                if isinstance(
                    child,
                    (
                        ttk.Entry,
                        ttk.Combobox,
                        ttk.Button,
                        ttk.Checkbutton,
                        ttk.Radiobutton,
                    ),
                ):
                    self.input_states.append((child, str(child.cget("state"))))
                    child.configure(state="disabled")
                visit(child)

        visit(self.scroll.content)

    def unlock_inputs(self):
        for widget, state in getattr(self, "input_states", []):
            if widget.winfo_exists():
                widget.configure(state=state)
        self.input_states = []

    def reflow(self, width):
        """窄窗口把两列参数改为上下排列，不通过压缩文字隐藏信息。"""
        narrow = width < 640 * self.app().ui_scale
        if narrow == self.narrow:
            return
        self.narrow = narrow
        self.choice_pair.columnconfigure(1, weight=0 if narrow else 1)
        self.backend_label.grid_configure(
            row=2 if narrow else 0,
            column=0 if narrow else 1,
            padx=0 if narrow else (12, 0),
        )
        self.backend_box.grid_configure(
            row=3 if narrow else 1,
            column=0 if narrow else 1,
            padx=0 if narrow else (12, 0),
        )

    def sync_connection_name(self, *_):
        if self.syncing_connection:
            return
        self.syncing_connection = True
        try:
            raw = self.connection.get()
            if raw:
                self.lost_connection = ""
            label = next(
                (
                    label
                    for label, identifier in self.connection_labels.items()
                    if identifier == raw
                ),
                raw,
            )
            self.connection_name.set(label)
        finally:
            self.syncing_connection = False

    def sync_connection_id(self, *_):
        if self.syncing_connection:
            return
        self.syncing_connection = True
        try:
            label = self.connection_name.get()
            self.connection.set(self.connection_labels.get(label, label))
            if self.connection.get():
                self.lost_connection = ""
        finally:
            self.syncing_connection = False

    def update_devices(self, rows, automatic=False):
        # 自动刷新只更新变化的枚举结果，保留用户选择和已读取的信息。
        if (
            automatic
            and getattr(self, "discovery_seen", False)
            and rows == self.devices
        ):
            return
        self.discovery_seen = True
        old_ids = {d["id"] for d in self.devices if d["id"]}
        had_selection = bool(self.connection.get())
        if self.connection.get() in old_ids and self.connection.get() not in {
            d["id"] for d in rows
        }:
            self.lost_connection = self.connection.get()
            self.connection.set("")
        self.devices = rows
        backend = core.BACKENDS[self.backend.get()]

        def matches(device):
            return (
                bool(device.get("id"))
                if self.ble
                else core.device_matches(device, backend)
            )

        current = next((d for d in rows if d["id"] == self.connection.get()), None)
        if not automatic and current is not None and not matches(current):
            self.connection.set("")
            had_selection = False
        ordered = core.preferred_devices([d for d in rows if matches(d)])
        import re

        names = [
            re.sub(r"\s*\([^)]*COM\d+[^)]*\)", "", d["name"], flags=re.I).strip()
            or d.get("kind", "设备")
            for d in ordered
        ]
        self.connection_labels = {}
        from collections import Counter

        totals = Counter(names)
        if not hasattr(self, "device_ordinals"):
            self.device_ordinals = {}
        for device, name in zip(ordered, names):
            numbers = self.device_ordinals.setdefault(name, {})
            if device["id"] not in numbers:
                numbers[device["id"]] = len(numbers) + 1
            label = (
                f"{name} · 设备 {numbers[device['id']]}" if totals[name] > 1 else name
            )
            if device.get("ready") is False:
                label += " · 需处理"
            elif backend in device.get("missingTools", []):
                label += " · 缺少组件"
            if device.get("transport") and device.get("physical") is False:
                label += " · " + device["transport"]
            while label in self.connection_labels:
                label += "（" + device.get("kind", "设备") + "）"
            self.connection_labels[label] = device["id"]
        self.connection_box.configure(values=list(self.connection_labels))
        self.sync_connection_name()
        candidates = [
            d
            for d in ordered
            if matches(d)
            and d.get("ready", True)
            and backend not in d.get("missingTools", [])
        ]
        # 一个实体 USB 串口可自动匹配；系统虚拟串口不会阻止匹配，也不抢占选择。
        candidate = core.automatic_device(candidates)
        if (
            not self.connection.get()
            and not had_selection
            and not self.lost_connection
            and candidate is not None
        ):
            self.connection.set(candidate["id"])
        self.device_summary()

    def auto_discover(self):
        """只枚举 USB/串口，不握手 MCU、不扫描蓝牙、不复位目标。"""
        app = self.app()
        jlink = (
            self.executable.get()
            if core.BACKENDS[self.backend.get()] == "jlink"
            else ""
        )
        if not app.running and not getattr(self, "discovering", False):
            self.discovering = True

            def work():
                try:
                    rows = core.enumerate_devices(jlink)
                    self.events.put(("auto_devices", rows))
                except Exception as error:
                    self.events.put(("discovery_error", str(error)))
                finally:
                    self.discovering = False

            threading.Thread(target=work, daemon=True).start()
        self.discovery_timer = self.after(8000, self.auto_discover)

    def device_summary(self):
        backend = core.BACKENDS[self.backend.get()]
        compatible = [
            d
            for d in self.devices
            if d.get("id") and (self.ble or core.device_matches(d, backend))
        ]
        ready = [
            d
            for d in compatible
            if d.get("ready", True) and backend not in d.get("missingTools", [])
        ]
        probes = sum(d.get("kind", "串口") != "串口" for d in ready)
        text = (
            f"发现 {len(ready)} 台蓝牙设备"
            if self.ble
            else f"当前接口：{probes} 个下载器 / {len(ready)-probes} 个串口可用"
        )
        pending = len(compatible) - len(ready)
        if pending:
            text += f" · {pending} 个需要处理驱动或组件"
        selected = next(
            (d for d in compatible if d["id"] == self.connection.get()), None
        )
        if (
            selected
            and selected.get("physical") is True
            and selected.get("ready", True)
        ):
            text += " · " + selected["name"]
        if self.lost_connection and not self.connection.get():
            text = "原设备已断开，请重新选择要操作的设备。"
        elif selected and selected.get("ready") is False:
            text = selected.get("target", text)
        elif selected and backend in selected.get("missingTools", []):
            text = "USB 接口可用，但缺少厂商烧录组件；请打开驱动与诊断。"
        elif not compatible:
            all_ready = [d for d in self.devices if d.get("id")]
            text = "当前接口未发现设备" + (
                "；已检测到 "
                + " / ".join(d["name"] for d in core.preferred_devices(all_ready)[:2])
                + "，请切换匹配的连接方式。"
                if all_ready
                else "，请检查连接或打开驱动与诊断。"
            )
        warnings = [d["name"] for d in self.devices if not d.get("id")]
        if warnings:
            text += " · 部分枚举失败，详情见日志"
        self.device_info.configure(text=text)

    def developer_changed(self):
        if self.ble:
            return
        if self.developer_mode.get():
            self.developer_fields.grid()
            self.queue_tools.grid()
            self.advanced_open.set(True)
        else:
            self.developer_fields.grid_remove()
            self.queue_tools.grid_remove()
            self.erase.set(False)
        self.toggle_advanced()

    def toggle_advanced(self):
        title = "高级设置" if self.developer_mode.get() else "地址设置"
        if self.advanced_open.get():
            self.advanced.grid()
        else:
            self.advanced.grid_remove()
        self.advanced_toggle.configure(
            text=title + (" · 已展开" if self.advanced_open.get() else " · 已收起")
        )

    def toggle_log(self):
        if self.log.winfo_manager():
            self.log.grid_remove()
            self.log_button.configure(text="查看日志")
        else:
            self.log.grid()
            self.log_button.configure(text="收起日志")

    def app(self):
        return self.winfo_toplevel()

    def profile_changed(self, _=None):
        backend, target, base = core.PRESETS[self.preset.get()]
        self.backend.set(next(k for k, v in core.BACKENDS.items() if v == backend))
        self.target.set(target)
        self.base.set(base)
        self.backend_changed()
        self.deployment_changed()
        if self.preset.get() == "头环":
            self.headband_setup.grid()
        else:
            self.headband_setup.grid_remove()

    def backend_changed(self, _=None):
        backend = core.BACKENDS[self.backend.get()]
        if backend != self.last_backend:
            self.lost_connection = ""
        self.last_backend = backend
        self.executable.set(core.tool_path(backend))
        if backend == "pyocd":
            self.targets_button.grid()
        else:
            self.targets_button.grid_remove()
        if backend == "esp":
            from esptool.targets import CHIP_LIST

            self.target_box.configure(values=["auto"] + CHIP_LIST)
        elif backend == "stc":
            self.target_box.configure(
                values=["auto", "stc89", "stc12", "stc15", "stc8", "stc8d", "stc8g"]
            )
        else:
            self.target_box.configure(values=[])
        if backend == "esp":
            self.esp_fields.grid()
        else:
            self.esp_fields.grid_remove()
        if self.devices:
            self.update_devices(self.devices)

    def choose_tool(self):
        path = filedialog.askopenfilename(filetypes=[("厂商工具", "*.exe")])
        if path:
            self.executable.set(path)
            from vendor_tools import remember_tool

            try:
                remember_tool(core.BACKENDS[self.backend.get()], path)
            except (OSError, ValueError) as error:
                self.status.set("本次使用所选工具；路径未保存：" + str(error))
            else:
                self.status.set("工具路径已保存，切换接口或重启后仍可使用。")

    def deployment_changed(self):
        if self.initial_setup.get():
            self.boot_files.grid()
        else:
            self.boot_files.grid_remove()
        self.refresh_queue()
        self.status.set(
            "完整烧录：先写入并验证 Bootloader，再写入应用固件。"
            if self.initial_setup.get()
            else (
                "仅更新应用固件，保留设备已有 Bootloader。"
                if self.preset.get() == "头环"
                else "先选择接口与设备，再校验固件。"
            )
        )

    def choose_bootloader(self):
        app = self.app()
        if app.running or app.ota_page.running or app.ota_page.scanning:
            return
        path = filedialog.askopenfilename(
            title="选择匹配的头环 Bootloader",
            filetypes=(("Bootloader", "*.hex *.bin *.elf *.axf"),),
        )
        if path:
            self.load_bootloader(path)

    def load_bootloader(self, path):
        try:
            image = core.inspect_image(path, "0x0")
            core.validate_bootloader(image)
            self.bootloader.set(str(Path(path).resolve()))
            self.bootloader_name.set(Path(path).name)
            self.status.set("Bootloader 已校验，请选择应用固件。")
            self.refresh_queue()
            return True
        except Exception as error:
            messagebox.showerror("Bootloader 校验失败", str(error))
            return False

    def fit_queue(self, width):
        # 固定信息列在窄窗口收紧，文件名列吸收剩余宽度，地址和状态始终可见。
        narrow = width < 570 * self.app().ui_scale
        for column, normal, compact in [
            ("role", 85, 72),
            ("address", 75, 68),
            ("state", 70, 64),
        ]:
            self.queue_tree.column(
                column,
                width=round((compact if narrow else normal) * self.app().ui_scale),
            )

    def close_resources(self):
        if self.bundle:
            self.bundle.close()
            self.bundle = None
        if self.esp_package:
            self.esp_package.close()
            self.esp_package = None

    def start_import(self, loader, event_kind=None):
        app = self.app()
        if (
            app.running
            or app.external_busy
            or app.ota_page.running
            or app.ota_page.scanning
        ):
            return False
        self.importing = True
        self.import_message = "固件已解析，可直接开始烧录。"

        def work():
            candidate = loader()
            self.events.put((event_kind, candidate) if event_kind else candidate)

        self.task(work)
        self.status.set("正在解析固件包…")
        return True

    def load_esp_package(self, path):
        from esp_package import load_package

        return self.start_import(lambda: load_package(path), "esp_import")

    def load_firmware_zip(self, path):
        from esp_package import load_package
        from headband_package import is_headband_zip, load_bundle

        prefer_headband = self.preset.get() == "头环"

        def load():
            from sleepmon_package import is_sleepmon_package
            from ble_ota import load_image

            if is_sleepmon_package(path):
                return "ble_import", load_image(path)
            # ZIP 分类也会读压缩文件，和解包一起放在后台；失败不替换当前队列。
            if is_headband_zip(path, prefer_headband=prefer_headband):
                return "headband_import", load_bundle([path])
            return "esp_import", load_package(path)

        return self.start_import(load)

    def apply_esp_package(self, candidate):
        self.close_resources()
        self.esp_package = candidate
        from airhand_serial import application_info

        self.airhand_application = False
        if len(candidate.entries) == 1:
            with Path(candidate.entries[0].path).open("rb") as stream:
                self.airhand_application = bool(application_info(stream.read(336)))
        self.preset.set("AirHand" if self.airhand_application else "ESP")
        self.profile_changed()
        self.target.set(str(candidate.settings.get("chip", "auto")))
        for name, var in self.esp_options.items():
            defaults = {
                "baud": "460800",
                "flash_mode": "keep",
                "flash_freq": "keep",
                "flash_size": "keep",
                "after_flash": "hard-reset",
            }
            var.set(str(candidate.settings.get(name, defaults[name])))
        self.image.set(candidate.source)
        self.image_name.set(Path(candidate.source).name)
        self.bootloader.set("")
        self.initial_setup.set(False)
        self.project = None
        self.refresh_queue()
        self.status.set(
            "AirHand 应用已导入：开始烧录时读取设备分区与启动槽，仅更新应用。"
            if self.airhand_application
            else f"已解析 {len(candidate.entries)} 个固件，可直接开始烧录。"
        )
        self.after(50, lambda: self.scroll.ensure_visible(self.queue_frame))

        self.import_message = self.status.get()

    def add_firmware(self):
        if not self.developer_mode.get() or self.app().running:
            return
        if self.esp_package:
            path = filedialog.askopenfilename(
                title="添加 BIN", filetypes=(("BIN", "*.bin"),)
            )
            if not path:
                return
            from tkinter import simpledialog

            value = simpledialog.askstring(
                "写入地址",
                "请输入该 BIN 的写入地址：",
                parent=self,
                initialvalue="0x10000",
            )
            if value is None:
                return
            try:
                from esp_package import Entry, role_for

                entry = Entry(str(Path(path).resolve()), int(value, 0), role_for(path))
                self.esp_package.entries.append(entry)
                try:
                    self.esp_package.snapshot()
                except Exception:
                    self.esp_package.entries.pop()
                    raise
                self.refresh_queue()
            except Exception as error:
                messagebox.showerror("不能添加", str(error))
        else:
            self.app().choose_firmware()

    def edit_address(self):
        if not self.developer_mode.get() or self.app().running:
            return
        selection = self.queue_tree.selection()
        if not selection:
            return
        key = selection[0]
        from tkinter import simpledialog

        if self.esp_package and key.startswith("esp"):
            entry = self.esp_package.entries[int(key[3:])]
            old = entry.address
            value = simpledialog.askstring(
                "写入地址", "修改 BIN 起始地址：", parent=self, initialvalue=hex(old)
            )
            if value is None:
                return
            try:
                entry.address = int(value, 0)
                self.esp_package.snapshot()
            except Exception as error:
                entry.address = old
                messagebox.showerror("地址无效", str(error))
                return
        elif key == "app" and Path(self.image.get()).suffix.lower() == ".bin":
            value = simpledialog.askstring(
                "写入地址",
                "修改 BIN 起始地址：",
                parent=self,
                initialvalue=self.base.get(),
            )
            if value is None:
                return
            try:
                core.inspect_image(self.image.get(), value)
            except Exception as error:
                messagebox.showerror("地址无效", str(error))
                return
            self.base.set(value)
        else:
            messagebox.showinfo(
                "文件地址", "HEX / ELF 使用文件中的真实地址；引导区地址由头环配置固定。"
            )
            return
        self.refresh_queue()

    def remove_firmware(self):
        if not self.developer_mode.get() or self.app().running:
            return
        selection = self.queue_tree.selection()
        if not selection:
            return
        key = selection[0]
        if self.esp_package and key.startswith("esp"):
            self.esp_package.entries.pop(int(key[3:]))
            if not self.esp_package.entries:
                self.clear_queue()
                return
        elif key == "app":
            self.image.set("")
            self.image_name.set("未选择应用固件")
        elif key == "boot":
            self.bootloader.set("")
            self.bootloader_name.set("未选择 Bootloader")
        elif key == "project":
            self.project = None
        self.refresh_queue()

    def clear_queue(self):
        if self.app().running:
            return
        self.image.set("")
        self.airhand_application = False
        self.bootloader.set("")
        self.project = None
        self.image_name.set("拖入固件文件、ZIP 或多个头环文件")
        self.bootloader_name.set("未选择 Bootloader")
        self.initial_setup.set(False)
        self.deployment_changed()
        self.close_resources()
        self.refresh_queue()
        self.status.set("已清空固件队列。")

    def refresh_queue(self):
        if self.ble or not hasattr(self, "queue_tree"):
            return
        rows = []
        if self.esp_package:
            rows = [
                (
                    f"esp{i}",
                    entry.role,
                    Path(entry.path).name,
                    (
                        "自动识别启动槽"
                        if self.airhand_application
                        else hex(entry.address)
                    ),
                    "待烧录",
                )
                for i, entry in enumerate(self.esp_package.entries)
            ]
        if self.preset.get() == "头环" and self.bootloader.get():
            rows.append(
                (
                    "boot",
                    "Bootloader",
                    Path(self.bootloader.get()).name,
                    "0x0",
                    "待烧录" if self.initial_setup.get() else "保留",
                )
            )
        if self.image.get() and not self.esp_package:
            rows.append(
                (
                    "app",
                    "应用固件",
                    Path(self.image.get()).name,
                    (
                        "自动识别启动槽"
                        if self.airhand_application
                        else (
                            self.base.get()
                            if Path(self.image.get()).suffix.lower() == ".bin"
                            else "0x6000" if self.preset.get() == "头环" else "镜像地址"
                        )
                    ),
                    "待烧录",
                )
            )
        if self.preset.get() == "头环" and self.project:
            rows.append(("project", "JFlash 配置", self.project["name"], "SWD", "参考"))
        if self.esp_package:
            self.add_button.pack(side="left", before=self.edit_button, padx=(4, 0))
        else:
            self.add_button.pack_forget()
        self.queue_rows = rows
        self.queue_tree.delete(*self.queue_tree.get_children())
        for key, *values in rows:
            self.queue_tree.insert("", "end", iid=key, values=values)
        self.queue_tree.configure(height=max(1, min(len(rows), 5)))
        if rows:
            self.queue_frame.grid()
        else:
            self.queue_frame.grid_remove()

    def queue_status(self, key, state):
        if not self.ble and self.queue_tree.exists(key):
            self.queue_tree.set(key, "state", state)

    def load_bundle(self, paths):
        from headband_package import load_bundle

        return self.start_import(lambda: load_bundle(paths), "headband_import")

    def apply_headband_package(self, candidate):
        # 全部检查通过才替换当前集合；失败时保留原先选择。
        old = self.bundle
        if self.esp_package:
            self.esp_package.close()
            self.esp_package = None
        self.bundle = candidate
        self.airhand_application = False
        self.preset.set("头环")
        self.profile_changed()
        self.project = candidate.project
        self.image.set(candidate.application.path if candidate.application else "")
        self.bootloader.set(candidate.bootloader.path if candidate.bootloader else "")
        self.image_name.set(candidate.source)
        self.bootloader_name.set(
            Path(self.bootloader.get()).name
            if self.bootloader.get()
            else "未选择 Bootloader"
        )
        self.initial_setup.set(bool(candidate.bootloader))
        self.deployment_changed()
        if old:
            old.close()
        self.refresh_queue()
        self.after(50, lambda: self.scroll.ensure_visible(self.queue_frame))
        self.status.set(
            "固件已解析，选择设备后可直接烧录。"
            if candidate.application
            else "已解析，请补充应用固件后开始烧录。"
        )
        self.import_message = self.status.get()

    def choose_image(self):
        if not self.ble:
            self.app().choose_firmware()
            return
        app = self.app()
        if app.running or app.ota_page.running or app.ota_page.scanning:
            return
        path = filedialog.askopenfilename(
            title="选择蓝牙 OTA 包", filetypes=[("OTA 固件包", "*.smpkg *.zip *.gbl")]
        )
        if path:
            self.load_image(path)

    def apply_ble_image(self, image):
        self.ble_image = image
        self.ble_digest = image.fingerprint
        self.image.set(image.source)
        self.image_name.set(Path(image.source).name)
        self.version.set(image.version)
        packaged = Path(image.source).suffix.lower() in (".smpkg", ".zip")
        self.version_entry.configure(state="readonly" if packaged else "normal")
        self.status.set(
            image.description
            + (" · " + image.version if image.version else " · 请填写目标版本")
        )

    def load_image(self, path):
        app = self.app()
        if self.busy or app.running or app.ota_page.running or app.ota_page.scanning:
            return False
        try:
            if self.ble:
                from ble_ota import load_image

                self.apply_ble_image(load_image(path))
                return True
            else:
                image = core.inspect_image(path, self.base.get())
                from airhand_serial import application_info

                airhand = (
                    application_info(image.regions[0][1])
                    if image.kind == "bin"
                    else None
                )
                if airhand:
                    self.preset.set("AirHand")
                    self.profile_changed()
                elif self.preset.get() == "头环":
                    if self.initial_setup.get() and image.kind == "bin":
                        # BIN 无地址：只有首次模式且向量表明确落在引导区时，才作为 Bootloader。
                        candidate = core.Image(
                            image.path, [(0, image.regions[0][1])], "bin"
                        )
                        try:
                            core.validate_bootloader(candidate)
                        except ValueError:
                            pass
                        else:
                            return self.load_bootloader(path)
                    if self.initial_setup.get() and image.regions[0][0] == 0:
                        return self.load_bootloader(path)
                    core.validate_target(
                        image,
                        core.BACKENDS[self.backend.get()],
                        self.target.get(),
                        True,
                    )
                description = "；".join(
                    f"{hex(a)} + {len(d)} 字节" for a, d in image.regions[:5]
                )
                self.airhand_application = bool(airhand)
                if airhand:
                    description = f"AirHand {airhand['version']} 应用 · 串口烧录时自动读取启动槽；也可切换无线升级。"
            if self.esp_package:
                self.esp_package.close()
                self.esp_package = None
            self.image.set(str(Path(path).resolve()))
            self.image_name.set(Path(path).name)
            if not self.ble and Path(path).suffix.lower() == ".bin":
                self.advanced_open.set(True)
                self.toggle_advanced()
            self.status.set(description)
            self.refresh_queue()
            return True
        except Exception as error:
            messagebox.showerror("固件校验失败", str(error))
            return False

    def task(self, fn, write=False):
        app = self.app()
        if (
            app.running
            or app.ota_page.running
            or app.ota_page.scanning
            or getattr(app, "external_busy", False)
        ):
            messagebox.showinfo("任务进行中", "请等待当前任务结束")
            return
        self.lock_inputs()
        self.cancel_event.clear()
        if write and not self.ble and core.BACKENDS[self.backend.get()] == "esp":
            self.stop_button.grid()
        self.busy = True
        self.writing = write
        app.external_busy = True
        app.running = True
        self.activity.grid()
        self.activity.configure(mode="indeterminate", value=0)
        self.activity.start(14)
        self.start.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        self.probe_button.configure(state="disabled")
        self.status.set(
            "正在执行；请保持连接和供电。" if write else "正在读取设备信息…"
        )

        def work():
            try:
                with core.DEVICE_LOCK:
                    fn()
                self.events.put(
                    (
                        "done",
                        (
                            ("升级及版本核对完成" if self.ble else "烧录及校验完成")
                            if write
                            else "读取完成"
                        ),
                    )
                )
            except InterruptedError as error:
                self.events.put(("done", "已停止：" + str(error)))
            except Exception as error:
                self.events.put(("done", "失败：" + str(error)))

        threading.Thread(target=work, daemon=True).start()

    def scan(self):
        jlink = (
            self.executable.get()
            if core.BACKENDS[self.backend.get()] == "jlink"
            else ""
        )

        def work():
            if self.ble:
                from ble_ota import discover

                rows = asyncio.run(discover())
            else:
                rows = core.enumerate_devices(jlink)
            self.events.put(("devices", rows))

        self.task(work)

    def targets(self):
        def work():
            result = json.loads(
                core.run_cli(
                    core.internal_command("pyocd")
                    + ["json", "--targets", "--no-config"],
                    60,
                )
            )
            self.events.put(("targets", [t["name"] for t in result["targets"]]))

        self.task(work)

    def probe(self):
        connection = self.connection.get().strip()
        backend = core.BACKENDS[self.backend.get()]
        target = self.target.get()
        tool = self.executable.get()
        if not connection:
            messagebox.showinfo("选择设备", "请先选择连接目标")
            return
        if not self.ble:
            try:
                connection = core.connection_for_device(
                    self.devices, connection, backend
                )
            except ValueError as error:
                messagebox.showerror("设备尚不可用", str(error))
                return

        def work():
            if self.ble:
                from bleak import BleakClient
                from ble_ota import read_identity

                async def read():
                    async with BleakClient(
                        connection, timeout=15, winrt={"use_cached_services": False}
                    ) as client:
                        return await read_identity(client)

                actual = asyncio.run(read())
                self.events.put(
                    ("log", "设备信息：" + json.dumps(actual, ensure_ascii=False))
                )
                self.events.put(("ble_identity", (connection, actual)))
            else:
                output = core.run_cli(
                    core.probe_command(backend, target, connection, tool)
                )
                self.events.put(("log", output))
                identified = core.detected_target(backend, output)
                if identified:
                    self.events.put(("identified", identified))

        self.task(work)

    def flash(self):
        path = self.image.get()
        connection = self.connection.get().strip()
        target = self.target.get()
        base = self.base.get()
        tool = self.executable.get()
        backend = core.BACKENDS[self.backend.get()]
        headband = self.preset.get() == next(iter(core.PRESETS))
        version = self.version.get()
        initial = headband and self.initial_setup.get()
        boot = None
        airhand_single = False
        settings = {name: var.get() for name, var in self.esp_options.items()}
        settings["erase"] = self.developer_mode.get() and self.erase.get()
        selected = next(
            (
                row
                for row in self.devices
                if row.get("id") == connection
                and not self.ble
                and core.device_matches(row, backend)
            ),
            None,
        )
        try:
            if not connection:
                raise ValueError("请选择目标设备")
            if self.ble:
                if not version:
                    raise ValueError("请填写目标版本")
                from ble_ota import load_image

                ota_image = load_image(path)
                if ota_image.fingerprint != self.ble_digest:
                    raise ValueError("GBL 文件在导入后已变更，请重新选择固件")
                if ota_image.version and ota_image.version != version:
                    raise ValueError("目标版本与固件包不一致，请使用包内版本")
            else:
                connection = core.connection_for_device(
                    self.devices, connection, backend
                )
                if self.esp_package:
                    if backend != "esp":
                        raise ValueError(
                            "当前 ZIP 是 ESP 固件包，请选择 ESP / UART 接口"
                        )
                    image = self.esp_package.snapshot()
                else:
                    image = core.inspect_image(path, base)
                from airhand_serial import application_info

                airhand_single = (
                    backend == "esp"
                    and len(image.regions) == 1
                    and bool(application_info(image.regions[0][1]))
                )
                if airhand_single:
                    image = core.Image(
                        image.path, [(0x10000, image.regions[0][1])], "bin"
                    )
                    target = "esp32s3"
                core.validate_target(image, backend, target, headband)
                if initial:
                    if not self.bootloader.get():
                        raise ValueError("首次部署需选择匹配的 Bootloader；未写入设备")
                    boot = core.inspect_image(self.bootloader.get(), "0x0")
                    core.validate_bootloader(boot)
        except Exception as error:
            messagebox.showerror("不能烧录", str(error))
            return

        def work():
            with tempfile.TemporaryDirectory(prefix="ysflash-") as temp:
                timeout = 240
                if self.ble:
                    staged = Path(temp) / ("validated" + Path(path).suffix.lower())
                    staged.write_bytes(ota_image.content)
                    timeout = max(timeout, ota_image.size // 100 + 180)
                if airhand_single:
                    from airhand_serial import prepare_serial_update

                    commands = prepare_serial_update(
                        image,
                        connection,
                        settings,
                        temp,
                        run=core.run_cli,
                        selected=selected,
                        on_line=lambda line: self.events.put(("log", line)),
                        cancel_event=self.cancel_event,
                        on_address=lambda address: self.events.put(
                            ("airhand_address", (address, len(image.regions[0][1])))
                        ),
                    )
                else:
                    commands = self.flash_plan(
                        temp,
                        image if not self.ble else None,
                        target,
                        connection,
                        tool,
                        backend,
                        headband,
                        boot,
                        settings,
                        staged if self.ble else None,
                        version,
                    )
                if not self.ble and backend == "esp":
                    transfer_seconds = (
                        sum(len(data) for _, data in image.regions)
                        * 20
                        / int(settings["baud"])
                    )
                    timeout = max(timeout, int(transfer_seconds + 120))
                for command in commands:
                    core.check_serial_selection(selected)
                    if backend == "commander" and "--address" in command:
                        address = int(command[command.index("--address") + 1], 0)
                        key = "boot" if initial and address < 0x6000 else "app"
                        self.events.put(
                            (
                                "queue_stage",
                                (key, "校验中" if command[1] == "verify" else "烧录中"),
                            )
                        )
                    core.run_cli(
                        command,
                        timeout=timeout,
                        on_line=lambda line: self.events.put(("log", line)),
                        cancel_event=self.cancel_event if backend == "esp" else None,
                    )

        self.refresh_queue()
        self.active_queue_key = (
            "esp0" if self.esp_package else "boot" if initial else "app"
        )
        self.active_regions = [
            (f"esp{i}", entry.address, len(data))
            for i, entry in enumerate(
                self.esp_package.entries if self.esp_package else []
            )
            for address, data in image.regions
            if address == entry.address
        ]
        self.expected_regions = {
            "boot": len(boot.regions) if boot else 0,
            "app": len(image.regions) if not self.ble else 1,
        }
        self.verified_regions = {"boot": 0, "app": 0}
        self.queue_status(self.active_queue_key, "准备中")
        self.task(work, write=True)

    def flash_plan(
        self,
        temp,
        image,
        target,
        connection,
        tool,
        backend,
        headband,
        boot,
        settings,
        staged,
        version,
    ):
        if self.ble:
            from datetime import datetime
            from uuid import uuid4

            report = (
                Path.home()
                / "Documents"
                / "Ys元思烧录平台"
                / "ota-reports"
                / (
                    "ble-ota-"
                    + datetime.now().strftime("%Y%m%d-%H%M%S-")
                    + uuid4().hex[:6]
                    + ".json"
                )
            )
            identity = self.ble_identities.get(connection, {})
            return [
                core.internal_command("bleota")
                + [
                    str(staged),
                    "--address",
                    connection,
                    "--version",
                    version,
                    "--expected-system-id",
                    identity.get("systemId", ""),
                    "--report",
                    str(report),
                ]
            ]
        if headband:
            return core.build_headband_plan(
                image, target, connection, tool, temp, backend, boot
            )
        return core.build_plan(
            backend, image, target, connection, tool, temp, False, esp_settings=settings
        )

    def append_logs(self, lines):
        if not lines:
            return
        self.log.configure(state="normal")
        self.log.insert("end", "\n".join(lines) + "\n")
        line_count = int(self.log.index("end-1c").split(".")[0])
        if line_count > 4000:
            self.log.delete("1.0", f"{line_count-3000}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def update_program_stage(self, line):
        if not self.writing or self.ble:
            return
        import re

        match = re.search(r"(loadfile|verifybin).*? (0x[0-9a-fA-F]+)\s*$", line)
        if match:
            self.active_queue_key = (
                "boot"
                if int(match[2], 16) < 0x6000 and self.initial_setup.get()
                else "app"
            )
            self.queue_status(
                self.active_queue_key, "烧录中" if match[1] == "loadfile" else "校验中"
            )
        match = re.search(r"Writing at 0x([0-9a-fA-F]+)", line)
        if match:
            address = int(match[1], 16)
            for key, start, size in getattr(self, "active_regions", []):
                if start <= address < start + size:
                    self.active_queue_key = key
                    self.queue_status(key, "烧录中")
                    break
        if "Verify successful." in line or "Hash of data verified." in line:
            key = getattr(self, "active_queue_key", "app")
            counts = getattr(self, "verified_regions", {})
            counts[key] = counts.get(key, 0) + 1
            self.verified_regions = counts
            expected = getattr(self, "expected_regions", {}).get(key, 1)
            self.queue_status(
                key,
                (
                    "已完成"
                    if counts[key] >= expected
                    else f"已校验 {counts[key]}/{expected}"
                ),
            )

    def drain(self):
        self.drain_timer = None
        logs = []
        latest_log = ""
        finished = False
        try:
            # 每帧限制事件数量；SDK 高频输出时也让出 UI 线程处理拖动与滚轮。
            for _ in range(160):
                kind, data = self.events.get_nowait()
                if kind == "esp_import":
                    self.apply_esp_package(data)
                elif kind == "headband_import":
                    self.apply_headband_package(data)
                elif kind == "ble_import":
                    self.app().headband_page.apply_ble_image(data)
                    self.app().show_page(self.app().headband_page)
                elif kind in ("devices", "auto_devices"):
                    if kind == "devices" or not self.app().running:
                        previous = getattr(self, "last_discovery_warnings", None)
                        warnings = [d["name"] for d in data if not d.get("id")]
                        if warnings and warnings != previous:
                            logs.extend(warnings)
                        self.last_discovery_warnings = warnings
                        self.update_devices(data, automatic=kind == "auto_devices")
                elif kind == "discovery_error":
                    if not self.app().running:
                        self.device_info.configure(
                            text="枚举组件失败或超时；保留已有列表，请打开驱动与诊断。"
                        )
                        if data != getattr(self, "last_discovery_error", None):
                            logs.append(data)
                        self.last_discovery_error = data
                elif kind == "version":
                    self.device_info.configure(text="当前版本：" + data)
                elif kind == "ble_identity":
                    connection, identity = data
                    self.ble_identities[connection] = identity
                    self.device_info.configure(
                        text=identity["displayProfile"]
                        + " · 当前版本 "
                        + identity["version"]
                        + (
                            " · System ID " + identity["systemId"]
                            if identity.get("systemId")
                            else ""
                        )
                    )
                elif kind == "identified":
                    self.target.set(data)
                    self.device_info.configure(text="已识别芯片：" + data)
                elif kind == "targets":
                    self.target_box.configure(values=data)
                    self.status.set(f"载入 {len(data)} 种 pyOCD 型号。")
                elif kind == "queue_stage":
                    self.active_queue_key = data[0]
                    self.queue_status(*data)
                elif kind == "airhand_address":
                    address, size = data
                    key = "esp0" if self.esp_package else "app"
                    if self.queue_tree.exists(key):
                        self.queue_tree.set(key, "address", hex(address))
                    self.active_regions = [(key, address, size)]
                elif kind == "log":
                    self.update_program_stage(data)
                    if self.ble and self.writing:
                        import re

                        percent = re.search(r"^OTA (\d+)%", data)
                        if percent:
                            self.activity.stop()
                            self.activity.configure(
                                mode="determinate", maximum=100, value=int(percent[1])
                            )
                    logs.append(data)
                    if data.strip():
                        latest_log = data.strip().splitlines()[-1][-140:]
                elif kind == "done":
                    finished = True
                    if self.writing and not self.ble:
                        success = data == "烧录及校验完成"
                        if success:
                            for key, *_ in self.queue_rows:
                                if (
                                    key != "project"
                                    and self.queue_tree.set(key, "state") != "保留"
                                ):
                                    self.queue_status(key, "已完成")
                        else:
                            self.queue_status(
                                getattr(self, "active_queue_key", "app"),
                                "已停止" if data.startswith("已停止") else "失败",
                            )
                            for key, *_ in self.queue_rows:
                                if self.queue_tree.set(key, "state") in (
                                    "待烧录",
                                    "准备中",
                                ):
                                    self.queue_status(key, "未执行")
                    self.unlock_inputs()
                    self.busy = False
                    self.app().external_busy = False
                    self.app().running = False
                    self.status.set(
                        self.import_message
                        if getattr(self, "importing", False) and data == "读取完成"
                        else data.splitlines()[0][:160]
                    )
                    self.importing = False
                    if data.startswith(("失败", "已停止")):
                        logs.append(data)
                        self.log.grid()
                        self.log_button.configure(text="收起日志")
                    self.activity.stop()
                    self.activity.grid_remove()
                    self.stop_button.grid_remove()
                    self.start.configure(state="normal")
                    self.scan_button.configure(state="normal")
                    self.probe_button.configure(state="normal")
                    self.writing = False
        except queue.Empty:
            pass
        self.append_logs(logs)
        if latest_log and not finished:
            self.status.set(latest_log)
        self.drain_timer = self.after(
            50 if not self.events.empty() else 100, self.drain
        )
