"""
评测稳定性口径：重复运行的分数怎么合成、翻转率怎么报（ADR-055）

## 为什么需要

`faithfulness = 得分和 / claim 数`，而 claim 数由答案文本决定；生成 `temperature=0.2`，
同一个问题每次的答案都不一样，分母就从 2 摆到 6。同时 NLI 自己也不确定——
固定 `(answer, chunks)` 重复校验 12 次，同一条完全正确的断言有 4 次被判 unsupported
（ADR-053 复验）。

两个不确定性叠加之后，"跑一次得到 1.0" 不能当结论。这里只放两个纯函数，
让评测脚本按统一口径报数：

1. `summarize_scores`：同一个问题重复 N 次 → 中位数 / 极差 / 分母变化。
   报中位数而不是平均值：分母只有 3~6，一题从 1.0 掉到 0.75 就能把均值拖歪，
   而中位数在奇数次重复下就是"最常见的那次分数"，读起来不会骗人。
2. `verdict_stability`：固定输入重复 M 次 → 每个位置的 verdict 分布与翻转率。
   这是**校验器自身**的不确定性，与分母无关，必须单独报。

两个函数都不做 I/O、不依赖模型，跑不出不确定性的地方就别用它。
"""

from __future__ import annotations

from typing import Iterable, Sequence


def median(values: Iterable[float]) -> float | None:
    """中位数；空序列返回 None（拒答/无断言不参与统计，不是 0）。"""
    xs = sorted(float(v) for v in values if v is not None)
    if not xs:
        return None
    n = len(xs)
    mid = n // 2
    if n % 2:
        return round(xs[mid], 4)
    return round((xs[mid - 1] + xs[mid]) / 2, 4)


def summarize_scores(values: Sequence[float | None]) -> dict:
    """
    重复运行的分数摘要。

    n=0 时 median/min/max 都是 None——拒答题本来就没有分，
    记 0 会让"宁可拒答也不编"的正确行为在报告里变成最差答案（ADR-024）。
    """
    xs = [float(v) for v in values if v is not None]
    if not xs:
        return {"n": 0, "median": None, "min": None, "max": None,
                "spread": None, "distinct": []}
    return {
        "n": len(xs),
        "median": median(xs),
        "min": round(min(xs), 4),
        "max": round(max(xs), 4),
        # 极差 = 同一题在不同运行里的最大分差，0 表示这题的分可复现
        "spread": round(max(xs) - min(xs), 4),
        "distinct": sorted({round(x, 4) for x in xs}),
    }


def verdict_stability(runs: Sequence[Sequence[str]]) -> dict:
    """
    固定 `(answer, chunks)` 重复校验 M 次，量校验器自己翻不翻。

    只按**位置**对齐（同一份输入，claim 切分是确定的，位置就是同一条断言），
    不按内容对齐——按内容对齐会把"切分变了"混进来，那是分母问题，不是校验器问题。

    不同次数的 verdict 列表理论上一一对应（输入固定），
    万一长度不同（不该发生）按最短长度对齐，多出来的位置不计入，避免拿错位当翻转。
    """
    runs = [list(r) for r in runs if r]
    if len(runs) < 2:
        return {"runs": len(runs), "claims": len(runs[0]) if runs else 0,
                "positions": 0, "unstable": [], "flip_rate": None, "distribution": {}}

    k = min(len(r) for r in runs)
    distribution: dict[int, dict[str, int]] = {}
    unstable: list[int] = []
    for i in range(k):
        tally: dict[str, int] = {}
        for r in runs:
            tally[r[i]] = tally.get(r[i], 0) + 1
        distribution[i] = tally
        if len(tally) > 1:
            unstable.append(i)

    return {
        "runs": len(runs),
        "claims": k,
        "positions": k,
        "unstable": unstable,
        "flip_rate": round(len(unstable) / k, 4) if k else None,
        "distribution": distribution,
    }


def majority_verdict(tally: dict[str, int]) -> str | None:
    """
    一个位置的多数票。

    平票时返回 None（不猜）：平票意味着两次重复正好对半，
    取哪边都会让报告看起来比实际更确定。
    """
    if not tally:
        return None
    ranked = sorted(tally.items(), key=lambda kv: kv[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]
