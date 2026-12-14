# -*- coding: utf-8 -*-
"""迁移后修复 Windows 快捷方式，并在回滚时恢复。

仅处理桌面、开始菜单与快速启动中明确指向被迁移目录的 .lnk；
快捷方式文件本身的位置和名称保持不变，目标、工作目录与图标路径一起更新。
实现使用 Windows 自带的 WScript.Shell，不引入第三方依赖。
"""

import base64
import json
import os
import subprocess
import sys
import tempfile


def _run_ps(script, extra_env=None):
    """执行一段 ASCII PowerShell 脚本，返回 ``(结果列表, 全局错误)``。"""
    if sys.platform != "win32":
        return [], None
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    fd, script_path = tempfile.mkstemp(prefix="diskcleaner-links-", suffix=".ps1")
    try:
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as fh:
            fh.write(script)
        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-File", script_path],
                capture_output=True, creationflags=flags, timeout=120, env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            return [], str(e)
    finally:
        try:
            os.remove(script_path)
        except OSError:
            pass
    stdout = proc.stdout.decode("utf-8-sig", "replace").strip()
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8-sig", "replace").strip()
        return [], detail or stdout or ("PowerShell 返回码 %d" % proc.returncode)
    if not stdout:
        return [], None
    try:
        data = json.loads(stdout)
    except ValueError as e:
        return [], "无法解析快捷方式修复结果：%s" % e
    return data if isinstance(data, list) else [data], None


_REPAIR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$src = [IO.Path]::GetFullPath($env:DC_SRC).TrimEnd('\')
$dst = [IO.Path]::GetFullPath($env:DC_DST).TrimEnd('\')
$prefix = $src + '\'
function Convert-MigratedPath([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value)) { return $Value }
    $expanded = [Environment]::ExpandEnvironmentVariables($Value).Trim('"')
    if ($expanded.Equals($src, [StringComparison]::OrdinalIgnoreCase)) { return $dst }
    if ($expanded.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        return $dst + $expanded.Substring($src.Length)
    }
    return $Value
}
if ($env:DC_ROOTS) {
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:DC_ROOTS))
    $roots = @($json | ConvertFrom-Json)
} else {
    $roots = @(
        [Environment]::GetFolderPath('Desktop'),
        [Environment]::GetFolderPath('CommonDesktopDirectory'),
        [Environment]::GetFolderPath('Programs'),
        [Environment]::GetFolderPath('CommonPrograms'),
        (Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch')
    )
}
$roots = $roots | Where-Object {
    $_ -and (Test-Path -LiteralPath $_ -PathType Container)
} | Select-Object -Unique
$shell = New-Object -ComObject WScript.Shell
$results = @()
foreach ($root in $roots) {
    $files = Get-ChildItem -LiteralPath $root -Filter '*.lnk' -Recurse -Force -ErrorAction SilentlyContinue
    foreach ($file in $files) {
        try {
            $lnk = $shell.CreateShortcut($file.FullName)
            $oldTarget = [string]$lnk.TargetPath
            $oldWork = [string]$lnk.WorkingDirectory
            $oldIcon = [string]$lnk.IconLocation
            $newTarget = Convert-MigratedPath $oldTarget
            $newWork = Convert-MigratedPath $oldWork
            $newIcon = Convert-MigratedPath $oldIcon
            if ($newTarget -ne $oldTarget -or $newWork -ne $oldWork -or $newIcon -ne $oldIcon) {
                $lnk.TargetPath = $newTarget
                $lnk.WorkingDirectory = $newWork
                $lnk.IconLocation = $newIcon
                $lnk.Save()
                $results += [pscustomobject]@{
                    path = $file.FullName
                    old_target = $oldTarget; old_work = $oldWork; old_icon = $oldIcon
                    new_target = $newTarget; new_work = $newWork; new_icon = $newIcon
                }
            }
        } catch {
            $results += [pscustomobject]@{ path = $file.FullName; error = $_.Exception.Message }
        }
    }
}
$results | ConvertTo-Json -Depth 4 -Compress
"""


def repair_shortcuts(src, dst, roots=None):
    """把指向 ``src`` 的快捷方式改到 ``dst``。

    返回 ``(变更记录, 失败列表)``。变更记录保存新旧字段，供完整回滚恢复；
    ``roots`` 仅用于测试或限定扫描范围，默认扫描桌面、开始菜单和快速启动。
    """
    if sys.platform != "win32":
        return [], []
    env = {"DC_SRC": os.path.abspath(src), "DC_DST": os.path.abspath(dst)}
    if roots is not None:
        raw = json.dumps(list(roots), ensure_ascii=False).encode("utf-8")
        env["DC_ROOTS"] = base64.b64encode(raw).decode("ascii")
    items, error = _run_ps(_REPAIR_SCRIPT, env)
    if error:
        return [], [(src, error)]
    changes = [item for item in items if not item.get("error")]
    failures = [(item.get("path", ""), item["error"])
                for item in items if item.get("error")]
    return changes, failures


def restore_shortcuts(changes):
    """按迁移记录中的旧字段恢复快捷方式，返回失败列表。"""
    if sys.platform != "win32" or not changes:
        return []
    updates = [{
        "path": item.get("path", ""),
        "target": item.get("old_target", ""),
        "work": item.get("old_work", ""),
        "icon": item.get("old_icon", ""),
    } for item in changes]
    encoded = base64.b64encode(
        json.dumps(updates, ensure_ascii=False).encode("utf-8")).decode("ascii")
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__PAYLOAD__'))
$updates = @($json | ConvertFrom-Json)
$shell = New-Object -ComObject WScript.Shell
$results = @()
foreach ($item in $updates) {
    try {
        $lnk = $shell.CreateShortcut([string]$item.path)
        $lnk.TargetPath = [string]$item.target
        $lnk.WorkingDirectory = [string]$item.work
        $lnk.IconLocation = [string]$item.icon
        $lnk.Save()
        $results += [pscustomobject]@{ path = [string]$item.path }
    } catch {
        $results += [pscustomobject]@{ path = [string]$item.path; error = $_.Exception.Message }
    }
}
$results | ConvertTo-Json -Depth 3 -Compress
""".replace("__PAYLOAD__", encoded)
    items, error = _run_ps(script)
    if error:
        return [(updates[0]["path"], error)]
    return [(item.get("path", ""), item["error"])
            for item in items if item.get("error")]
