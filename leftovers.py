"""Programs a worker, or a check it wrote, starts and forgets. They would go on after the task: a second watcher, a
server on a port the next task needs.

`contain()` puts this process in a Windows job object. Everything started from here on belongs to the job too, also when
the program in between has ended. `sweep()` stops what is still running and names it. Closing the job, which happens
however this process ends, stops the rest.

Not caught: a program started by another one that is outside the job, such as Task Scheduler, a service or WMI."""
import ctypes
import os
import subprocess
import time

_JOB = None
CONSOLE = ("conhost.exe", "openconsole.exe")     # the console window's own process, which this one may be using
KILL_ON_CLOSE = 0x2000
QUERY_AND_TERMINATE = 0x1000 | 0x0001


class _Limits(ctypes.Structure):                 # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, with its two parts written out
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", ctypes.c_uint32),
                ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", ctypes.c_uint32),
                ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32), ("scheduling", ctypes.c_uint32),
                ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]


class _Pids(ctypes.Structure):                   # JOBOBJECT_BASIC_PROCESS_ID_LIST
    _fields_ = [("assigned", ctypes.c_uint32), ("listed", ctypes.c_uint32), ("pids", ctypes.c_size_t * 4096)]


def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, number = ctypes.c_void_p, ctypes.c_uint32
    k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = k.OpenProcess.restype = handle
    k.CreateJobObjectW.argtypes = [handle, ctypes.c_wchar_p]
    k.SetInformationJobObject.argtypes = [handle, ctypes.c_int, handle, number]
    k.QueryInformationJobObject.argtypes = [handle, ctypes.c_int, handle, number, handle]
    k.AssignProcessToJobObject.argtypes = [handle, handle]
    k.OpenProcess.argtypes = [number, ctypes.c_int, number]
    k.IsProcessInJob.argtypes = [handle, handle, ctypes.POINTER(ctypes.c_int)]
    k.QueryFullProcessImageNameW.argtypes = [handle, number, ctypes.c_wchar_p, ctypes.POINTER(number)]
    k.TerminateProcess.argtypes = [handle, number]
    k.CloseHandle.argtypes = [handle]
    return k


def contain():
    """Only for a program of its own (run_worker.py, loop.py on one task): it cannot be undone. True when it worked."""
    global _JOB
    if os.name != "nt" or _JOB:
        return bool(_JOB)
    k = _kernel()
    job = k.CreateJobObjectW(None, None)
    limits = _Limits(flags=KILL_ON_CLOSE)
    if not (job and k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
        k.CloseHandle(job) if job else None
        return False
    _JOB = job
    return True


def _others(k):
    """pid -> program name for what else is in the job."""
    found, out = _Pids(), {}
    k.QueryInformationJobObject(_JOB, 3, ctypes.byref(found), ctypes.sizeof(found), None)
    for pid in found.pids[:found.listed]:
        process = pid != os.getpid() and k.OpenProcess(QUERY_AND_TERMINATE, False, pid)
        if not process:
            continue
        name, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint32(1024)
        k.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size))
        k.CloseHandle(process)
        program = os.path.basename(name.value)
        if program.lower() not in CONSOLE:
            out[pid] = program or f"process {pid}"
    return out


def _commands(programs):
    """The command line of each, for the report; the program's name where Windows does not give one."""
    wanted = " or ".join(f"ProcessId={pid}" for pid in programs)
    try:
        said = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                               "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process -Filter "
                               f"'{wanted}' | ForEach-Object {{ \"$($_.ProcessId) $($_.CommandLine)\" }}"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                              creationflags=subprocess.CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        said = ""
    lines = dict(line.split(" ", 1) for line in said.splitlines() if " " in line)
    return [" ".join(lines.get(str(pid), "").replace("`", "'").split())[:300] or name for pid, name in programs.items()]


def _stop(k, pid):
    process = k.OpenProcess(QUERY_AND_TERMINATE, False, pid)
    if not process:
        return
    ours = ctypes.c_int(0)                       # the number may belong to another program by now
    if k.IsProcessInJob(process, _JOB, ctypes.byref(ours)) and ours.value:
        k.TerminateProcess(process, 1)
    k.CloseHandle(process)


def sweep(grace=2.0):
    """Stops everything else in the job and returns the command lines, [] when nothing was left. What is just ending gets
    `grace` seconds to do so."""
    if not _JOB:
        return []
    k = _kernel()
    until = time.monotonic() + grace
    while (left := _others(k)) and time.monotonic() < until:
        time.sleep(.1)
    if not left:
        return []
    said = _commands(left)
    for _ in range(5):                           # one of them may start another while this goes on
        for pid in left:
            _stop(k, pid)
        time.sleep(.1)
        left = _others(k)
        if not left:
            break
    return said


def section(commands):
    """The lines that name them in a report, or none."""
    if not commands:
        return []
    return ["", "## Left running", "", *(f"- `{c}`" for c in commands), "", "Started during this run and still going at its end. They were stopped."]


def named(text):
    """The commands in the section above, read back from a worker's result."""
    part = (text or "").partition("\n## Left running\n")[2].partition("\n## ")[0]
    return [line[3:-1] for line in part.splitlines() if line.startswith("- `") and line.endswith("`")]
