"""通过 Windows SetupAPI 枚举当前实际在场的设备，驱动缺失时仍可识别 USB 身份。"""

import ctypes
from ctypes import wintypes as W
import os


def present_usb_devices():
    if os.name != "nt":
        return []

    class GUID(ctypes.Structure):
        _fields_ = [
            ("data1", W.DWORD),
            ("data2", W.WORD),
            ("data3", W.WORD),
            ("data4", ctypes.c_ubyte * 8),
        ]

    class DeviceInfo(ctypes.Structure):
        _fields_ = [
            ("size", W.DWORD),
            ("guid", GUID),
            ("instance", W.DWORD),
            ("reserved", ctypes.c_size_t),
        ]

    setup = ctypes.WinDLL("setupapi", use_last_error=True)
    cfg = ctypes.WinDLL("cfgmgr32", use_last_error=True)
    setup.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, W.LPCWSTR, W.HWND, W.DWORD]
    setup.SetupDiGetClassDevsW.restype = W.HANDLE
    setup.SetupDiEnumDeviceInfo.argtypes = [
        W.HANDLE,
        W.DWORD,
        ctypes.POINTER(DeviceInfo),
    ]
    setup.SetupDiEnumDeviceInfo.restype = W.BOOL
    setup.SetupDiGetDeviceInstanceIdW.argtypes = [
        W.HANDLE,
        ctypes.POINTER(DeviceInfo),
        W.LPWSTR,
        W.DWORD,
        ctypes.POINTER(W.DWORD),
    ]
    setup.SetupDiGetDeviceInstanceIdW.restype = W.BOOL
    setup.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        W.HANDLE,
        ctypes.POINTER(DeviceInfo),
        W.DWORD,
        ctypes.POINTER(W.DWORD),
        ctypes.c_void_p,
        W.DWORD,
        ctypes.POINTER(W.DWORD),
    ]
    setup.SetupDiGetDeviceRegistryPropertyW.restype = W.BOOL
    setup.SetupDiDestroyDeviceInfoList.argtypes = [W.HANDLE]
    setup.SetupDiDestroyDeviceInfoList.restype = W.BOOL
    cfg.CM_Get_DevNode_Status.argtypes = [
        ctypes.POINTER(W.ULONG),
        ctypes.POINTER(W.ULONG),
        W.DWORD,
        W.ULONG,
    ]
    cfg.CM_Get_DevNode_Status.restype = W.ULONG
    cfg.CM_Get_Parent.argtypes = [ctypes.POINTER(W.DWORD), W.DWORD, W.ULONG]
    cfg.CM_Get_Parent.restype = W.ULONG
    cfg.CM_Get_Device_IDW.argtypes = [W.DWORD, W.LPWSTR, W.ULONG, W.ULONG]
    cfg.CM_Get_Device_IDW.restype = W.ULONG
    handle = setup.SetupDiGetClassDevsW(
        None, None, None, 0x2 | 0x4
    )  # DIGCF_PRESENT | ALLCLASSES
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    result = []
    try:
        index = 0
        while True:
            info = DeviceInfo()
            info.size = ctypes.sizeof(info)
            if not setup.SetupDiEnumDeviceInfo(handle, index, ctypes.byref(info)):
                code = ctypes.get_last_error()
                if code == 259:
                    break
                raise ctypes.WinError(code)
            index += 1
            buffer = ctypes.create_unicode_buffer(4096)
            if not setup.SetupDiGetDeviceInstanceIdW(
                handle, ctypes.byref(info), buffer, len(buffer), None
            ):
                continue
            instance_id = buffer.value
            if not instance_id.upper().startswith(("USB\\", "HID\\")):
                continue

            def prop(number):
                value = ctypes.create_unicode_buffer(8192)
                if setup.SetupDiGetDeviceRegistryPropertyW(
                    handle,
                    ctypes.byref(info),
                    number,
                    None,
                    value,
                    ctypes.sizeof(value),
                    None,
                ):
                    return value.value
                return ""

            # 复合 USB 的接口实例通常不含出厂序列号，需通过真实 PnP 父节点关联。
            parent, parent_id = W.DWORD(), ctypes.create_unicode_buffer(4096)
            if cfg.CM_Get_Parent(ctypes.byref(parent), info.instance, 0) == 0:
                cfg.CM_Get_Device_IDW(parent, parent_id, len(parent_id), 0)

            status, problem = W.ULONG(), W.ULONG()
            rc = cfg.CM_Get_DevNode_Status(
                ctypes.byref(status), ctypes.byref(problem), info.instance, 0
            )
            result.append(
                {
                    "instance": instance_id,
                    "parent": parent_id.value,
                    "name": prop(12) or prop(0),
                    "hardwareId": prop(1),
                    "service": prop(4),
                    "class": prop(7),
                    "problem": problem.value if rc == 0 else None,
                    "driverKey": prop(9),
                }
            )
    finally:
        setup.SetupDiDestroyDeviceInfoList(handle)
    return result
