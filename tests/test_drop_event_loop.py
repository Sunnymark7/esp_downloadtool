"""异步 Win32 消息进入真实 mainloop，覆盖 SendMessage 模拟无法触发的回调重入。"""

import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

from intelhex import IntelHex


@unittest.skipUnless(os.name == "nt", "Windows 原生文件拖放")
class DropEventLoopTests(unittest.TestCase):
    def test_async_zip_drop_survives_repeated_mainloop_delivery(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            files = []
            for name, address in (("bootloader.hex", 0), ("application.hex", 0x6000)):
                data = bytearray(64)
                struct.pack_into("<II", data, 0, 0x20008000, address + 0x21)
                image = IntelHex()
                image.puts(address, bytes(data))
                path = folder / name
                image.write_hex_file(str(path))
                files.append(path)
            project = folder / "firmware.jflash"
            project.write_text(
                'ChipName = "Silicon Labs EFR32BG22CxxxF512"\nTargetIF = 1'
            )
            files.append(project)
            archive = folder / "头环 固件包.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
                for path in files:
                    package.write(path, path.name)
            script = r"""
import ctypes, sys
from ctypes import wintypes
sys.path.insert(0, 'src')
from esp32_flasher_gui import Esp32FlasherApp
app=Esp32FlasherApp(auto_discovery=False)
app.title('ZIP native mainloop regression')
class Header(ctypes.Structure):
    _fields_=[('offset',wintypes.DWORD),('point',wintypes.POINT),('nonclient',wintypes.BOOL),('wide',wintypes.BOOL)]
header=Header(ctypes.sizeof(Header),wintypes.POINT(),False,True)
raw=bytes(header)+(sys.argv[1]+'\0\0').encode('utf-16-le')
k=ctypes.WinDLL('kernel32')
k.GlobalAlloc.argtypes=[wintypes.UINT,ctypes.c_size_t]; k.GlobalAlloc.restype=wintypes.HGLOBAL
k.GlobalLock.argtypes=[wintypes.HGLOBAL]; k.GlobalLock.restype=ctypes.c_void_p
k.GlobalUnlock.argtypes=[wintypes.HGLOBAL]
u=ctypes.WinDLL('user32')
u.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,ctypes.c_size_t,ctypes.c_ssize_t]
delivered=[]
original=app.file_drop.on_drop
def receive(paths):
    original(paths);delivered.append(paths)
app.file_drop.on_drop=receive
def post():
    handle=k.GlobalAlloc(0x42,len(raw));pointer=k.GlobalLock(handle)
    ctypes.memmove(pointer,raw,len(raw));k.GlobalUnlock(handle)
    assert u.PostMessageW(app.file_drop.hwnd,0x233,handle,0)
def done():
    try:
        assert len(delivered)==3,len(delivered)
        assert app.universal_page.queue_tree.get_children()==('boot','app','project')
        assert app.universal_page.initial_setup.get()
        print('DROP_MAINLOOP_OK',flush=True)
    finally:app.on_close()
for delay in (100,400,700):app.after(delay,post)
app.after(1800,done)
app.mainloop()
"""
            result = subprocess.run(
                [sys.executable, "-X", "faulthandler", "-c", script, str(archive)],
                cwd=root,
                capture_output=True,
                timeout=20,
            )
            output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("DROP_MAINLOOP_OK", output)


if __name__ == "__main__":
    unittest.main()
