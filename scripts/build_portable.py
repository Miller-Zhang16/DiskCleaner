# -*- coding: utf-8 -*-
"""构建 Embeddable Python 便携包（本地与 CI 共用的唯一构建入口）。

用法：
    python scripts/build_portable.py                 默认构建（无编译器时降级为 .bat）
    python scripts/build_portable.py --require-exe   强制要求生成 DiskCleaner.exe

产物：
    dist/DiskCleaner-portable/           便携目录
    dist/DiskCleaner-portable/DiskCleaner.exe  可直接双击的启动器
    dist/DiskCleaner-portable.zip        分发包（对外发布用此文件）

设计要点：
    - 不把 Python 编译成 exe（PyInstaller 运行时解压到 %TEMP%，易被企业安全软件拦截）
    - 用原生 C 启动器 DiskCleaner.exe 拉起 python-embed\\pythonw.exe
    - 找不到 C 编译器时默认降级为 DiskCleaner.bat；CI/发布使用 --require-exe 强制要求 exe
    - 构建结束后校验 zip 内确实包含启动器，避免产出不可用的分发包
"""

import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
PORTABLE = os.path.join(DIST, "DiskCleaner-portable")
ZIP_PATH = os.path.join(DIST, "DiskCleaner-portable.zip")
CACHE = os.path.join(DIST, ".cache")

# 便携包内嵌的解释器版本必须与本机构建解释器一致，否则 _tkinter.pyd 的 ABI 不兼容
EMBED_VERSION = "%d.%d.%d" % sys.version_info[:3]
EMBED_URL = (
    "https://www.python.org/ftp/python/%s/python-%s-embed-amd64.zip"
    % (EMBED_VERSION, EMBED_VERSION)
)

TCL_DIRS = [
    os.path.join("tcl", "tcl8.6"),
    os.path.join("tcl", "tk8.6"),
]

# tkinter 运行所需的 C 扩展与动态库。不同 Python 版本命名不同：
#   3.10-3.13: tcl86t.dll / tk86t.dll / zlib.dll，tcl 资源是解开的目录（tcl8.6/tk8.6）
#   3.14+:     tcl90.dll / tcl9tk90.dll / zlib1.dll，tcl 资源以 zip 形式分发
# 这里按版本探测，二者其一即可。
_TKINTER_ASSETS = (
    # (候选文件名元组, 是否必需)
    (("_tkinter.pyd",), True),
    (("tcl86t.dll", "tcl90.dll"), True),
    (("tk86t.dll", "tcl9tk90.dll"), True),
    (("zlib.dll", "zlib1.dll"), True),
)

# Embeddable 包自带的、本程序运行完全不会用到的模块与工具。
# 只删除程序未 import 的项：sqlite3 / ssl / lzma / bz2 / zstd / decimal /
# asyncio / multiprocessing / xml 等在源码中均无引用，保留纯属增加体积。
_PRUNE_EMBED = (
    "_asyncio.pyd",
    "_bz2.pyd",
    "_decimal.pyd",
    "_elementtree.pyd",
    "_lzma.pyd",
    "_multiprocessing.pyd",
    "_overlapped.pyd",
    "_remote_debugging.pyd",
    "_sqlite3.pyd",
    "_ssl.pyd",
    "_uuid.pyd",
    "_wmi.pyd",
    "_zoneinfo.pyd",
    "_zstd.pyd",
    "pyexpat.pyd",
    "select.pyd",
    "winsound.pyd",
    "sqlite3.dll",
    "libssl-3.dll",
    # libtommath.dll 不能删：Tcl 9（_tkinter）依赖它，删掉后 tkinter 加载失败
    "python.cat",     # 安装包签名目录，运行不需要
    "python.exe",     # 启动器只使用 pythonw.exe
)


