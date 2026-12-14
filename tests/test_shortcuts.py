# -*- coding: utf-8 -*-
"""迁移快捷方式：目标、工作目录、图标修复与回滚恢复。"""

import sys

import pytest

from src.core.shortcuts import _run_ps, repair_shortcuts, restore_shortcuts


def _create_link(path, target, work, icon):
    script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($env:DC_LINK)
$lnk.TargetPath = $env:DC_TARGET
$lnk.WorkingDirectory = $env:DC_WORK
$lnk.IconLocation = $env:DC_ICON
$lnk.Save()
"""
    _, error = _run_ps(script, {
        "DC_LINK": str(path), "DC_TARGET": str(target),
        "DC_WORK": str(work), "DC_ICON": str(icon),
    })
    assert error is None, error


def _read_link(path):
    script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($env:DC_LINK)
[pscustomobject]@{
    target = [string]$lnk.TargetPath
    work = [string]$lnk.WorkingDirectory
    icon = [string]$lnk.IconLocation
} | ConvertTo-Json -Compress
"""
    items, error = _run_ps(script, {"DC_LINK": str(path)})
    assert error is None, error
    return items[0]


@pytest.mark.skipif(sys.platform != "win32", reason="快捷方式测试仅在 Windows 有效")
def test_repair_and_restore_shortcut(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    links = tmp_path / "links"
    src.mkdir()
    dst.mkdir()
    links.mkdir()
    app_link = links / "app.lnk"
    other_link = links / "other.lnk"
    old_target = src / "app.exe"
    old_icon = str(src / "app.ico") + ",0"
    _create_link(app_link, old_target, src, old_icon)
    _create_link(other_link, tmp_path / "other.exe", tmp_path, "")

    changes, failures = repair_shortcuts(str(src), str(dst), roots=[str(links)])

    assert failures == []
    assert len(changes) == 1
    repaired = _read_link(app_link)
    assert repaired["target"] == str(dst / "app.exe")
    assert repaired["work"] == str(dst)
    assert repaired["icon"] == str(dst / "app.ico") + ",0"
    # 不指向被迁移目录的快捷方式保持原样
    assert _read_link(other_link)["target"] == str(tmp_path / "other.exe")

    failures = restore_shortcuts(changes)
    assert failures == []
    restored = _read_link(app_link)
    assert restored["target"] == str(old_target)
    assert restored["work"] == str(src)
    assert restored["icon"] == old_icon
