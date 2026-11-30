"""统一的细线功能图标，按实际 DPI 绘制，保留按钮文字与键盘操作。"""

from PIL import Image, ImageDraw, ImageTk
from tkinter import ttk


def icon(master, name, color="#31504c"):
    root = master.winfo_toplevel()
    size = round(18 * root.ui_scale)
    cache = getattr(root, "icon_cache", None)
    if cache is None:
        root.icon_cache = cache = {}
    key = (name, color, size)
    if key in cache:
        return cache[key]
    # 图形保留归一化线段，超采样后缩小，避免字体图标缺字与低 DPI 锯齿。
    factor = size * 4 / 24
    bitmap = Image.new("RGBA", (size * 4, size * 4))
    draw = ImageDraw.Draw(bitmap)
    width = max(1, round(1.8 * factor))

    def line(points):
        draw.line(
            [(round(x * factor), round(y * factor)) for x, y in points],
            fill=color,
            width=width,
            joint="curve",
        )
        # 圆端点与圆连接统一为同一套轮廓语言。
        radius = width / 2
        for x, y in points:
            cx, cy = x * factor, y * factor
            draw.ellipse(
                (cx - radius, cy - radius, cx + radius, cy + radius), fill=color
            )

    def box(bounds, radius=2):
        draw.rounded_rectangle(
            tuple(round(v * factor) for v in bounds),
            radius=round(radius * factor),
            outline=color,
            width=width,
        )

    if name == "file":
        line([(14, 3), (5, 3), (5, 21), (19, 21), (19, 8), (14, 3), (14, 8), (19, 8)])
        line([(8, 12), (16, 12)])
        line([(8, 16), (14, 16)])
    elif name == "folder":
        line(
            [
                (3, 8),
                (3, 5),
                (10, 5),
                (12, 8),
                (21, 8),
                (19, 20),
                (3, 20),
                (5, 10),
                (21, 10),
            ]
        )
    elif name == "flash":
        line([(13, 2), (5, 13), (11, 13), (10, 22), (20, 10), (14, 10), (13, 2)])
    elif name == "usb":
        line([(12, 21), (12, 3), (9, 6)])
        line([(12, 3), (15, 6)])
        line([(12, 15), (6, 12), (6, 8)])
        line([(12, 12), (18, 9), (18, 6)])
        box((16.5, 3, 19.5, 6), 0.6)
        draw.ellipse(
            tuple(round(v * factor) for v in (4.5, 5, 7.5, 8)),
            outline=color,
            width=width,
        )
    elif name == "sliders":
        line([(3, 6), (7, 6)])
        line([(11, 6), (21, 6)])
        box((7, 3, 11, 9), 1)
        line([(3, 17), (14, 17)])
        line([(18, 17), (21, 17)])
        box((14, 14, 18, 20), 1)
    elif name == "refresh":
        draw.arc(
            tuple(round(v * factor) for v in (4, 4, 20, 20)),
            30,
            320,
            fill=color,
            width=width,
        )
        line([(20, 3), (20, 8), (15, 8)])
    elif name == "chip":
        box((6, 6, 18, 18))
        box((9, 9, 15, 15), 1)
        for v in (9, 15):
            for points in [
                [(v, 2), (v, 6)],
                [(v, 18), (v, 22)],
                [(2, v), (6, v)],
                [(18, v), (22, v)],
            ]:
                line(points)
    elif name == "download":
        line([(12, 3), (12, 15)])
        line([(7, 10), (12, 15), (17, 10)])
        line([(4, 15), (4, 21), (20, 21), (20, 15)])
    elif name == "wifi":
        for r in (5, 9, 13):
            draw.arc(
                tuple(round(v * factor) for v in (12 - r, 20 - r, 12 + r, 20 + r)),
                225,
                315,
                fill=color,
                width=width,
            )
        box((11, 18, 13, 20), 1)
    elif name == "help":
        draw.ellipse(
            tuple(round(v * factor) for v in (3, 3, 21, 21)), outline=color, width=width
        )
        line([(9, 9), (10, 7), (14, 7), (15, 9), (12, 12), (12, 14)])
        line([(12, 17), (12, 18)])
    elif name == "stop":
        box((5, 5, 19, 19), 2)
    elif name == "clear":
        line([(4, 6), (20, 6)])
        line([(9, 6), (9, 3), (15, 3), (15, 6)])
        line([(6, 6), (7, 21), (17, 21), (18, 6)])
        line([(10, 10), (10, 17)])
        line([(14, 10), (14, 17)])
    elif name == "log":
        box((4, 3, 20, 21))
        for y in (8, 12, 16):
            line([(8, y), (16, y)])
    elif name == "check":
        line([(4, 12), (9, 17), (20, 6)])
    else:
        raise ValueError("未知图标：" + name)
    rendered = Image.new("RGBA", (size + round(6 * root.ui_scale), size))
    rendered.paste(bitmap.resize((size, size), Image.Resampling.LANCZOS), (0, 0))
    cache[key] = ImageTk.PhotoImage(rendered, master=root)
    return cache[key]


def decorate(root):
    """只增强常用操作的识别，不让图标替代操作名称。"""
    mappings = {
        "高级设置": "sliders",
        "地址设置": "sliders",
        "添加": "file",
        "编辑": "sliders",
        "移除": "clear",
        "整片擦除": "clear",
        "选择": "folder",
        "开始烧录": "flash",
        "开始": "download",
        "扫描": "refresh",
        "刷新": "refresh",
        "识别": "chip",
        "读取": "chip",
        "读版本": "chip",
        "驱动": "usb",
        "停止": "stop",
        "清空": "clear",
        "查看日志": "log",
        "收起日志": "log",
    }

    def visit(widget):
        for child in widget.winfo_children():
            if isinstance(child, (ttk.Button, ttk.Checkbutton)):
                text = str(child.cget("text"))
                name = next(
                    (
                        value
                        for prefix, value in mappings.items()
                        if text.startswith(prefix)
                    ),
                    None,
                )
                if name:
                    primary = str(child.cget("style")) == "Primary.TButton"
                    child.configure(
                        image=(
                            icon(root, name, "#ffffff" if primary else "#31504c"),
                            "disabled",
                            icon(root, name, "#829793"),
                            "selected",
                            icon(root, name, "#ffffff"),
                        ),
                        compound="left",
                    )
            elif isinstance(child, ttk.Label) and str(child.cget("text")) in (
                "连接设备",
                "烧录固件",
                "升级固件",
            ):
                child.configure(
                    image=icon(
                        root,
                        "usb" if str(child.cget("text")) == "连接设备" else "file",
                        "#007e78",
                    ),
                    compound="left",
                )
            visit(child)

    visit(root)
    for page, name in ((root.wired, "chip"), (root.wireless, "wifi")):
        root.notebook.tab(page, image=icon(root, name), compound="left")