def _copy_tcl_libs_314(prefix, dest):
    """Python 3.14+ 的 tcl/tk 资源：优先用目录，否则从 zip 解出。

    3.14 安装包里 tcl/tk 常以 ``libtcl9.0.x.zip`` / ``libtk9.0.x.zip`` 形式
    放在 ``<prefix>/tcl`` 下，需要解到 ``python-embed/tcl`` 供 _tkinter 加载。
    """
    tcl_src = os.path.join(prefix, "tcl")
    if not os.path.isdir(tcl_src):
        return False

    # 直接拷贝 zip 到目标，启动时由 _tkinter 自行读取（3.14 内建支持）
    os.makedirs(dest, exist_ok=True)
    copied = False
    for fname in os.listdir(tcl_src):
        if fname.startswith(("libtcl", "libtk")) and fname.endswith(".zip"):
            shutil.copy2(os.path.join(tcl_src, fname), os.path.join(dest, fname))
            copied = True
    return copied


def log(msg):
    print(msg, flush=True)


def fail(msg):
    print("[错误] " + msg, file=sys.stderr, flush=True)
    sys.exit(1)


def prepare_dir():
    """清空并重建产物目录（保留缓存，避免重复下载 10MB 解释器）。"""
    if os.path.isdir(PORTABLE):
        shutil.rmtree(PORTABLE, ignore_errors=True)
    os.makedirs(os.path.join(PORTABLE, "python-embed"), exist_ok=True)
    os.makedirs(CACHE, exist_ok=True)
    log("[1/7] 目录就绪: %s" % PORTABLE)


def download_embed():
    """下载（或复用缓存的）Python embeddable 压缩包。"""
    name = "python-%s-embed-amd64.zip" % EMBED_VERSION
    target = os.path.join(CACHE, name)
    if os.path.isfile(target) and os.path.getsize(target) > 1024 * 1024:
        log("[2/7] 复用缓存: %s" % name)
    else:
        log("[2/7] 下载 %s ..." % EMBED_URL)
        try:
            urllib.request.urlretrieve(EMBED_URL, target)
        except Exception as exc:
            fail("下载失败：%s\n      请确认 %s 存在可用的 embeddable 包。" % (exc, EMBED_VERSION))
    log("      解压到 python-embed ...")
    with zipfile.ZipFile(target) as zf:
        zf.extractall(os.path.join(PORTABLE, "python-embed"))


def copy_tkinter():
    """从当前解释器拷贝 tkinter 所需的三类资源（C 扩展 / tcl 资源 / Python 包）。"""
    log("[3/7] 集成 tkinter ...")
    prefix = sys.prefix
    dll_dirs = [os.path.join(prefix, "DLLs"), os.path.join(prefix, "Lib", "DLLs"), prefix]

    dest = os.path.join(PORTABLE, "python-embed")
    copied = 0
    for candidates, required in _TKINTER_ASSETS:
        found = False
        for fname in candidates:
            for d in dll_dirs:
                src = os.path.join(d, fname)
                if os.path.isfile(src):
                    shutil.copy2(src, dest)
                    copied += 1
                    found = True
                    break
            if found:
                break
        if required and not found:
            fail("未找到 tkinter 资源：%s，请确认当前 Python 安装了 tkinter。"
                 % "/".join(candidates))

    if copied < 3:
        fail("未找到 tkinter 的 C 扩展，请确认当前 Python 安装了 tkinter（官方安装包默认包含）。")

    # tcl/tk 资源：3.14+ 用 zip 形式；3.10-3.13 用解开的目录
    tcl_dest = os.path.join(dest, "tcl")
    if _copy_tcl_libs_314(prefix, tcl_dest):
        pass  # 3.14 zip 已就位
    else:
        for rel in ("tcl", os.path.join("Lib", "tcl")):
            src = os.path.join(prefix, rel)
            if os.path.isdir(src):
                shutil.copytree(src, tcl_dest, dirs_exist_ok=True)
                break
        else:
            fail("未找到 tcl 资源目录。")

    src = os.path.join(prefix, "Lib", "tkinter")
    if os.path.isdir(src):
        shutil.copytree(src, os.path.join(dest, "Lib", "tkinter"),
                        dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    else:
        fail("未找到 tkinter Python 包。")

    # 3.10-3.13 路径校验：只保留运行必需的两个 tcl 版本目录
    if os.path.isdir(os.path.join(tcl_dest, "tcl8.6")):
        for entry in os.listdir(tcl_dest):
            if entry not in ("tcl8.6", "tk8.6"):
                path = os.path.join(tcl_dest, entry)
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
        for rel in TCL_DIRS:
            if not os.path.isdir(os.path.join(dest, rel)):
                fail("tcl 目录缺失：%s" % rel)


def patch_pth():
    """配置 python*._pth：加入项目根与 Lib，并注释 import site。"""
    log("[4/7] 配置 _pth ...")
    embed = os.path.join(PORTABLE, "python-embed")
    candidates = [f for f in os.listdir(embed) if f.endswith("._pth")]
    if not candidates:
        fail("python-embed 中未找到 ._pth 文件。")
    path = os.path.join(embed, candidates[0])
    with open(path, "rb") as fh:
        text = fh.read().decode("utf-8")
    text = text.replace("\r\n", "\n")
    if "..\n" not in text:
        text = text.replace(".\n", ".\n..\nLib\n", 1)
    text = text.replace("import site", "#import site")
    with open(path, "wb") as fh:
        fh.write(text.encode("utf-8"))
    log("      %s 配置完成" % candidates[0])


def prune_embed():
    """删除运行不需要的解释器组件，尽量缩小分发包。

    data 目录不在包内：程序首次运行会自动创建 settings.ini、
    custom_targets.txt 与 logs，用户拿到的是完全干净的初始状态。
    """
    log("[5/7] 精简解释器 ...")
    embed = os.path.join(PORTABLE, "python-embed")
    removed = 0
    for name in _PRUNE_EMBED:
        path = os.path.join(embed, name)
        if os.path.isfile(path):
            os.remove(path)
            removed += 1
    lib = os.path.join(embed, "Lib")
    for base, dirs, _files in os.walk(lib):
        for d in list(dirs):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(base, d), ignore_errors=True)
                dirs.remove(d)
    log("      移除 %d 个未使用的组件" % removed)


