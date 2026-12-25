# -*- coding: utf-8 -*-
"""DiskCleaner 程序入口。

运行方式：
    源码运行：  python main.py
    打包运行：  DiskCleaner.exe
"""

import os
import sys
import tkinter as tk
import traceback

# 支持以脚本方式从任意工作目录运行
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.core.runtime import (  # noqa: E402
    apply_window_icon,
    config_path,
    custom_targets_path,
    data_dir,
    enable_dpi_awareness,
    icon_path,
    log_dir,
    logo_path,
    set_app_user_model_id,
)
from src.core.targets import build_targets  # noqa: E402
from src.gui.app import CleanupApp  # noqa: E402
from src.utils.config import Config  # noqa: E402
from src.utils.i18n import set_language, tr  # noqa: E402
from src.utils.logger import Logger  # noqa: E402


def _install_exception_hooks(root, logger):
    """把未捕获异常写入日志并提示用户。

    pythonw.exe 没有控制台，回调里抛出的异常原本会彻底静默，
    用户只看到「点了没反应」。这里统一记录日志，并只弹一次提示，
    避免异常反复触发时不断打断用户。
    """
    state = {"notified": False}

    def report(exc_type, exc, tb):
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            logger.error("未捕获异常：\n%s" % detail)
        except Exception:  # noqa: BLE001
            pass
        if state["notified"]:
            return
        state["notified"] = True
        try:
            from tkinter import messagebox
            messagebox.showerror(tr("app.msg.error_title"),
                                 tr("app.msg.error_body", error=str(exc)),
                                 parent=root)
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = report
    root.report_callback_exception = report


def main():
    logger = None
    try:
        enable_dpi_awareness()
        # 必须在创建窗口前设置，否则任务栏会显示解释器自带图标
        set_app_user_model_id()
        os.makedirs(data_dir(), exist_ok=True)

        # 配置：首次运行自动生成 data/settings.ini 与 data/custom_targets.txt
        config = Config(config_path(), custom_path=custom_targets_path())
        config.ensure_custom_targets_file()
        set_language(config.language)

        # 清理目标：合并内置目标与自定义目录，并同步勾选状态到配置
        targets = build_targets(config)
        config.save()

        logger = Logger(log_dir(), level=config.log_level,
                        max_bytes=config.log_max_bytes,
                        backup_count=config.log_backup_count)

        root = tk.Tk()
        _install_exception_hooks(root, logger)
        # 应用图标（Windows 窗口标题栏 + 任务栏）
        ico = icon_path()
        if ico:
            try:
                root.iconbitmap(ico)
            except Exception:
                pass
        # 部分 Windows 任务栏只认 iconphoto 设置的图标；图像需保持引用
        icon_photo = None
        logo = logo_path()
        if logo:
            try:
                icon_photo = tk.PhotoImage(file=logo)
                root.iconphoto(True, icon_photo)
            except Exception:
                icon_photo = None
        # 双保险：直接写 WM_SETICON，确保任务栏按钮也显示应用 logo。
        # Tk 会在窗口映射时把小图标重置为自带的羽毛图标，因此映射后再补写一次。
        apply_window_icon(root)
        root.after(150, lambda: apply_window_icon(root))
        root.after(800, lambda: apply_window_icon(root))
        app = CleanupApp(root, config, logger, targets)
        root.protocol("WM_DELETE_WINDOW", app.on_close)
        root.mainloop()
    except Exception:  # noqa: BLE001
        detail = traceback.format_exc()
        if logger is not None:
            logger.error("程序异常退出：\n%s" % detail)
        else:
            # 日志对象尚未创建（例如配置读取失败），退化为写入文件
            try:
                os.makedirs(log_dir(), exist_ok=True)
                with open(os.path.join(log_dir(), "startup-crash.log"),
                          "a", encoding="utf-8") as f:
                    f.write(detail + "\n")
            except OSError:
                pass
        raise


if __name__ == "__main__":
    main()
