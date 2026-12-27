"""Windows 上没有的几样系统功能的替代。只在 Windows 上导入，Mac 不走这里。

- 文件锁：fcntl.flock → LockFileEx（锁在文件很靠后的位置，不影响别人读写内容）
- 收子进程：进程组和信号 → 作业对象（服务和它再起的全部进程都在同一个作业里）
- 替换正在被别人读的文件：Windows 会拒绝，稍等再试
"""
import ctypes
from ctypes import wintypes
import msvcrt
import os
import time

_k = ctypes.WinDLL("kernel32", use_last_error=True)
_HANDLE = wintypes.HANDLE
_k.CreateJobObjectW.restype = _HANDLE
_k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
_k.SetInformationJobObject.argtypes = [_HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_k.QueryInformationJobObject.argtypes = [_HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
_k.AssignProcessToJobObject.argtypes = [_HANDLE, _HANDLE]
_k.GetCurrentProcess.restype = _HANDLE
_k.OpenProcess.restype = _HANDLE
_k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k.IsProcessInJob.argtypes = [_HANDLE, _HANDLE, ctypes.POINTER(wintypes.BOOL)]
_k.TerminateProcess.argtypes = [_HANDLE, wintypes.UINT]
_k.CloseHandle.argtypes = [_HANDLE]


class _Overlapped(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD), ("hEvent", _HANDLE)]


_k.LockFileEx.argtypes = [_HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                          ctypes.POINTER(_Overlapped)]


def lock_or_fail(stream):
    """独占锁住这个文件，已被别的进程占用就报错。进程结束时系统自动放开。"""
    where = _Overlapped(OffsetHigh=0x7FFFFFFF)
    if not _k.LockFileEx(msvcrt.get_osfhandle(stream.fileno()), 0x2 | 0x1, 0, 1, 0, ctypes.byref(where)):
        raise BlockingIOError(ctypes.get_last_error(), "already locked")


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _PidList(ctypes.Structure):
    _fields_ = [("Assigned", wintypes.DWORD), ("Listed", wintypes.DWORD), ("Pids", ctypes.c_size_t * 1024)]


_job = None


def own_job():
    """把当前进程放进自己的作业；此后起的子孙进程自动在里面，本进程一没（哪怕被强杀）系统就全部收掉。"""
    global _job
    job = _k.CreateJobObjectW(None, None)
    limit = _Extended()
    limit.Basic.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
    if not (job and _k.SetInformationJobObject(job, 9, ctypes.byref(limit), ctypes.sizeof(limit))
            and _k.AssignProcessToJobObject(job, _k.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())
    _job = job


def _others():
    got = _PidList()
    if not _k.QueryInformationJobObject(_job, 3, ctypes.byref(got), ctypes.sizeof(got), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return [p for p in got.Pids[:got.Listed] if p != os.getpid()]


def kill_children(wait=0.5):
    """结束作业里除自己以外的全部进程，直到一个不剩（中途新起的也算）。"""
    until = time.monotonic() + wait
    while _job and (pids := _others()) and time.monotonic() < until:
        for pid in pids:
            h = _k.OpenProcess(0x1 | 0x1000, False, pid)  # TERMINATE | QUERY_LIMITED_INFORMATION
            if h:
                inside = wintypes.BOOL()  # 编号可能已被系统转给别人，结束前再确认一次
                if _k.IsProcessInJob(h, _job, ctypes.byref(inside)) and inside:
                    _k.TerminateProcess(h, 1)
                _k.CloseHandle(h)
        time.sleep(0.01)


_replace = os.replace


def patient_replace(src, dst, **kw):
    """目标正被播放器、杀毒软件或资源管理器读着时，最多等 3 秒。"""
    until = time.monotonic() + 3
    while True:
        try:
            return _replace(src, dst, **kw)
        except PermissionError:
            if time.monotonic() > until or os.path.isdir(dst):
                raise
            time.sleep(0.05)


def install():
    """每个 Python 进程启动时由安装包里的 sitecustomize 调用，流水线各步都能用上。"""
    os.replace = patient_replace


def simplified(text):
    if not text:
        return text
    convert = _k.LCMapStringEx
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, ctypes.c_int,
                        wintypes.LPWSTR, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ssize_t]
    args = ("zh-CN", 0x02000000, text, -1)
    length = convert(*args, None, 0, None, None, 0)
    if not length:
        raise ctypes.WinError(ctypes.get_last_error())
    dest = ctypes.create_unicode_buffer(length)
    if not convert(*args, dest, length, None, None, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return dest.value


def deepseek_key():
    """仅取当前 Windows 用户在凭据管理器中添加的普通凭据。"""
    class Credential(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                    ("Target", ctypes.c_void_p), ("Comment", ctypes.c_void_p),
                    ("Written", wintypes.FILETIME), ("Size", wintypes.DWORD),
                    ("Blob", ctypes.c_void_p)]
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    ref = ctypes.POINTER(Credential)()
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(type(ref))]
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    if not api.CredReadW("Lemon.DeepSeek", 1, 0, ctypes.byref(ref)):
        return ""
    try:
        c = ref.contents
        return ctypes.string_at(c.Blob, c.Size).decode("utf-16-le").rstrip("\0").strip() if c.Blob else ""
    finally:
        api.CredFree(ref)
