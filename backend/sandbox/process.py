"""受限子进程执行器：Windows Job Object + 挂起启动 + 输出上限。

安全目标：
- 进程从第一条指令前就进入 Job，禁止事后绑定（先 CREATE_SUSPENDED，
  加入 Job 后再恢复线程）；
- Job 限制内存、CPU 时间、活动进程数，关闭句柄即杀掉整棵进程树；
- 环境变量白名单，API Key/Token 不会泄漏给脚本；
- stdout/stderr 有硬上限，超过即终止，防止管道灌爆主进程；
- 超时/取消统一走 TerminateJobObject，孙进程一并清理。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

IS_WINDOWS = os.name == "nt"

CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000

JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

JobObjectExtendedLimitInformation = 9
THREAD_SUSPEND_RESUME = 0x0002
TH32CS_SNAPTHREAD = 0x00000004

# 只保留运行解释器/脚本必需的环境变量。刻意排除 API_KEY、TOKEN、代理口令。
ENV_ALLOWLIST = frozenset(
    {
        "allusersprofile",
        "appdata",
        "commonprogramfiles",
        "commonprogramfiles(x86)",
        "commonprogramw6432",
        "comspec",
        "driverdata",
        "home",
        "homedrive",
        "homepath",
        "lang",
        "localappdata",
        "logonserver",
        "number_of_processors",
        "os",
        "pathext",
        "path",
        "processoarchitecture",
        "processor_architecture",
        "processor_identifier",
        "processor_level",
        "processor_revision",
        "programdata",
        "programfiles",
        "programfiles(x86)",
        "programw6432",
        "psmodulepath",
        "public",
        "systemdrive",
        "systemroot",
        "temp",
        "tmp",
        "userdomain",
        "username",
        "userprofile",
        "windir",
    }
)
ENV_PREFIX_ALLOWLIST = ("floworder_", "python")


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", ctypes.c_long),
        ("tpDeltaPri", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
    ]


def _kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


@dataclass
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    output_truncated: bool = False


@dataclass
class SandboxLimits:
    max_memory_mb: int = 1024
    max_processes: int = 16
    max_output_bytes: int = 1024 * 1024
    max_input_bytes: int = 1024 * 1024
    cpu_seconds: float | None = None
    extra_env: Mapping[str, str] = field(default_factory=dict)


def sanitized_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        lower = key.lower()
        if lower in ENV_ALLOWLIST or lower.startswith(ENV_PREFIX_ALLOWLIST):
            env[key] = value
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    if extra:
        env.update({str(key): str(value) for key, value in extra.items()})
    return env


def _resume_process(pid: int) -> None:
    """恢复 CREATE_SUSPENDED 进程的所有线程（通常只有一个）。"""
    kernel32 = _kernel32()
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if snap in (None, -1):
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot 失败")
    entry = _THREADENTRY32()
    entry.dwSize = ctypes.sizeof(_THREADENTRY32)
    try:
        if not kernel32.Thread32First(snap, ctypes.byref(entry)):
            raise OSError(ctypes.get_last_error(), "Thread32First 失败")
        while True:
            if entry.th32OwnerProcessID == pid:
                handle = kernel32.OpenThread(THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if handle:
                    kernel32.ResumeThread(handle)
                    kernel32.CloseHandle(handle)
            if not kernel32.Thread32Next(snap, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)


def _create_job(limits: SandboxLimits, cpu_seconds: float) -> int:
    kernel32 = _kernel32()
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObject 失败")
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | JOB_OBJECT_LIMIT_JOB_MEMORY
        | JOB_OBJECT_LIMIT_PROCESS_TIME
        | JOB_OBJECT_LIMIT_JOB_TIME
    )
    info.BasicLimitInformation.ActiveProcessLimit = max(1, int(limits.max_processes))
    # 单位 100ns；PROCESS_TIME 用 PerProcessUserTimeLimit，JOB_TIME 用
    # PerJobUserTimeLimit。两个字段设错会直接得到 ERROR_INVALID_PARAMETER。
    ticks = int(max(1.0, cpu_seconds) * 10_000_000)
    info.BasicLimitInformation.PerProcessUserTimeLimit = ticks
    info.BasicLimitInformation.PerJobUserTimeLimit = ticks
    memory = max(64, int(limits.max_memory_mb)) * 1024 * 1024
    info.ProcessMemoryLimit = memory
    info.JobMemoryLimit = memory
    ok = kernel32.SetInformationJobObject(
        job,
        JobObjectExtendedLimitInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        error = ctypes.get_last_error()
        kernel32.CloseHandle(job)
        raise OSError(error, "SetInformationJobObject 失败")
    return int(job)


def _assign(job: int, process_handle: int) -> None:
    kernel32 = _kernel32()
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    if not kernel32.AssignProcessToJobObject(job, process_handle):
        raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject 失败")


def _terminate_job(job: int, exit_code: int = 1) -> None:
    kernel32 = _kernel32()
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject(job, exit_code)


def _close_handle(handle: int) -> None:
    try:
        kernel32 = _kernel32()
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def _bounded_reader(stream, sink: bytearray, limit: int, overflow: threading.Event) -> None:
    total = 0
    try:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            total += len(chunk)
            if len(sink) < limit:
                sink.extend(chunk[: max(0, limit - len(sink))])
            if total > limit:
                overflow.set()
                break
    except (OSError, ValueError):
        pass


def _decode(data: bytes) -> str:
    return bytes(data).decode("utf-8", errors="replace")


def _spawn(command: Sequence[str], cwd: str | Path, limits: SandboxLimits) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        list(command),
        cwd=str(cwd),
        env=sanitized_env(limits.extra_env),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
    )


def _start_readers(
    process: subprocess.Popen[bytes], limit: int
) -> tuple[bytearray, bytearray, list[threading.Thread], threading.Event]:
    out = bytearray()
    err = bytearray()
    overflow = threading.Event()
    readers = [
        threading.Thread(
            target=_bounded_reader,
            args=(process.stdout, out, limit, overflow),
            daemon=True,
        ),
        threading.Thread(
            target=_bounded_reader,
            args=(process.stderr, err, limit, overflow),
            daemon=True,
        ),
    ]
    for thread in readers:
        thread.start()
    return out, err, readers, overflow


def _feed_stdin(process: subprocess.Popen[bytes], payload: bytes) -> None:
    def write() -> None:
        assert process.stdin is not None
        try:
            process.stdin.write(payload)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass

    threading.Thread(target=write, daemon=True).start()


def _supervise(
    process: subprocess.Popen[bytes],
    job: int,
    timeout: float,
    cancel_event: threading.Event | None,
    overflow: threading.Event,
) -> tuple[bool, bool]:
    timed_out = False
    truncated = False
    started = time.monotonic()
    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_job(job)
            break
        if overflow.is_set():
            truncated = True
            _terminate_job(job)
            break
        if time.monotonic() - started > timeout:
            timed_out = True
            _terminate_job(job)
            break
        time.sleep(0.05)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover - 防御
        _terminate_job(job)
        process.wait(timeout=5)
    return timed_out, truncated


def run_sandboxed(
    command: Sequence[str],
    *,
    cwd: str | Path,
    timeout: float,
    limits: SandboxLimits | None = None,
    stdin_text: str = "",
    cancel_event: threading.Event | None = None,
) -> SandboxResult:
    """在 Job Object 内运行命令，返回有上限的输出。"""
    limits = limits or SandboxLimits()
    stdin_bytes = stdin_text.encode("utf-8", errors="replace")
    if len(stdin_bytes) > limits.max_input_bytes:
        raise ValueError(
            f"输入超过 {limits.max_input_bytes // 1024} KB，拒绝启动沙箱进程"
        )
    if not IS_WINDOWS:
        return _run_fallback(
            command, cwd=cwd, timeout=timeout, limits=limits, stdin_text=stdin_text
        )

    job = _create_job(limits, limits.cpu_seconds or (timeout * 2 + 5))
    process: subprocess.Popen[bytes] | None = None
    try:
        process = _spawn(command, cwd, limits)
        try:
            _assign(job, int(process._handle))  # type: ignore[attr-defined]
        except OSError:
            process.kill()
            process.wait(timeout=5)
            raise
        _resume_process(process.pid)
        out, err, readers, overflow = _start_readers(process, limits.max_output_bytes)
        _feed_stdin(process, stdin_bytes)
        timed_out, truncated = _supervise(process, job, timeout, cancel_event, overflow)
        for thread in readers:
            thread.join(timeout=2)
        return SandboxResult(
            returncode=int(process.returncode if process.returncode is not None else -1),
            stdout=_decode(out),
            stderr=_decode(err),
            timed_out=timed_out,
            output_truncated=truncated,
        )
    finally:
        if process is not None and process.poll() is None:
            try:
                _terminate_job(job)
            except OSError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                process.kill()
        if process is not None:
            for stream in (process.stdin, process.stdout, process.stderr):
                try:
                    stream.close()  # type: ignore[union-attr]
                except (OSError, AttributeError):
                    pass
        _close_handle(job)


def _run_fallback(
    command: Sequence[str],
    *,
    cwd: str | Path,
    timeout: float,
    limits: SandboxLimits,
    stdin_text: str,
) -> SandboxResult:
    """非 Windows 仅用于开发测试；生产以 Windows Job Object 为准。"""
    completed = subprocess.run(
        list(command),
        cwd=str(cwd),
        input=stdin_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
        env=sanitized_env(limits.extra_env),
    )
    out = completed.stdout[-limits.max_output_bytes :]
    err = completed.stderr[-limits.max_output_bytes :]
    return SandboxResult(
        returncode=completed.returncode,
        stdout=out,
        stderr=err,
        output_truncated=len(completed.stdout) > limits.max_output_bytes
        or len(completed.stderr) > limits.max_output_bytes,
    )