def copy_project():
    """拷贝程序本体、源码与图标（data 由程序首次运行自动生成）。"""
    log("[6/7] 拷贝项目文件 ...")
    shutil.copy2(os.path.join(ROOT, "main.py"), PORTABLE)
    shutil.copytree(
        os.path.join(ROOT, "src"),
        os.path.join(PORTABLE, "src"),
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    assets = os.path.join(PORTABLE, "assets")
    os.makedirs(assets, exist_ok=True)
    for name in ("icon.ico", "logo.png"):
        src = os.path.join(ROOT, "assets", name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(assets, name))


def find_gcc():
    """按优先级查找 C 编译器：Nuitka 缓存（多层目录）→ PATH。"""
    roots = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Nuitka"),
        os.path.join(os.environ.get("APPDATA", ""), "Nuitka"),
    ]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for base, dirs, files in os.walk(root):
            if os.path.basename(base) == "bin" and "gcc.exe" in files:
                return os.path.join(base, "gcc.exe")
    return shutil.which("gcc")


def write_bat_launcher():
    """生成 .bat 启动器。

    始终生成，作为兜底入口：部分企业安全软件（深信服 aES、Trend Micro 等）
    会把自编译的 DiskCleaner.exe 当成可疑程序删除，此时仍可用 .bat 启动。
    """
    bat = os.path.join(PORTABLE, "DiskCleaner.bat")
    # 3.14+ 的 tcl/tk 是 zip 形式，由 _tkinter 自行加载，无需设 TCL_LIBRARY/TK_LIBRARY；
    # 3.10-3.13 是解开的目录，需要显式设置。按实际是否存在 tcl8.6 目录决定。
    tcl_dir = os.path.join(PORTABLE, "python-embed", "tcl", "tcl8.6")
    if os.path.isdir(tcl_dir):
        env_lines = (
            "set \"TCL_LIBRARY=%~dp0python-embed\\tcl\\tcl8.6\"\r\n"
            "set \"TK_LIBRARY=%~dp0python-embed\\tcl\\tk8.6\"\r\n"
        )
    else:
        env_lines = ""
    with open(bat, "w", encoding="utf-8") as fh:
        fh.write(
            "@echo off\r\n"
            "cd /d \"%~dp0\"\r\n"
            + env_lines +
            "start \"\" \"python-embed\\pythonw.exe\" \"main.py\"\r\n"
        )
    log("      DiskCleaner.bat 生成完成（exe 被安全软件拦截时的备用入口）")


