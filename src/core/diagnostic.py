# -*- coding: utf-8 -*-
"""导出诊断包。

用户反馈「删不掉」「界面异常」时，仅凭一句描述很难定位。诊断包把版本、
系统信息、配置、最近日志与历史记录打成一个 zip，用户可以直接发回，
避免反复索取环境信息。
"""

import os
import platform
import sys
import time
import zipfile

from ..version import VERSION
from .runtime import app_root, data_dir, is_admin


def _safe_mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def _read_tail_lines(path, limit=200_000, max_lines=200):
    """读取文件末尾的最后 ``max_lines`` 行，避免大文件只取到开头旧数据。"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - limit)
            f.seek(start)
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]  # 起始位置可能落在某行中间，丢弃残行
    return lines[-max_lines:]


def build_diagnostics(dest_zip, data_root=None):
    """生成诊断包，返回写入的文件数量。"""
    root = app_root()
    data = data_root or data_dir()
    info = [
        "DiskCleaner v%s" % VERSION,
        "generated: %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
        "python: %s" % sys.version.replace("\n", " "),
        "platform: %s" % platform.platform(),
        "admin: %s" % is_admin(),
        "app_root: %s" % root,
        "data_dir: %s" % data,
    ]

    count = 0
    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("version.txt", "\n".join(info) + "\n")
        count += 1

        for name in ("settings.ini", "custom_targets.txt"):
            p = os.path.join(data, name)
            if os.path.isfile(p):
                zf.write(p, "config/" + name)
                count += 1

        log_dir = os.path.join(data, "logs")
        if os.path.isdir(log_dir):
            try:
                names = [os.path.join(log_dir, n) for n in os.listdir(log_dir)]
            except OSError:
                names = []
            names = [p for p in names if os.path.isfile(p)]
            # 只带最近 3 个日志文件，避免诊断包过大
            for p in sorted(names, key=_safe_mtime, reverse=True)[:3]:
                zf.write(p, "logs/" + os.path.basename(p))
                count += 1

        history = os.path.join(data, "history.jsonl")
        if os.path.isfile(history):
            tail = _read_tail_lines(history)
            zf.writestr("history/recent.jsonl", "\n".join(tail) + "\n")
            count += 1

        growth = os.path.join(data, "growth.json")
        if os.path.isfile(growth):
            zf.write(growth, "growth.json")
            count += 1

        migrations = os.path.join(data, "migrations.json")
        if os.path.isfile(migrations):
            zf.write(migrations, "migrations.json")
            count += 1

    return count
