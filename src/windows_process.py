"""用 Windows 作业对象管理烧录工具与它启动的子进程。"""

import ctypes as C
from ctypes import wintypes as W
import subprocess


class BasicLimits(C.Structure):
    _fields_ = [
        ("process_time", C.c_int64),
        ("job_time", C.c_int64),
        ("flags", W.DWORD),
        ("min_working_set", C.c_size_t),
        ("max_working_set", C.c_size_t),
        ("process_count", W.DWORD),
        ("affinity", C.c_size_t),
        ("priority_class", W.DWORD),
        ("scheduling_class", W.DWORD),
    ]


class ExtendedLimits(C.Structure):
    _fields_ = [
        ("basic", BasicLimits),
        ("io_counters", C.c_uint64 * 6),
        ("process_memory", C.c_size_t),
        ("job_memory", C.c_size_t),
        ("peak_process_memory", C.c_size_t),
        ("peak_job_memory", C.c_size_t),
    ]


def start_cli(command, **kwargs):
    import psutil  # pylink-square 已依赖；用于取得尚未运行的主线程 ID。

    kernel = C.WinDLL("kernel32", use_last_error=True)

    def bind(name, result, *arguments):
        api = getattr(kernel, name)
        api.restype, api.argtypes = result, arguments
        return api

    create = bind("CreateJobObjectW", W.HANDLE, C.c_void_p, W.LPCWSTR)
    assign = bind("AssignProcessToJobObject", W.BOOL, W.HANDLE, W.HANDLE)
    set_information = bind(
        "SetInformationJobObject", W.BOOL, W.HANDLE, C.c_int, C.c_void_p, W.DWORD
    )
    terminate = bind("TerminateJobObject", W.BOOL, W.HANDLE, W.UINT)
    close = bind("CloseHandle", W.BOOL, W.HANDLE)
    open_thread = bind("OpenThread", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
    resume = bind("ResumeThread", W.DWORD, W.HANDLE)
    job = create(None, None)
    if not job:
        raise C.WinError(C.get_last_error())

    def stop_job():
        try:
            terminate(job, 1)
        finally:
            close(job)

    process = None
    try:
        # 应用崩溃时系统会关闭作业句柄；即使未执行 finally 也应回收后台工具。
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not set_information(job, 9, C.byref(limits), C.sizeof(limits)):
            raise C.WinError(C.get_last_error())
        # 先挂起再加入作业，避免主进程先启动无法追踪的子进程。
        process = subprocess.Popen(
            command, creationflags=subprocess.CREATE_NO_WINDOW | 0x4, **kwargs
        )
        if not assign(job, int(process._handle)):
            raise C.WinError(C.get_last_error())
        threads = psutil.Process(process.pid).threads()
        if len(threads) != 1:
            raise RuntimeError("无法确定烧录组件的启动线程")
        thread = open_thread(0x0002, False, threads[0].id)  # THREAD_SUSPEND_RESUME
        if not thread:
            raise C.WinError(C.get_last_error())
        try:
            if resume(thread) == 0xFFFFFFFF:
                raise C.WinError(C.get_last_error())
        finally:
            close(thread)
        return process, stop_job
    except Exception:
        stop_job()
        if process is not None:
            try:
                if process.poll() is None:
                    process.kill()
                process.wait()
            finally:
                process.stdout.close()
        raise
