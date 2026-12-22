# -*- coding: utf-8 -*-
"""DISM 组件清理测试。

重点：
    - 清理项默认不勾选、需要管理员权限且不按路径删除；
    - 普通权限下拒绝执行并给出明确原因；
    - 成功时通过系统盘可用空间差值估算释放量；
    - /ResetBase 开关正确传递给 DISM；
    - 失败、取消时结果与错误信息可读；
    - execute_target 能正确分派并汇报失败明细。
"""

import os
import sys
import threading

import pytest

from src.core import dism
from src.core.cleaner import execute_target
from src.core.targets import build_targets
from src.utils.config import GENERAL, Config


class _Cfg:
    temp_min_age_seconds = 86400
    dism_reset_base = True

    def ensure_target(self, key, default):
        pass

    def target_default(self, key, default):
        return default

    def custom_targets(self):
        return []


def _dism_target():
    return next(t for t in build_targets(None) if t["key"] == "dism_cleanup")


def _mock_env(monkeypatch, results):
    calls = []

    def fake_run(args, cancel=None, log=None):
        calls.append(args)
        return results(args)

    monkeypatch.setattr(dism, "is_admin", lambda: True)
    monkeypatch.setattr(dism, "dism_path", lambda: r"C:\Windows\System32\Dism.exe")
    monkeypatch.setattr(dism, "run_dism", fake_run)
    return calls


def test_dism_target_is_optional_and_admin_only():
    t = _dism_target()
    assert t["dism"] is True
    assert t["dynamic_size"] is True
    assert t["needs_admin"] is True
    assert t["default"] is False
    assert t["reset_base"] is False
    assert t["paths"] == []


def test_dism_target_respects_reset_base_config():
    t = next(t for t in build_targets(_Cfg()) if t["key"] == "dism_cleanup")
    assert t["reset_base"] is True


def test_cleanup_requires_admin(monkeypatch):
    monkeypatch.setattr(dism, "is_admin", lambda: False)
    ok, freed, msg = dism.cleanup_component_store()
    assert ok is False
    assert freed == 0
    assert "管理员" in msg


def test_cleanup_success_measures_free_space_delta(monkeypatch):
    calls = _mock_env(monkeypatch, lambda _args: (0, ["操作成功完成。"], False))
    frees = iter([1000, 5000])
    monkeypatch.setattr(dism, "system_drive_free", lambda: next(frees))

    ok, freed, msg = dism.cleanup_component_store()
    assert ok is True
    assert freed == 4000
    assert calls == [["/Online", "/Cleanup-Image", "/StartComponentCleanup"]]
    assert "DISM" in msg


def test_cleanup_passes_reset_base(monkeypatch):
    calls = _mock_env(monkeypatch, lambda _args: (0, [], False))
    monkeypatch.setattr(dism, "system_drive_free", lambda: 100)

    ok, _freed, _msg = dism.cleanup_component_store(reset_base=True)
    assert ok is True
    assert calls[0][-1] == "/ResetBase"


def test_cleanup_failure_surfaces_detail(monkeypatch):
    _mock_env(monkeypatch, lambda _args: (
        1, ["错误: 0x800f081f", "找不到源文件"], False))
    monkeypatch.setattr(dism, "system_drive_free", lambda: 100)

    ok, freed, msg = dism.cleanup_component_store()
    assert ok is False
    assert freed == 0
    assert "0x800f081f" in msg


def test_cleanup_cancelled(monkeypatch):
    _mock_env(monkeypatch, lambda _args: (0, [], False))
    monkeypatch.setattr(dism, "system_drive_free", lambda: 100)
    event = threading.Event()
    event.set()

    ok, freed, msg = dism.cleanup_component_store(cancel=event)
    assert ok is False
    assert freed == 0
    assert "中止" in msg


def test_execute_target_dispatches_dism(monkeypatch):
    captured = {}

    def fake_cleanup(reset_base=False, cancel=None, log=None):
        captured["reset_base"] = reset_base
        return True, 1234, "完成"

    monkeypatch.setattr(dism, "cleanup_component_store", fake_cleanup)
    target = {"key": "dism_cleanup", "name": "DISM 组件清理（WinSxS）",
              "dism": True, "reset_base": True}

    freed, deleted, skipped, msg = execute_target(target)
    assert freed == 1234
    assert deleted == 1
    assert skipped == []
    assert msg is None
    assert captured["reset_base"] is True


def test_execute_target_dism_failure_reports_skip(monkeypatch):
    def fake_cleanup(reset_base=False, cancel=None, log=None):
        return False, 0, "DISM 组件清理失败：权限不足"

    monkeypatch.setattr(dism, "cleanup_component_store", fake_cleanup)
    target = {"key": "dism_cleanup", "name": "DISM 组件清理（WinSxS）",
              "dism": True}

    freed, deleted, skipped, msg = execute_target(target)
    assert freed == 0
    assert deleted == 0
    assert skipped == [("DISM 组件清理（WinSxS）", "DISM 组件清理失败：权限不足")]
    assert msg == "DISM 组件清理失败：权限不足"


def test_config_dism_reset_base_default_and_roundtrip(tmp_path):
    path = str(tmp_path / "settings.ini")
    cfg = Config(path)
    assert cfg.dism_reset_base is False

    cfg.set(GENERAL, "dism_reset_base", "true")
    assert cfg.save() is True
    reloaded = Config(path)
    assert reloaded.dism_reset_base is True


@pytest.mark.skipif(os.name != "nt", reason="DISM 仅在 Windows 有效")
def test_run_dism_filters_progress_lines(monkeypatch):
    monkeypatch.setattr(dism, "dism_path", lambda: sys.executable)
    seen = []
    script = ("print('hello dism'); "
              "print('[==========================100.0%==========================]'); "
              "print('done')")

    code, lines, cancelled = dism.run_dism(["-c", script], log=seen.append)
    assert code == 0
    assert cancelled is False
    assert any("hello dism" in line for line in lines)
    assert any("done" in line for line in lines)
    assert not any("100.0%" in line for line in seen)
