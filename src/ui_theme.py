"""共享状态按钮与滚动条样式；保留 ttk 的键盘、拖动和焦点行为。"""

from PIL import Image, ImageDraw, ImageTk


def configure_controls(root, style):
    scale = root.ui_scale
    px = lambda value: max(1, round(value * scale))
    font_size = getattr(root, "font_size", 11)
    for name in (
        "Choice.TRadiobutton",
        "Mode.TRadiobutton",
        "Toggle.TCheckbutton",
        "Danger.Toggle.TCheckbutton",
    ):
        # 使用原生按钮布局，移除复选框/单选圆点，选中态用整块颜色表达。
        style.layout(name, style.layout("Toolbutton"))
        style.configure(
            name,
            background="#e7efed",
            foreground="#31504c",
            borderwidth=0,
            padding=(px(12), px(9)),
            anchor="center",
            width=0,
            font=("Microsoft YaHei UI", font_size),
        )
        danger = name.startswith("Danger")
        selected = "#b42318" if danger else "#007e78"
        pressed = "#982218" if danger else "#00665f"
        style.map(
            name,
            background=[
                ("disabled", "#e7eeeb"),
                ("selected", "pressed", pressed),
                ("selected", selected),
                ("active", "#d6e8e2"),
            ],
            foreground=[("disabled", "#7b8d87"), ("selected", "#ffffff")],
        )

    # Tcl 图像元素由根窗口持有，避免垃圾回收后滚动条变空白。
    if not hasattr(root, "scroll_images"):
        root.scroll_images = []
        for orientation in ("Vertical", "Horizontal"):
            pictures = []
            for color in ("#9cbdb4", "#5d9b8b", "#007e78"):
                vertical = orientation == "Vertical"
                width, height = (14, 26) if vertical else (26, 14)
                canvas = Image.new("RGBA", (px(width) * 4, px(height) * 4))
                draw = ImageDraw.Draw(canvas)
                draw.rounded_rectangle(
                    (px(3) * 4, px(3) * 4, px(width - 3) * 4, px(height - 3) * 4),
                    radius=px(4) * 4,
                    fill=color,
                )
                picture = ImageTk.PhotoImage(
                    canvas.resize((px(width), px(height)), Image.Resampling.LANCZOS),
                    master=root,
                )
                pictures.append(picture)
            root.scroll_images.extend(pictures)
            inactive = ImageTk.PhotoImage(
                Image.new("RGBA", (px(width), px(height))), master=root
            )
            root.scroll_images.append(inactive)
            border = (0, px(8), 0, px(8)) if vertical else (px(8), 0, px(8), 0)
            style.element_create(
                f"Ys.{orientation}.Scrollbar.thumb",
                "image",
                pictures[0],
                ("disabled", inactive),
                ("pressed", pictures[2]),
                ("active", pictures[1]),
                border=border,
                sticky="nsew",
            )
    for orientation in ("Vertical", "Horizontal"):
        name = f"App.{orientation}.TScrollbar"
        style.layout(
            name,
            [
                (
                    f"{orientation}.Scrollbar.trough",
                    {
                        "sticky": "ns" if orientation == "Vertical" else "ew",
                        "children": [
                            (
                                f"Ys.{orientation}.Scrollbar.thumb",
                                {"unit": 1, "sticky": "nswe"},
                            )
                        ],
                    },
                )
            ],
        )
        style.configure(
            name,
            troughcolor="#edf3f0",
            bordercolor="#edf3f0",
            borderwidth=0,
            troughborderwidth=0,
            relief="flat",
            width=px(14),
            arrowsize=0,
        )
