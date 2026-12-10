"""
短答案的拒答判定与断言抽取。

为什么单独一组测试：旧实现有一条「≤20 字且无数字 → 拒答」的规则，把
「陈志远。」这种一问一答的正确答案判成拒答。代价是三层叠加的：

  1. faithfulness 记 None → 答案没被校验；
  2. 状态落 `refusal_exhausted` → 前端显示「知识库中未找到」，
     而答案是**对的**，用户看到的结论是反的；
  3. 触发一次无意义的重检索。

而短答案恰恰最容易出错：只换一个名字、一个数字，长答案里占 1/6 的分母，
短答案里就是 100%。所以它比长答案更需要过校验。

这里锁两件事：
  - 有内容就放行（交给 NLI / 引用对齐），没内容才判拒答；
  - 「有内容」的尺子在 `_detect_refusal` 和 `extract_claims_with_cites` 两处一致，
    否则会出现「不判拒答、又抽不出断言」——答案被静默丢掉，比判错更糟。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from src.grounding import GroundingChecker

CHUNKS = [
    {
        "text": "研发部负责人为陈志远，分管平台与数据两条线。",
        "source": "组织架构.md",
        "chunk_id": "c1",
        "score": 0.92,
    }
]


class Stub:
    """NLI 桩：记录调用次数与提示词，返回固定判定。"""

    def __init__(self, verdict: str = "supported", i: int = 1):
        self.calls = 0
        self.verdict = verdict
        self.index = i
        self.prompts: list[str] = []

    async def __call__(self, messages, **kwargs):
        self.calls += 1
        self.prompts.append(messages[-1]["content"])
        return json.dumps(
            {"verdicts": [{"i": self.index, "v": self.verdict, "cite": 1, "why": "桩"}]},
            ensure_ascii=False,
        )


def _refusal(answer: str) -> bool:
    return GroundingChecker(use_llm=False)._detect_refusal(answer)[0]


# ------------------------------------------------------------------ 拒答判定


@pytest.mark.parametrize(
    "answer",
    [
        "陈志远。",
        "陈志远",
        "2023 年。",
        "12.4%",
        "北京、上海。",
        "第三季度。",
        "是陈志远。",
        "运行良好。",
        # 事实性否定不是拒答：问「有几个分支机构」，答「没有」是有效答案
        "没有分支机构。",
        "祝您工作顺利，总经理是陈志远。",
        "感谢您，总经理是陈志远。",
    ],
)
def test_short_answer_with_content_is_not_refusal(answer):
    assert _refusal(answer) is False, f"{answer!r} 被判成拒答"


@pytest.mark.parametrize(
    "answer",
    [
        "好的。",
        "谢谢！",
        "收到",
        "以上。",
        "以上内容仅供参考。",
        "感谢您的关注与支持！",
        "感谢您的阅读，如有疑问请随时联系我。",
        "祝您工作顺利，生活愉快。",
        # 光秃秃的拒答必须仍然判拒答，否则它会变成一条断言送进 NLI 记 0 分，
        # 正是 ADR-024 要避免的「不会答被记成最差答案」
        "未找到。",
        "不知道。",
        "没有相关信息。",
        "资料中未找到相关信息。",
    ],
)
def test_short_answer_without_content_is_refusal(answer):
    assert _refusal(answer) is True, f"{answer!r} 未被判成拒答"


def test_short_fact_still_reaches_verification():
    """
    短答案不能被「抽不出断言」悄悄跳过。

    判拒答与抽断言用的是同一把尺子：这边放行了，那边就必须真的产出一条断言，
    否则 acheck 落到 NO_CLAIMS_EXTRACTED，faithfulness 记 None，
    等于答案既没被拒、也没被校验。
    """
    checker = GroundingChecker(use_llm=False)
    items = checker.extract_claims_with_cites("陈志远。")
    # 断言保留句末标点：分句是 lookbehind 切分，长答案的断言同样带句号
    assert [it["claim"] for it in items] == ["陈志远。"]


def test_multi_sentence_fragments_still_dropped():
    """
    8 字下限只对「整段就一句」的短答案豁免。

    多句答案里的碎片照样丢：它们是排版残留，不是独立事实。
    丢干净之后如实标 NO_CLAIMS_EXTRACTED（faithfulness=None），
    不假装校验过。
    """
    checker = GroundingChecker(use_llm=False)
    assert checker.extract_claims_with_cites("陈志远。总经理。") == []
    r = asyncio.run(checker.acheck("陈志远。总经理。", CHUNKS))
    assert r["is_refusal"] is False
    assert r["faithfulness"] is None
    assert r["details"]["flag"] == "NO_CLAIMS_EXTRACTED"


def test_pleasantry_is_refusal_not_zero_score():
    r = asyncio.run(GroundingChecker(use_llm=False).acheck("好的。", CHUNKS))
    assert r["is_refusal"] is True
    assert r["faithfulness"] is None
    assert r["faithfulness_applicable"] is False


# ------------------------------------------------- 短答案确实过了校验（端到端）


def test_short_answer_goes_through_nli():
    llm = Stub("supported")
    checker = GroundingChecker(llm_call=llm, use_llm=True)
    r = asyncio.run(checker.acheck("陈志远。", CHUNKS))

    assert llm.calls == 1, "短答案没有送进 NLI"
    assert r["claims"] == ["陈志远。"]
    assert r["method"] == "llm_nli"
    assert r["faithfulness"] == 1.0
    assert r["passed"] is True


def test_short_answer_contradiction_is_caught():
    """
    短答案的错误最贵：整段答案就一条断言，判错就是 0 分。

    这条桩模拟「问研发部负责人，答成赵敏」——旧实现里它被拒答规则拦下，
    根本没到 NLI；现在必须被判 contradicted。
    """
    llm = Stub("contradicted")
    checker = GroundingChecker(llm_call=llm, use_llm=True)
    r = asyncio.run(checker.acheck("赵敏。", CHUNKS))

    assert llm.calls == 1
    assert r["verdicts"][0]["verdict"] == "contradicted"
    assert r["faithfulness"] == 0.0
    assert r["passed"] is False
    assert r["hallucinations"][0]["claim"] == "赵敏。"


def test_short_answer_with_citation_aligns_without_llm():
    """
    带引用的短答案走引用对齐：一次 LLM 都不调，但结论仍然有依据
    （每个二元组都在被引片段里）。
    """
    llm = Stub("supported")
    checker = GroundingChecker(llm_call=llm, use_llm=True, cite_align_enabled=True)
    r = asyncio.run(checker.acheck("陈志远[1]。", CHUNKS))

    assert llm.calls == 0, "引用对齐本应省掉 NLI"
    assert r["method"] == "cite_align"
    assert r["faithfulness"] == 1.0
    assert r["details"]["align"][0]["cites"] == [1]


def test_short_answer_with_wrong_name_falls_back_to_nli():
    """
    换名的短答案不能靠覆盖率蒙过去：二元组全在别处出现过也可能蒙对，
    所以宁可不省这次 LLM。
    """
    llm = Stub("unsupported")
    checker = GroundingChecker(llm_call=llm, use_llm=True, cite_align_enabled=True)
    r = asyncio.run(checker.acheck("赵敏[1]。", CHUNKS))

    # 走没走 cite_align 都行，但结论必须是「不支持」，不能因为短而放过
    assert r["faithfulness"] is not None
    assert r["faithfulness"] < 1.0
    assert r["passed"] is False
