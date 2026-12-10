"""
引用 span 对齐（ADR-052）的单元测试。

重点不是「能不能对齐」，而是**该拦的有没有拦住**：
改了数字、换了指标、抄丢了否定、没标注来源还带硬事实——这四类必须回 NLI。
"""

from __future__ import annotations

import asyncio

import pytest

from src.cite_align import (
    DEFAULT_MIN_COVERAGE,
    align_claim,
    citations_of,
    route,
    strip_citations,
)
from src.grounding import GroundingChecker

# 两条片段：编号与生成时看到的上下文一致（[1] / [2]）
CHUNKS = [
    "# 星辰科技 2024 年度经营情况说明\n"
    "公司 2024 年度营业收入为 12.4 亿元，同比增长 18.6%。\n"
    "公司 2024 年度净利润为 1.2 亿元，同比增长 9.1%。\n"
    "员工可申请远程办公，需部门负责人在系统中审批。\n"
    "员工不得将客户资料带出办公场所。",
    "# 星辰科技 组织架构与分支机构设置\n"
    "公司在全国共设有 5 个分支机构（含总部）：\n"
    "北京（总部）、上海（分公司）、深圳（分公司）、成都（分公司）、武汉（办事处）。\n"
    "西安、杭州仅有常驻销售代表 1 至 2 人，不设办公场所，不计入分支机构数量。",
]
CONTEXT = "\n".join(CHUNKS)


def _align(claim, cites, min_coverage=DEFAULT_MIN_COVERAGE):
    return align_claim(claim, cites, CHUNKS, CONTEXT, min_coverage)


# ------------------------------------------------------------------ 引用解析


@pytest.mark.parametrize(
    "text,expected",
    [
        ("营收 12.4 亿元[1]", [1]),
        ("营收[1][3]", [1, 3]),
        ("营收[1,3]", [1, 3]),
        ("营收[1，3]", [1, 3]),
        ("营收[12]", [12]),
        ("营收[1]与利润[1]", [1]),
        ("没有标注", []),
    ],
)
def test_citations_of(text, expected):
    assert citations_of(text) == expected


def test_strip_citations_leaves_text_intact():
    assert strip_citations("营收 12.4 亿元[1][3]。") == "营收 12.4 亿元。"


# ------------------------------------------------------------------ 断言切分


def test_claims_keep_their_citations():
    checker = GroundingChecker(llm_call=None, use_llm=False)
    items = checker.extract_claims_with_cites(
        "公司 2024 年度营业收入为 12.4 亿元，同比增长 18.6%[1]。"
        "净利润为 1.2 亿元[2]。"
    )
    assert [it["cites"] for it in items] == [[1], [2]]
    assert "[" not in items[0]["claim"]


def test_orphan_citation_line_belongs_to_previous_claim():
    # 模型偶尔把 [1] 单独放一行（列表排版），它属于上面那条断言
    checker = GroundingChecker(llm_call=None, use_llm=False)
    items = checker.extract_claims_with_cites(
        "- 研发部下设 4 个技术组，各设技术主管 1 名\n[2]\n- 运维部下设 3 个组"
    )
    assert items[0]["cites"] == [2]


def test_extract_claims_is_still_the_same_list():
    # 旧接口不能因为改造而变化：评测与报告都按它算分母
    checker = GroundingChecker(llm_call=None, use_llm=False)
    answer = "公司 2024 年度营业收入为 12.4 亿元，同比增长 18.6%[1]。净利润为 1.2 亿元[2]。"
    assert checker.extract_claims(answer) == [
        it["claim"] for it in checker.extract_claims_with_cites(answer)
    ]


# ------------------------------------------------------------------ 该通过的


def test_verbatim_restatement_aligns():
    r = _align("公司 2024 年度营业收入为 12.4 亿元，同比增长 18.6%。", [1])
    assert r["ok"] and r["tier"] == "cite"
    assert r["coverage"] >= 0.9
    assert r["cites"] == [1]


def test_enumerated_compression_aligns():
    # 「一句话 + 一张表」被压成「A：x、y、z」是正常改写，
    # 不能因为分隔符处没有相邻二元组就判不合格（这是实测踩到的坑）
    r = _align("公司共设有 5 个分支机构（含总部）：北京、上海、深圳、成都、武汉。", [2])
    assert r["ok"], r["reason"]
    assert r["coverage"] >= 0.9


def test_line_wrapped_sentence_is_not_split():
    # 原文在「不设办公场所，\n不计入分支机构数量」处折行；
    # 按换行切句会把它变成两句，覆盖率掉到 0.7 被误判
    r = _align("西安、杭州仅有常驻销售代表 1 至 2 人，不设办公场所，不计入分支机构数量。", [2])
    assert r["ok"], r["reason"]


def test_multi_citation_union():
    r = _align("公司 2024 年度营业收入为 12.4 亿元；公司在全国共设有 5 个分支机构。", [1, 2])
    assert r["ok"], r["reason"]


