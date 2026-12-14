# -*- coding: utf-8 -*-
"""多盘回收站：盘符枚举、体积汇总与长路径删除。"""

import os

import pytest

from src.core.recycle import fixed_drives, recycle_bin_size_all
from src.core.trash import _path_exists, send_to_trash
from src.utils.fmt import long_path


def test_fixed_drives_returns_root_paths():
    drives = fixed_drives()
    assert drives
    for root in drives:
        assert len(root) == 3 and root.endswith(":\\")


def test_recycle_bin_size_all_is_int_or_none():
    size = recycle_bin_size_all()
    assert size is None or (isinstance(size, int) and size >= 0)


@pytest.mark.skipif(os.name != "nt", reason="回收站长路径测试仅在 Windows 有效")
def test_send_to_trash_supports_extended_long_path(tmp_path):
    """重复文件扫描返回的超长路径必须能回收，而不是误报不存在或代码 124。"""
    directory = tmp_path / "deep"
    for _ in range(18):
        directory /= "segment_123456"
    os.makedirs(long_path(str(directory)), exist_ok=True)
    path = str(directory / "duplicate.tmp")
    with open(long_path(path), "wb") as fh:
        fh.write(b"duplicate test")
    assert len(path) > 260
    assert _path_exists(path)

    extended = long_path(path)
    moved, failed = send_to_trash([extended])
    try:
        assert moved == [extended]
        assert failed == []
        assert not _path_exists(path)
    finally:
        if _path_exists(path):
            os.remove(long_path(path))
