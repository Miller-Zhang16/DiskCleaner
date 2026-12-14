# -*- coding: utf-8 -*-
"""把文件或目录移入 Windows 回收站。

缓存类目标可以直接永久删除，但重复文件、下载目录、浏览页手动删除的
项目属于用户数据，误删后无法恢复，因此这些场景统一走系统回收站，
用户可以随时还原。实现使用 Shell API，不引入第三方依赖。
"""

import ctypes
import os
import struct
import sys
import time
import uuid
from ctypes import wintypes

from ..utils.fmt import long_path

FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_NOCONFIRMMKDIR = 0x0200
FOF_WANTNUKEWARNING = 0x4000


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", ctypes.c_void_p),
        ("pTo", ctypes.c_void_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_void_p),
    ]


def supported():
    """当前系统是否支持移入回收站。"""
    return sys.platform == "win32"


def _path_exists(path):
    """长路径感知的存在性检查，兼容扫描器返回的普通路径与 ``\\\\?\\`` 路径。"""
    if os.path.exists(path):
        return True
    try:
        return os.path.exists(long_path(path))
    except (OSError, ValueError):
        return False


def _shell_path(path):
    """返回旧 Shell API 可接受的路径；超长路径转换为系统短路径。"""
    absolute = os.path.abspath(path)
    if not absolute.startswith("\\\\?\\") and len(absolute) < 240:
        return absolute
    try:
        fn = ctypes.windll.kernel32.GetShortPathNameW
        fn.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        fn.restype = wintypes.DWORD
        source = long_path(absolute)
        needed = fn(source, None, 0)
        if not needed:
            return None
        buf = ctypes.create_unicode_buffer(needed)
        return buf.value if fn(source, buf, needed) else None
    except (AttributeError, OSError):
        return None


class _TokenUser(ctypes.Structure):
    _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]


def _current_user_sid():
    """读取当前用户 SID，用于定位其回收站目录。"""
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD))
    advapi32.ConvertSidToStringSidW.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008,
                                     ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, 1, buf, size.value,
                                            ctypes.byref(size)):
            return None
        info = ctypes.cast(buf, ctypes.POINTER(_TokenUser)).contents
        text = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(info.sid, ctypes.byref(text)):
            return None
        try:
            return text.value
        finally:
            kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    except (AttributeError, OSError):
        return None
    finally:
        kernel32.CloseHandle(token)


def _plain_path(path):
    """去掉 Win32 扩展路径前缀，回收站恢复信息中保存常规绝对路径。"""
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\?\\UNC\\"):
        return "\\\\" + absolute[8:]
    if absolute.startswith("\\\\?\\"):
        return absolute[4:]
    return absolute


def _recycle_long_path(path):
    """长路径回退：同卷移动到当前用户回收站，并写入 Windows $I 恢复信息。"""
    absolute = os.path.abspath(path)
    source = long_path(absolute)
    plain = _plain_path(absolute)
    drive = os.path.splitdrive(plain)[0]
    if len(drive) != 2 or not drive.endswith(":"):
        return False, "网络路径不支持长路径回收站回退"
    try:
        st = os.lstat(source)
        is_dir = os.path.isdir(source)
        sid = _current_user_sid()
        if not sid:
            return False, "无法读取当前用户 SID，不能定位回收站"
        recycle_dir = os.path.join(drive + "\\", "$Recycle.Bin", sid)
        os.makedirs(recycle_dir, exist_ok=True)
        suffix = "" if is_dir else os.path.splitext(plain)[1]
        if len(suffix) > 16:
            suffix = ""
        token = uuid.uuid4().hex[:12].upper()
        recycled = os.path.join(recycle_dir, "$R" + token + suffix)
        info_path = os.path.join(recycle_dir, "$I" + token + suffix)
        os.rename(source, recycled)
    except OSError as e:
        return False, "长路径移入回收站失败：%s" % e

    # Windows 10 的 $I 格式：版本 2、文件体积、删除 FILETIME、路径字符数、UTF-16 路径
    filetime = time.time_ns() // 100 + 116444736000000000
    encoded_path = (plain + "\0").encode("utf-16-le")
    metadata = struct.pack("<QQQL", 2, 0 if is_dir else st.st_size,
                           filetime, len(encoded_path) // 2)
    metadata += encoded_path
    try:
        with open(info_path, "xb") as fh:
            fh.write(metadata)
    except OSError as e:
        try:
            os.rename(recycled, source)
        except OSError as restore_error:
            return False, "回收站信息写入失败，且文件恢复失败：%s；%s" % (e, restore_error)
        return False, "回收站信息写入失败，文件已恢复原位：%s" % e
    return True, None


def send_to_trash(paths):
    """逐个移入回收站，返回 ``(moved_paths, failures[(path, reason)])``。

    逐个处理而不是一次批量提交，因为 SHFileOperation 的返回值无法定位
    具体是哪一项失败；逐项失败可以准确记入清理结果。
    """
    moved, failed = [], []
    for p in paths or []:
        if not supported():
            failed.append((p, "当前系统不支持回收站"))
            continue
        if not _path_exists(p):
            failed.append((p, "路径不存在"))
            continue
        ok, err = _send_one(p)
        if ok:
            moved.append(p)
        else:
            failed.append((p, err))
    return moved, failed


def _send_one(path):
    shell_path = _shell_path(path)
    if (shell_path is None or len(shell_path) >= 240
            or shell_path.startswith("\\\\?\\")):
        return _recycle_long_path(path)
    ole32 = ctypes.windll.ole32
    # 后台线程调用 Shell API 前需要初始化 COM
    ole32.CoInitialize(None)
    try:
        # pFrom 必须是「以双 NUL 结尾」的路径列表
        buf = ctypes.create_unicode_buffer(shell_path + "\0")
        op = _SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = ctypes.addressof(buf)
        op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
                     | FOF_NOERRORUI | FOF_NOCONFIRMMKDIR | FOF_WANTNUKEWARNING)
        fn = ctypes.windll.shell32.SHFileOperationW
        fn.argtypes = (ctypes.POINTER(_SHFILEOPSTRUCTW),)
        fn.restype = ctypes.c_int
        code = fn(ctypes.byref(op))
        if code != 0:
            return False, "回收站操作失败（代码 %d）" % code
        if op.fAnyOperationsAborted:
            return False, "操作被取消"
        if _path_exists(path):
            return False, "文件仍存在，可能被占用"
        return True, None
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    finally:
        ole32.CoUninitialize()
