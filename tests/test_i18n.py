# -*- coding: utf-8 -*-
"""语言包一致性：中英文键集合必须完全相同，且核心模块文案不残留中文。"""

from src.core import dism
from src.locales.en_US import MESSAGES as EN
from src.locales.zh_CN import MESSAGES as ZH
from src.utils.i18n import set_language


def _has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def test_locale_key_sets_are_identical():
    assert sorted(set(ZH) - set(EN)) == []
    assert sorted(set(EN) - set(ZH)) == []


def test_dism_messages_are_localized(monkeypatch):
    """英文界面下 DISM 返回的提示不应残留中文。"""
    monkeypatch.setattr(dism, "is_admin", lambda: False)
    set_language("en_US")
    try:
        ok, freed, msg = dism.cleanup_component_store()
    finally:
        set_language("zh_CN")
    assert ok is False
    assert freed == 0
    assert msg
    assert not _has_cjk(msg)


def test_missing_key_falls_back_to_key_name():
    from src.utils.i18n import tr

    set_language("en_US")
    try:
        assert tr("no.such.key") == "no.such.key"
    finally:
        set_language("zh_CN")