# ------------------------------------------------------------------ 该拦住的


def test_changed_number_does_not_align():
    r = _align("公司在全国共设有 6 个分支机构（含总部）。", [2])
    assert not r["ok"]


def test_number_absent_from_cited_chunk_does_not_align():
    # 12.4 在 [1] 里，[2] 里没有 → 引错了来源，必须回 NLI
    r = _align("公司 2024 年度营业收入为 12.4 亿元，同比增长 18.6%。", [2])
    assert not r["ok"]
    assert r["reason"] in ("number_not_in_span", "low_coverage")


def test_metric_swap_does_not_align():
    # 净利润 500 亿 vs 营收 500 亿：数字相同、指标不同，二元组会把「收5」掐掉
    chunks = ["公司 2024 年度净利润 500 亿元。"]
    r = align_claim("公司 2024 年度营收 500 亿元。", [1], chunks, chunks[0])
    assert not r["ok"]


def test_lost_negation_does_not_align():
    # 断言漏掉「不得」，覆盖率仍然很高——规则层唯一能主动发现「抄反了」的地方
    r = _align("员工可将客户资料带出办公场所。", [1])
    assert not r["ok"]
    assert r["reason"].startswith("direction_asymmetry")


def test_missing_citation_with_hard_fact_does_not_align():
    r = _align("公司 2024 年度营业收入为 12.4 亿元，同比增长 18.6%。", [])
    assert not r["ok"]
    assert r["reason"] == "no_citation_with_hard_fact"


def test_invalid_citation_index_is_treated_as_missing():
    r = _align("公司 2024 年度营业收入为 12.4 亿元。", [9])
    assert not r["ok"]
    assert r["reason"] == "no_citation_with_hard_fact"


def test_qualitative_claim_without_citation_falls_back_to_context():
    r = _align("员工可申请远程办公，需部门负责人在系统中审批。", [])
    assert r["ok"] and r["tier"] == "context"


def test_paraphrased_claim_without_citation_goes_to_nli():
    # 没有指针又改了措辞（「可申请」→「申请」、「需」→「需要」）：
    # 覆盖率 0.75，够不上 0.9。这一档必须保守——它没有任何证据定位
    r = _align("员工申请远程办公需要部门负责人审批。", [])
    assert not r["ok"]


# ------------------------------------------------------------------ 门槛

def test_metric_swap_stays_below_default_threshold():
    # 「营收 500 亿」对「净利润 500 亿」：数字一样、指标不同。
    # 这一条不能靠句子级规则，只能靠内容二元组（「收5」不存在）
    chunks = ["公司 2024 年度净利润 500 亿元，营收 480 亿元。"]
    r = align_claim("公司 2024 年度营收 500 亿元。", [1], chunks, chunks[0])
    assert not r["ok"], r["coverage"]


def test_changed_number_is_blocked_by_number_gate_not_coverage():
    # 覆盖率可能只掉一点点，真正拦住它的是「数字必须出现在引用片段里」
    r = _align("公司在全国共设有 6 个分支机构（含总部）。", [2])
    assert not r["ok"]
    assert r["reason"] in ("number_not_in_span", "low_coverage")


def test_table_row_number_binding_passes():
    """
    表格排版：标题行与「合同金额」行是两行，名词和数字之间夹着列名。

    抹平后「知识库215.00」永远连不起来，第一版判 `number_not_in_span`，
    把一条正确答案打回 NLI（那条路 33% 会翻成 unsupported，见 ADR-053）。
    """
    span = (
        "### 2.3 某大型制造集团设备运维知识库\n"
        "- 合同金额：215.00 万元\n"
        "- 签约时间：2023 年 11 月\n"
    )
    chunks = [CHUNKS[0], span]
    r = align_claim("知识库：215.00 万元", [2], chunks, span)
    assert r["ok"], r
    assert r["tier"] == "cite"


# ------------------------------------------------------------------ 与校验器集成


class Recorder:
    def __init__(self):
        self.calls = 0

    async def __call__(self, messages, **kwargs):
        self.calls += 1
        return '{"verdicts":[{"i":1,"v":"supported","cite":1,"why":"一致"}]}'


ANSWER_OK = (
    "公司在全国共设有 5 个分支机构（含总部）：北京、上海、深圳、成都、武汉[2]。"
    "西安、杭州仅有常驻销售代表 1 至 2 人，不设办公场所，不计入分支机构数量[2]。"
)


def _check(answer, checker):
    chunks = [
        {"text": CHUNKS[0], "source": "经营情况.md"},
        {"text": CHUNKS[1], "source": "组织架构.md"},
    ]
    return asyncio.run(checker.acheck(answer, chunks))