def make_launcher():
    """编译原生 C 启动器；无编译器时降级为 .bat。"""
    log("[7/7] 生成启动器 ...")
    gcc = find_gcc()
    if gcc:
        windres = os.path.join(os.path.dirname(gcc), "windres.exe")
        res = os.path.join(ROOT, "launcher", "launcher.res")
        exe = os.path.join(PORTABLE, "DiskCleaner.exe")
        try:
            if os.path.isfile(windres):
                subprocess.run(
                    [windres, os.path.join(ROOT, "launcher", "launcher.rc"), "-O", "coff", "-o", res],
                    check=True, capture_output=True,
                )
            subprocess.run(
                [gcc, "-mwindows", "-O2", "-o", exe,
                 os.path.join(ROOT, "launcher", "launcher.c"), res,
                 "-luser32", "-lkernel32"],
                check=True, capture_output=True,
            )
            if os.path.isfile(exe):
                log("      DiskCleaner.exe 编译完成 (%d KB)" % (os.path.getsize(exe) // 1024))
                if os.path.isfile(res):
                    os.remove(res)
                write_bat_launcher()
                return
        except subprocess.CalledProcessError as exc:
            log("      [警告] 启动器编译失败，降级为 .bat：%s" % (exc.stderr or b"").decode("utf-8", "ignore")[:200])
    else:
        log("      [警告] 未找到 gcc，降级为 .bat 启动器")

    write_bat_launcher()


def make_zip():
    """打包分发包，排除字节码缓存与运行日志。"""
    if os.path.isfile(ZIP_PATH):
        os.remove(ZIP_PATH)
    count = 0
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for base, dirs, files in os.walk(PORTABLE):
            dirs[:] = [d for d in dirs if d != "__pycache__" and d != "logs"]
            for f in files:
                if f.endswith(".pyc"):
                    continue
                full = os.path.join(base, f)
                zf.write(full, os.path.relpath(full, DIST))
                count += 1
    return count


def verify_zip(require_exe=False):
    """校验分发包内容，确保包含可用的启动器与入口脚本。"""
    with zipfile.ZipFile(ZIP_PATH) as zf:
        names = set(zf.namelist())
    prefix = "DiskCleaner-portable/"
    if prefix + "main.py" not in names:
        fail("分发包缺少入口 main.py。")
    exe_entry = prefix + "DiskCleaner.exe"
    if require_exe and exe_entry not in names:
        fail("分发包缺少 DiskCleaner.exe 启动器（--require-exe 要求使用 MinGW gcc 编译）。")
    if not require_exe and exe_entry not in names and prefix + "DiskCleaner.bat" not in names:
        fail("分发包缺少启动器（DiskCleaner.exe 或 DiskCleaner.bat）。")
    log("  校验  : 分发包包含 %s" % ("DiskCleaner.exe" if exe_entry in names else "DiskCleaner.bat"))


def main():
    if os.name != "nt":
        fail("便携包构建仅支持 Windows。")

    require_exe = "--require-exe" in sys.argv[1:]

    log("=" * 46)
    log("  DiskCleaner 便携包构建")
    log("  内嵌 Python: %s" % EMBED_VERSION)
    log("=" * 46)

    prepare_dir()
    download_embed()
    copy_tkinter()
    patch_pth()
    prune_embed()
    copy_project()
    make_launcher()
    exe_path = os.path.join(PORTABLE, "DiskCleaner.exe")
    if require_exe and not os.path.isfile(exe_path):
        fail("未生成 DiskCleaner.exe 启动器（--require-exe 要求），请安装 MinGW gcc 后重试。")
    count = make_zip()
    verify_zip(require_exe=require_exe)

    size_mb = os.path.getsize(ZIP_PATH) / 1024 / 1024
    has_exe = os.path.isfile(exe_path)
    launcher = "DiskCleaner.exe" if has_exe else "DiskCleaner.bat"
    log("")
    log("=" * 46)
    log("  构建成功")
    log("=" * 46)
    log("  产物  : %s" % ZIP_PATH)
    if has_exe:
        log("  EXE   : %s" % exe_path)
    log("  大小  : %.2f MB（%d 个文件）" % (size_mb, count))
    log("  启动器: %s" % launcher)
    log("=" * 46)


if __name__ == "__main__":
    main()
