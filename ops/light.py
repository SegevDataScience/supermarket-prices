"""Keep the PC relay light on an 8 GB laptop (Windows; a no-op elsewhere).

    limit()            put this process (and every child it starts) in a Windows job object:
                         - total committed memory of the whole job capped at JOB_MB (an allocation beyond it fails
                           inside the relay, which reports it - the PC never has to page)
                         - every process in the job runs BELOW_NORMAL; the relay itself in background mode (low CPU,
                           disk and memory priority)
                         - KILL_ON_JOB_CLOSE: when the relay exits, any leftover child process is killed with it
    peak_mb()          the job's peak committed memory so far (for the heartbeat)
    on_low_battery()   True when on battery below MIN_BATTERY % (the run is skipped; the next logon catches up)
    idle_seconds()     seconds since the last keyboard/mouse input
    is_catch_up(now)   a start outside the 06:30 window = a catch-up run (logon), which waits for the PC to be idle
"""
import ctypes
import os
import time
from datetime import datetime, time as dtime

JOB_MB = 500
MIN_BATTERY = 30
WINDOW = ((6, 25), (7, 15))  # the daily 06:30 start (Task Scheduler may start it a few minutes late)
_JOB = None                  # the job handle; kept open for the life of the process (closing it kills the children)

if os.name == "nt":
    from ctypes import wintypes as W

    class _Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", W.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", W.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", W.DWORD), ("SchedulingClass", W.DWORD)]

    class _Ext(ctypes.Structure):
        _fields_ = [("Basic", _Basic), ("Io", ctypes.c_ulonglong * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class _Power(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", W.DWORD), ("BatteryFullLifeTime", W.DWORD)]

    class _LastInput(ctypes.Structure):
        _fields_ = [("cbSize", W.UINT), ("dwTime", W.DWORD)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = W.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, W.LPCWSTR]
    _k32.SetInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
    _k32.QueryInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.c_void_p]
    _k32.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
    _k32.GetCurrentProcess.restype = W.HANDLE
    _k32.SetPriorityClass.argtypes = [W.HANDLE, W.DWORD]

_EXT_INFO = 9                   # JobObjectExtendedLimitInformation
_LIMIT_PRIORITY = 0x20          # JOB_OBJECT_LIMIT_PRIORITY_CLASS
_LIMIT_JOB_MEMORY = 0x200       # JOB_OBJECT_LIMIT_JOB_MEMORY
_LIMIT_DIE_ON_EXCEPTION = 0x400  # no crash dialogs from a child
_LIMIT_KILL_ON_CLOSE = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
_BELOW_NORMAL = 0x4000
_BACKGROUND_BEGIN = 0x00100000  # PROCESS_MODE_BACKGROUND_BEGIN


def limit(job_mb=JOB_MB):
    """Returns a short description of what was applied (for the heartbeat); never raises."""
    global _JOB
    if os.name != "nt":
        return "not windows"
    try:
        job = _k32.CreateJobObjectW(None, None)
        info = _Ext()
        info.Basic.LimitFlags = _LIMIT_PRIORITY | _LIMIT_JOB_MEMORY | _LIMIT_DIE_ON_EXCEPTION | _LIMIT_KILL_ON_CLOSE
        info.Basic.PriorityClass = _BELOW_NORMAL
        info.JobMemoryLimit = job_mb * 1024 * 1024
        if not job or not _k32.SetInformationJobObject(job, _EXT_INFO, ctypes.byref(info), ctypes.sizeof(info)):
            return f"job object failed ({ctypes.get_last_error()})"
        if not _k32.AssignProcessToJobObject(job, _k32.GetCurrentProcess()):
            return f"assign failed ({ctypes.get_last_error()})"
        _JOB = job
        bg = bool(_k32.SetPriorityClass(_k32.GetCurrentProcess(), _BACKGROUND_BEGIN))
        return f"job {job_mb} MB, below-normal, kill-on-close, background={bg}"
    except Exception as e:  # noqa: BLE001 - the relay still runs, just without the limits
        return f"limits not applied: {type(e).__name__}"


def peak_mb():
    if _JOB is None:
        return None
    info = _Ext()
    if not _k32.QueryInformationJobObject(_JOB, _EXT_INFO, ctypes.byref(info), ctypes.sizeof(info), None):
        return None
    return round(info.PeakJobMemoryUsed / 1024 / 1024)


def battery():
    """(on AC power, percent or None)."""
    if os.name != "nt":
        return True, None
    s = _Power()
    if not _k32.GetSystemPowerStatus(ctypes.byref(s)):
        return True, None
    return s.ACLineStatus != 0, (None if s.BatteryLifePercent == 255 else s.BatteryLifePercent)


def low_battery(on_ac, pct, minimum=MIN_BATTERY):
    return not on_ac and pct is not None and pct < minimum


def on_low_battery():
    return low_battery(*battery())


def idle_seconds():
    if os.name != "nt":
        return 10 ** 6
    li = _LastInput(cbSize=ctypes.sizeof(_LastInput))
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return 10 ** 6
    return ((_k32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000


def is_catch_up(now=None):
    t = (now or datetime.now()).time()
    return not (dtime(*WINDOW[0]) <= t <= dtime(*WINDOW[1]))


def wait_idle(need_s=300, max_wait_s=90 * 60, poll_s=60, idle=idle_seconds, sleep=time.sleep):
    """Wait (sleeping - no work) until there was no keyboard/mouse input for need_s. False if it never happened."""
    waited = 0
    while idle() < need_s:
        if waited >= max_wait_s:
            return False
        sleep(poll_s)
        waited += poll_s
    return True
