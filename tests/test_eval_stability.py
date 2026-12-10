"""
评测稳定性口径（ADR-055）的单元测试。

重点不是「中位数算得对」，而是三条口径约定：
  1. 拒答/无断言（None）不参与统计，也不被当成 0
  2. verdict 只按位置对齐，长度不一致时按最短对齐，不制造假翻转
  3. 平票不猜
"""

from __future__ import annotations

import pytest

from src.eval_stability import median, majority_verdict, summarize_scores, verdict_stability


# ------------------------------------------------------------------ median

def test_median_odd_and_even():
    assert median([1.0, 0.5, 0.75]) == 0.75
    assert median([1.0, 0.75]) == 0.875
    assert median([]) is None


# ------------------------------------------------------------------ summarize

def test_refusal_runs_are_excluded_not_zeroed():
    """拒答记 None；整题都拒答时不能报 0 分。"""
    s = summarize_scores([None, None])
    assert s["n"] == 0 and s["median"] is None


def test_spread_catches_unreproducible_score():
    s = summarize_scores([1.0, 0.75, 1.0])
    assert s["n"] == 3
    assert s["median"] == 1.0
    assert s["min"] == 0.75 and s["max"] == 1.0
    assert s["spread"] == 0.25
    assert s["distinct"] == [0.75, 1.0]


def test_stable_score_has_zero_spread():
    s = summarize_scores([1.0, 1.0, 1.0])
    assert s["spread"] == 0.0 and s["distinct"] == [1.0]


# ------------------------------------------------------------------ 校验器稳定性

def test_single_run_has_no_flip_rate():
    s = verdict_stability([["supported"]])
    assert s["flip_rate"] is None


def test_same_verdicts_every_run_is_stable():
    s = verdict_stability([
        ["supported", "supported"],
        ["supported", "supported"],
        ["supported", "supported"],
    ])
    assert s["flip_rate"] == 0.0
    assert s["unstable"] == []


def test_one_position_flipping_is_reported():
    """ADR-053 实测的形状：第 4 条断言在 supported/unsupported 之间翻。"""
    s = verdict_stability([
        ["supported", "supported", "supported", "supported"],
        ["supported", "supported", "supported", "unsupported"],
        ["supported", "supported", "supported", "supported"],
        ["supported", "supported", "supported", "unsupported"],
    ])
    assert s["positions"] == 4
    assert s["unstable"] == [3]
    assert s["flip_rate"] == 0.25
    assert s["distribution"][3] == {"supported": 2, "unsupported": 2}


def test_ragged_runs_align_on_shortest(monkeypatch):
    """
    长度不一致（不该发生，但线上会出现）时按最短对齐。

    不对齐的话，第 3 条会被拿去和第 3 条之外的尾巴比，翻出一堆假翻转。
    """
    s = verdict_stability([["supported", "supported"], ["supported"]])
    assert s["positions"] == 1
    assert s["flip_rate"] == 0.0


# ------------------------------------------------------------------ 多数票

def test_majority_takes_winner():
    assert majority_verdict({"supported": 3, "unsupported": 1}) == "supported"


def test_majority_refuses_to_break_tie():
    assert majority_verdict({"supported": 2, "unsupported": 2}) is None
