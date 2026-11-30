"""可缩放的内容区：窗口变小时滚动内容，底部操作始终可见。"""

import tkinter as tk
from tkinter import ttk


def wrapping_label(parent, **kwargs):
    """长路径/状态跟随实际宽度换行，不用文本长度撑大窗口。"""
    label = ttk.Label(parent, width=1, **kwargs)
    label.bind(
        "<Configure>", lambda event: label.configure(wraplength=max(40, event.width))
    )
    return label


class ScrollableContent(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, style="App.TFrame")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(
            self,
            highlightthickness=0,
            borderwidth=0,
            background="#f4f8f7",
            width=1,
            height=1,
        )
        self.scrollbar = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self.canvas.yview,
            style="App.Vertical.TScrollbar",
        )
        self.canvas.configure(
            yscrollcommand=self.scrollbar.set,
            yscrollincrement=max(1, round(12 * parent.winfo_toplevel().ui_scale)),
        )
        self.last_width = None
        self.last_region = None
        self.wheel_remainder = 0.0
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.content = ttk.Frame(self.canvas, style="App.TFrame")
        self.window = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.canvas.bind("<Configure>", self._resize)
        self.content.bind("<Configure>", self._content_changed)
        # 单个根窗口绑定即可覆盖内容内的 Label/Entry 等所有控件。
        parent.winfo_toplevel().bind("<MouseWheel>", self._wheel, add="+")

    def _resize(self, event):
        if event.width != self.last_width:
            self.last_width = event.width
            self.canvas.itemconfigure(self.window, width=event.width)

    def _content_changed(self, _event=None):
        region = self.canvas.bbox("all")
        if region != self.last_region:
            self.last_region = region
            self.canvas.configure(scrollregion=region)

    def _wheel(self, event):
        # 原生列表/文本框保留自己的滚动行为，避免同时滚动两层。
        if isinstance(event.widget, (tk.Text, ttk.Treeview, ttk.Combobox)):
            return
        widget = event.widget
        while widget is not None:
            if widget is self:
                if self.content.winfo_height() > self.canvas.winfo_height():
                    self.wheel_remainder += event.delta * 3 / 120
                    units = int(self.wheel_remainder)
                    if units:
                        self.wheel_remainder -= units
                        self.canvas.yview_scroll(-units, "units")
                return
            widget = getattr(widget, "master", None)

    def top(self):
        self.canvas.yview_moveto(0)

    def ensure_visible(self, widget):
        """导入后将组件列表带入视口；只滚动必要距离，不改变窗口大小。"""
        if not widget.winfo_ismapped():
            return
        bottom = widget.winfo_rooty() + widget.winfo_height()
        viewport_bottom = self.canvas.winfo_rooty() + self.canvas.winfo_height()
        if bottom > viewport_bottom:
            first, _ = self.canvas.yview()
            self.canvas.yview_moveto(
                first
                + (bottom - viewport_bottom + 8) / max(1, self.content.winfo_height())
            )


class PageSelector(ttk.Frame):
    """二级工作方式选择，避免把每种协议都堆成顶级栏目。"""

    def __init__(self, parent, label):
        super().__init__(parent, style="App.TFrame")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self, style="App.TFrame", padding=(12, 8))
        bar.grid(row=0, column=0, sticky="ew")
        ttk.Label(bar, text=label, style="Status.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 12)
        )
        bar.columnconfigure(1, weight=1)
        self.choices = ttk.Frame(bar, style="App.TFrame")
        self.choices.grid(row=0, column=1, sticky="ew")
        self.choice = tk.StringVar()
        self.host = ttk.Frame(self, style="App.TFrame")
        self.host.grid(row=1, column=0, sticky="nsew")
        self.host.columnconfigure(0, weight=1)
        self.host.rowconfigure(0, weight=1)
        self.pages = {}

    def add(self, label, page):
        self.pages[label] = page
        page.grid(row=0, column=0, sticky="nsew")
        index = len(self.pages) - 1
        self.choices.columnconfigure(index, weight=1, uniform="choice")
        ttk.Radiobutton(
            self.choices,
            text=label,
            variable=self.choice,
            value=label,
            style="Choice.TRadiobutton",
            command=lambda: self.select(label),
        ).grid(row=0, column=index, sticky="ew", padx=(0 if not index else 4, 0))
        # 新加入的页面会位于堆叠顶层；重新抬起当前选项，保持标题与内容一致。
        self.select(self.choice.get() or label)

    def select(self, page):
        if isinstance(page, str) and page in self.pages:
            label = page
        else:
            label = next(label for label, value in self.pages.items() if value is page)
        self.choice.set(label)
        self.pages[label].tkraise()
