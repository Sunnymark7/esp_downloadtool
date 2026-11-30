"""Windows 原生文件拖放；不依赖额外 Tcl 插件，打包后仍是单个 exe。"""

import ctypes
from ctypes import wintypes
from pathlib import Path
import queue


def firmware_drop_target(paths):
    """只识别文件类型，实际内容与芯片兼容性在统一导入入口校验。"""
    if len(paths) != 1:
        if 1 < len(paths) <= 8 and all(
            Path(p).is_file()
            and Path(p).suffix.lower() in (".hex", ".bin", ".elf", ".axf", ".jflash")
            for p in paths
        ):
            return "headband_bundle", [str(Path(p).resolve()) for p in paths]
        raise ValueError(
            "请选择一个固件 ZIP，或一组头环 HEX / BIN / ELF / JFlash 文件。"
        )
    path = Path(paths[0])
    if not path.is_file():
        raise ValueError("拖入的内容不是可读取的文件。")
    suffix = path.suffix.lower()
    if suffix not in (
        ".zip",
        ".smpkg",
        ".bin",
        ".hex",
        ".elf",
        ".axf",
        ".gbl",
        ".jflash",
    ):
        raise ValueError(
            "支持 ZIP / SMPKG / HEX / BIN / ELF / AXF / GBL / JFlash 文件。"
        )
    if suffix == ".jflash":
        return "headband_bundle", [str(path.resolve())]
    target = (
        "serial"
        if suffix == ".zip"
        else (
            "headband"
            if suffix in (".gbl", ".smpkg")
            else "ota" if suffix == ".bin" else "universal"
        )
    )
    return target, str(path.resolve())


class WindowsFileDrop:
    """只接受文件路径；真正的校验/页面切换在 Tk 主循环处理。"""

    def __init__(self, root, on_drop):
        self.root = root
        self.on_drop = on_drop
        self.pending = queue.SimpleQueue()
        self.closed = False
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.comctl32 = ctypes.WinDLL("comctl32", use_last_error=True)
        self.user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user32.GetAncestor.restype = wintypes.HWND
        self.shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        self.shell32.DragQueryFileW.argtypes = [
            wintypes.HANDLE,
            wintypes.UINT,
            wintypes.LPWSTR,
            wintypes.UINT,
        ]
        self.shell32.DragQueryFileW.restype = wintypes.UINT
        self.shell32.DragFinish.argtypes = [wintypes.HANDLE]
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
        )
        self.callback = callback_type(self._message)
        self.comctl32.SetWindowSubclass.argtypes = [
            wintypes.HWND,
            callback_type,
            ctypes.c_size_t,
            ctypes.c_size_t,
        ]
        self.comctl32.SetWindowSubclass.restype = wintypes.BOOL
        self.comctl32.RemoveWindowSubclass.argtypes = [
            wintypes.HWND,
            callback_type,
            ctypes.c_size_t,
        ]
        self.comctl32.DefSubclassProc.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        self.comctl32.DefSubclassProc.restype = ctypes.c_ssize_t
        root.update_idletasks()
        self.hwnd = self.user32.GetAncestor(root.winfo_id(), 2)
        if not self.comctl32.SetWindowSubclass(self.hwnd, self.callback, 1, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        self.shell32.DragAcceptFiles(self.hwnd, True)
        # 仅从正常的 Tk 事件进入 Tk API；原生 WndProc 中禁止调用 after/after_idle。
        self.poll_id = root.after(50, self._drain)
        root.bind("<Destroy>", self._destroy, add="+")

    def _destroy(self, event):
        if event.widget is self.root:
            self.closed = True
            if self.poll_id is not None:
                self.root.after_cancel(self.poll_id)
                self.poll_id = None

    def _drain(self):
        self.poll_id = None
        if self.closed:
            return
        try:
            # 每轮最多处理一个导入，避免短时间连续拖入长期占用事件循环。
            paths = self.pending.get_nowait()
        except queue.Empty:
            pass
        else:
            try:
                self.on_drop(paths)
            except Exception as error:
                self.root.report_callback_exception(
                    type(error), error, error.__traceback__
                )
        if not self.closed:
            self.poll_id = self.root.after(50, self._drain)

    def _message(self, hwnd, message, wparam, lparam, subclass_id, reference):
        if message == 0x0233:  # WM_DROPFILES
            try:
                paths = []
                count = self.shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                for index in range(count):
                    length = self.shell32.DragQueryFileW(wparam, index, None, 0)
                    path = ctypes.create_unicode_buffer(length + 1)
                    self.shell32.DragQueryFileW(wparam, index, path, length + 1)
                    paths.append(path.value)
                # ctypes 回调虽在 UI 线程执行，也不能重入 Tcl/Tk：
                # after_idle 会破坏外层 Tk mainloop 的 tcl_tstate，导致进程 abort。
                self.pending.put(paths)
            finally:
                self.shell32.DragFinish(wparam)
            return 0
        if message == 0x0082:  # WM_NCDESTROY，原生窗口销毁前卸载回调。
            self.closed = True
            self.comctl32.RemoveWindowSubclass(hwnd, self.callback, subclass_id)
        return self.comctl32.DefSubclassProc(hwnd, message, wparam, lparam)
