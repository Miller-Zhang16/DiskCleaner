# -*- coding: utf-8 -*-
"""任务调度器的取消语义。

``cancel`` 只置位事件、不换世代号，因此任务仍会把带 ``cancelled`` 标记的
结果回报给界面（清理需要保留已完成部分）；下一次 ``submit`` 必须换新事件，
否则新任务会立刻被判为已取消。
"""

from src.utils.taskrunner import TaskRunner


class _FakeRoot:
    """TaskRunner 只用到 after / after_cancel，用假对象避免创建 Tk。"""

    def after(self, _ms, _fn):
        return "fake-id"

    def after_cancel(self, _id):
        pass


def _runner():
    runner = TaskRunner(_FakeRoot(), poll_ms=10)
    runner.register("clean", lambda kind, payload: None)
    return runner


def test_cancel_sets_event_without_bumping_generation():
    runner = _runner()
    try:
        gen_before = runner.current_gen("clean")
        runner.cancel("clean")
        gen, ev = runner._channels["clean"]
        assert ev.is_set() is True
        assert gen == gen_before
    finally:
        runner.stop()


def test_submit_after_cancel_uses_fresh_event():
    runner = _runner()
    try:
        runner.cancel("clean")
        runner.submit("clean", lambda gen, ev: None)
        gen, ev = runner._channels["clean"]
        assert ev.is_set() is False
        assert gen == runner.current_gen("clean")
    finally:
        runner.stop()


def test_reset_advances_generation_and_clears_event():
    runner = _runner()
    try:
        gen_before = runner.current_gen("clean")
        runner.reset("clean")
        assert runner.current_gen("clean") == gen_before + 1
        _, ev = runner._channels["clean"]
        assert ev.is_set() is False
    finally:
        runner.stop()


def test_cancel_unknown_channel_is_noop():
    runner = _runner()
    try:
        runner.cancel("missing")
    finally:
        runner.stop()
