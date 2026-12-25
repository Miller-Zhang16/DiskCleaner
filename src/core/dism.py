# -*- coding: utf-8 -*-
"""DISM 组件存储（WinSxS）清理封装。

只调用 Windows 自带的 Dism.exe，不手动删除 WinSxS 目录：

    dism /Online /Cleanup-Image /StartComponentCleanup [/ResetBase]

注意事项：
    - 需要管理员权限；普通权限下 DISM 会返回 740，这里提前检查并给出明确提示；
    - /ResetBase 会把当前已安装更新固化为基线，之后无法卸载这些更新，默认关闭，
      由设置页开关控制；
    - DISM 不直接报告释放量，这里用清理前后系统盘可用空间的差值估算。
"""

import os
import queue
import re
import shutil
import subprocess
import threading

from ..utils.fmt import fmt_size
from ..utils.i18n import tr
from .runtime import is_admin

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PROGRESS_RE = re.compile(r"^\s*\[[=\-\s.\d%#]*\]\s*$")


def dism_path():
    """返回系统自带 Dism.exe 的路径；找不到时返回空字符串。"""
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = os.path.join(system_root, "System32", "Dism.exe")
    if os.path.isfile(candidate):
        return candidate
    found = shutil.which("Dism.exe") or shutil.which("dism")
    return found or ""


def _decode(raw):
    """按本机代码页解码 DISM 输出，失败时回退 UTF-8。"""
    if not raw:
        return ""
    for encoding in ("mbcs", "utf-8"):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _meaningful(line):
    """过滤空行与 DISM 的进度条行，只保留有信息量的输出。"""
    text = line.strip()
    if not text:
        return False
    if _PROGRESS_RE.match(text):
        return False
    if text.startswith("[") and text.endswith("]") and "%" in text:
        return False
    if set(text) <= set("=-#[] ."):
        return False
    return True


def _reader(stream, out_queue):
    """后台读取子进程输出，按 CR/LF 切分，避免进度条更新被阻塞。"""
    read = getattr(stream, "read1", stream.read)
    buffer = b""
    try:
        while True:
            try:
                chunk = read(4096)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            buffer += chunk
            parts = re.split(rb"[\r\n]+", buffer)
            buffer = parts.pop()
            for part in parts:
                out_queue.put(_decode(part))
        if buffer:
            out_queue.put(_decode(buffer))
    finally:
        out_queue.put(None)


def _terminate(proc):
    """终止 DISM 进程树；失败时回退到 proc.kill()。"""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, creationflags=_CREATE_NO_WINDOW, timeout=10)
        else:
            proc.terminate()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def run_dism(args, cancel=None, log=None):
    """执行 DISM 命令并流式读取输出。

    返回 ``(returncode, lines, cancelled)``。``log`` 回调只接收过滤后的有效输出行。
    """
    exe = dism_path()
    if not exe:
        return 1, [tr("dism.msg.exe_missing")], False
    try:
        proc = subprocess.Popen(
            [exe] + list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
    except OSError as e:
        return 1, [str(e)], False

    out_queue = queue.Queue()
    reader = threading.Thread(target=_reader, args=(proc.stdout, out_queue), daemon=True)
    reader.start()

    lines = []
    cancelled = False
    while True:
        if cancel is not None and cancel.is_set():
            cancelled = True
            break
        try:
            item = out_queue.get(timeout=0.2)
        except queue.Empty:
            if proc.poll() is not None and not reader.is_alive():
                break
            continue
        if item is None:
            break
        lines.append(item)
        if log and _meaningful(item):
            log("[DISM] %s" % item.strip())

    if cancelled:
        _terminate(proc)
    try:
        code = proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        _terminate(proc)
        try:
            code = proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            code = 1
    try:
        proc.stdout.close()
    except (OSError, AttributeError):
        pass
    return code, lines, cancelled


def system_drive_free():
    """当前系统盘的可用字节数；读取失败时返回 None。"""
    root = os.environ.get("SystemDrive", "C:")
    if not root.endswith("\\"):
        root += "\\"
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return None


def _failure_detail(lines):
    """从 DISM 输出中提取末尾的有效行作为失败原因。"""
    meaningful = [line.strip() for line in lines if _meaningful(line)]
    if not meaningful:
        return ""
    detail = " / ".join(meaningful[-3:])
    if len(detail) > 300:
        detail = detail[:297] + "..."
    return detail


def cleanup_component_store(reset_base=False, cancel=None, log=None):
    """调用 DISM 清理 WinSxS 中被取代的旧组件。

    返回 ``(ok, freed_bytes, message)``。``freed_bytes`` 按系统盘可用空间的前后差值估算。
    """
    if os.name != "nt":
        return False, 0, tr("dism.msg.windows_only")
    if not is_admin():
        return False, 0, tr("dism.msg.need_admin")
    if not dism_path():
        return False, 0, tr("dism.msg.exe_missing")
    if cancel is not None and cancel.is_set():
        return False, 0, tr("dism.msg.cancelled")

    args = ["/Online", "/Cleanup-Image", "/StartComponentCleanup"]
    if reset_base:
        args.append("/ResetBase")
    if log:
        log(tr("dism.log.start", args=" ".join(args)))

    free_before = system_drive_free()
    code, lines, cancelled = run_dism(args, cancel=cancel, log=log)
    if cancelled:
        return False, 0, tr("dism.msg.cancelled_partial")
    if code != 0:
        detail = _failure_detail(lines) or ("exit code %d" % code)
        return False, 0, tr("dism.msg.failed", detail=detail)

    free_after = system_drive_free()
    freed = 0
    if free_before is not None and free_after is not None:
        freed = max(0, free_after - free_before)
    if freed:
        msg = tr("dism.msg.done", size=fmt_size(freed))
    else:
        msg = tr("dism.msg.done_no_change")
    return True, freed, msg