def test_checker_uses_cite_align_and_skips_llm():
    llm = Recorder()
    c = GroundingChecker(llm_call=llm, use_llm=True, cite_align_enabled=True)
    r = _check(ANSWER_OK, c)

    assert r["method"] == "cite_align"
    assert r["details"]["verification_route"] == "cite_align"
    assert r["details"]["llm_calls_saved"] == 1
    assert llm.calls == 0, "引用对齐不许偷偷调 LLM"
    assert r["faithfulness"] == 1.0
    # 每条断言都要留下「凭什么判 supported」：只有 1.0 没有证据的分数没法复核
    assert all(item["cites"] == [2] for item in r["details"]["align"])
    assert all(item["evidence"] for item in r["details"]["align"])


def test_checker_falls_back_to_nli_when_any_claim_fails():
    llm = Recorder()
    c = GroundingChecker(llm_call=llm, use_llm=True, cite_align_enabled=True)
    bad = "公司在全国共设有 6 个分支机构（含总部）[2]。"
    r = _check(bad, c)

    assert r["method"] == "llm_nli"
    assert llm.calls == 1
    assert r["details"]["align_failed"], "回 NLI 要说明是哪条断言、为什么"


def test_switch_off_restores_nli():
    llm = Recorder()
    c = GroundingChecker(llm_call=llm, use_llm=True, cite_align_enabled=False)
    r = _check(ANSWER_OK, c)
    assert r["method"] == "llm_nli"
    assert llm.calls == 1


def test_per_query_override_beats_config():
    llm = Recorder()
    c = GroundingChecker(llm_call=llm, use_llm=True, cite_align_enabled=False)
    chunks = [
        {"text": CHUNKS[0], "source": "经营情况.md"},
        {"text": CHUNKS[1], "source": "组织架构.md"},
    ]
    r = asyncio.run(c.acheck(ANSWER_OK, chunks, cite_align=True))
    assert r["method"] == "cite_align"
    assert llm.calls == 0


def test_route_reports_failed_claims():
    items = GroundingChecker(llm_call=None, use_llm=False).extract_claims_with_cites(
        "公司在全国共设有 6 个分支机构（含总部）[2]。"
    )
    d = route(items, CHUNKS, CONTEXT)
    assert d["route"] == "llm"
    assert d["failed"] and d["failed"][0]["reason"]


# ---------------------------------------------------------------- 无引用分支的实体检查

_ENT_CTX = (
    "研发部负责人为李四，办公地点在北京总部，全面负责研发体系的日常管理与技术规划工作。"
    "运维部负责人为王五，办公地点在成都分公司，负责基础设施与线上稳定性。"
)


def test_no_citation_still_checks_entities():
    """
    无引用的定性答案也要查主语。

    覆盖率对「长句换一个名字」不敏感：28 个二元组错 2 个仍是 0.93，
    单靠 low_coverage 这条判据，「李四→赵敏」会被判成 supported。
    """
    r = align_claim(
        "研发部负责人为赵敏，办公地点在北京总部，全面负责研发体系的日常管理与技术规划工作。",
        [], [_ENT_CTX], _ENT_CTX,
    )

    assert not r["ok"]
    assert r["reason"] == "entity_swap"
    assert "赵敏→李四" in r["missing"]


def test_no_citation_city_swap_is_entity_not_in_span():
    r = align_claim(
        "研发部负责人为李四，办公地点在上海总部，全面负责研发体系的日常管理与技术规划工作。",
        [], [_ENT_CTX], _ENT_CTX,
    )

    assert not r["ok"]
    assert r["reason"] == "entity_not_in_span"


def test_no_citation_rewrite_is_not_punished():
    """换说法、调语序不是换事实，这类必须放行，否则误报会把命中率打到 0。"""
    r = align_claim(
        "研发部由李四负责，办公地点在北京总部，负责研发体系管理与技术规划。",
        [], [_ENT_CTX], _ENT_CTX,
    )

    assert r["ok"] is True, r


# ---------------------------------------------------------------- 块头污染

def test_block_header_does_not_become_negation():
    """
    `format_context` 拼的 `[n] 来源：未知来源` 里的「未」不是否定词。

    切段按逗号走，会把「未知来源\\n员工可申请…」并成一段，方向检测读到「未」
    就判 direction_asymmetry，一条完全正确的断言被白白打回 NLI。
    """
    ctx = "[1] 来源：未知来源\n" + CHUNKS[0]
    r = align_claim("员工可申请远程办公，需部门负责人在系统中审批。", [1], CHUNKS, ctx)

    assert r["ok"] is True, r


def test_strip_block_headers_removes_index_and_source():
    from src.cite_align import strip_block_headers

    got = strip_block_headers(
        "[1] 来源：2024年报.md\n公司营业收入 12 亿元。\n[2] 来源：未知来源\n员工 350 人。"
    )

    assert "来源" not in got
    assert "2024年报.md" not in got
    assert "公司营业收入 12 亿元。" in got
    assert "员工 350 人。" in got
