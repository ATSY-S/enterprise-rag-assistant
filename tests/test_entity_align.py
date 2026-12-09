"""
实体级比对（ADR-054）的单元测试。

这个模块补的是覆盖率的几何弱点：断言越长，换掉一个两字名词的占比越小。
所以测试的重点不是「能不能抽出实体」，而是：

1. 长句里换了人名 / 部门 / 城市，**必须**回 NLI（覆盖率拦不住的那批）；
2. 正常改写（换语序、加连接词、压缩原文）**不能**被误伤——
   误报会把引用对齐的触发率打到 0，等于白做。
"""

from __future__ import annotations

import pytest

from src.cite_align import align_claim
from src.entity_align import (
    build_alias_map,
    extract_entities,
    missing_entities,
    slot_swaps,
)

# 与真实语料同构：一句长断言 + 一句表格 / 列表
CHUNKS = [
    "研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层。"
    "运维部负责人为王五，编制 18 人，办公地点在北京总部 6 层。"
    "研发部与运维部为两个独立部门，负责人不同，请勿混淆。",
    "公司总部设在北京，截至 2024 年末，公司在全国共设有 5 个分支机构（含总部）："
    "北京（总部）、上海（分公司）、深圳（分公司）、成都（分公司）、武汉（办事处）。",
    "| 平台组 | 8 人 | 算法组 | 7 人 | 数据组 | 6 人 | 前端组 | 4 人 |",
]
CONTEXT = "\n".join(CHUNKS)


# ------------------------------------------------------------------ 抽取


@pytest.mark.parametrize(
    "text,expected",
    [
        ("研发部负责人为李四。", ["研发部"]),
        ("办公地点在北京总部 5 层。", ["北京总部"]),
        ("成都研发分中心隶属研发部管理。", ["成都研发分中心", "研发部"]),
        ("公司在上海、深圳设有分公司。", []),  # 无前缀的「分公司」是泛称
        ("| 平台组 | 8 人 | 算法组 | 7 人 |", ["平台组", "算法组"]),
        ("公司在北京总部建有企业级智能计算实验室。", ["北京总部", "企业级智能计算实验室"]),
        ("星图知识库平台 V3.2 于 2024 年 9 月发布。", ["星图知识库平台"]),
    ],
)
def test_extract_entities(text, expected):
    assert extract_entities(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "公司共设 9 个一级部门。",  # 「部门」不是机构收尾
        "该部门负责人由公司任命。",  # 泛称
        "部分员工可在内部平台申请。",  # 「部」在词内
        "全部流程由干部审批。",
    ],
)
def test_generic_words_are_not_entities(text):
    assert extract_entities(text) == []


# ------------------------------------------------------------------ 缺失检测


def test_department_change_is_missing():
    span = "研发部负责人为李四，编制 25 人。"
    assert missing_entities("测试部负责人为李四", span) == ["测试部"]


def test_city_change_is_missing():
    span = "公司在上海分公司设有办事处。"
    assert missing_entities("公司在杭州分公司设有办事处。", span) == ["杭州分公司"]


def test_bare_city_is_left_to_slot_swap():
    """
    光秃秃的城市名（「设在北京」）没有后缀，规则抽不出来——这是设计边界。
    它由 `slot_swaps` 兜住，不是由 `missing_entities`。
    """
    span = "公司总部设在北京。"
    claim = "公司总部设在杭州。"
    assert missing_entities(claim, span) == []
    assert slot_swaps(claim, span, full_span=span) == [{"claim": "杭州", "span": "北京"}]


def test_correct_entity_passes():
    span = "公司总部设在北京。"
    assert missing_entities("公司总部设在北京。", span) == []


def test_alias_widens_the_match():
    """「财务部」与「财务管理部」是同一个部门，别名表要让这种情况过。"""
    span = "财务管理部编制 13 人，负责人为孙丽。"
    alias = build_alias_map([["财务管理部", "财务部"]])
    # 不加别名 → 「财务部」不是「财务管理部」的子串，会被判缺失
    assert missing_entities("财务部负责人为孙丽", span) == ["财务部"]
    # 加了别名 → 放宽为命中
    assert missing_entities("财务部负责人为孙丽", span, alias) == []


def test_alias_only_widens_never_narrows():
    """别名表是「或」关系：加别名不能把一条本来能过的断言变成不过。"""
    span = "人力资源部编制 11 人。"
    alias = build_alias_map([["人力资源部", "人力部"]])
    assert missing_entities("人力资源部编制 11 人", span, alias) == []
    assert missing_entities("人力资源部编制 11 人", span) == []


# ------------------------------------------------------------------ 槽位差分


def test_slot_swap_catches_person_change():
    claim = "研发部负责人为赵敏，编制 25 人，办公地点在北京总部 5 层。"
    sent = "研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层。"
    swaps = slot_swaps(claim, sent, full_span=sent)
    assert swaps == [{"claim": "赵敏", "span": "李四"}]


def test_slot_swap_ignores_reordering():
    """
    语序调整会造出 `负责` 对 `负责人为` 这种 replace 块。
    那个词原文里明明有，不该判成换名——靠「块在整条片段里出现过就豁免」。
    """
    claim = "研发部由李四负责，编制 25 人。"
    sent = "研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层。"
    assert slot_swaps(claim, sent, full_span=CHUNKS[0]) == []


def test_slot_swap_ignores_connective_insertion():
    """答案把表格口述成句子时会插入连接词，那不是替换。"""
    claim = "该项目的合同金额为 860 万元。"
    sent = "合同金额：860.00 万元。"
    assert slot_swaps(claim, sent, full_span=sent) == []


def test_slot_swap_ignores_short_abbreviation():
    """「营收」→「营业收入」这种简称展开只差 1 个实字，不该报。"""
    claim = "公司营收为 12000 万元。"
    sent = "公司营业收入为 12000 万元。"
    assert slot_swaps(claim, sent, full_span=sent) == []


# ------------------------------------------------------------------ 接到引用对齐上


def _align(claim, cites=(1,)):
    return align_claim(claim, list(cites), CHUNKS, CONTEXT)


def test_long_claim_with_swapped_person_is_rejected():
    """
    这条是 ADR-054 的存在理由：27 个二元组里只错 2 个，覆盖率 0.926，
    数字（25 / 5）全对——旧判据会放过，实体比对必须拦住。
    """
    claim = "研发部负责人为赵敏，编制 25 人，办公地点在北京总部 5 层。"
    r = _align(claim)
    assert r["ok"] is False
    assert r["reason"] == "entity_swap"
    assert r["missing"] == ["赵敏→李四"]


def test_long_claim_with_swapped_department_is_rejected():
    claim = "测试部负责人为李四，编制 25 人，办公地点在北京总部 5 层。"
    r = _align(claim)
    assert r["ok"] is False
    assert r["reason"] == "entity_not_in_span"
    assert "测试部" in r["missing"]


def test_long_claim_with_swapped_city_is_rejected():
    claim = "研发部负责人为李四，编制 25 人，办公地点在杭州总部 5 层。"
    r = _align(claim)
    assert r["ok"] is False
    assert r["reason"] in ("entity_not_in_span", "entity_swap")


def test_correct_long_claim_still_passes():
    claim = "研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层。"
    r = _align(claim)
    assert r["ok"] is True, r
    assert r["tier"] == "cite"


def test_verbal_rewrite_still_passes():
    """换说法不是换事实：这条必须过，否则误报会把触发率打到 0。"""
    claim = "研发部负责人是李四，编制 25 人，办公地点在北京总部 5 层。"
    r = _align(claim)
    assert r["ok"] is True, r


def test_table_dictation_still_passes():
    """表格被口述成句子：标点全变了，但顺序和数字都在原文里。"""
    claim = "平台组 8 人，算法组 7 人，数据组 6 人，前端组 4 人。"
    r = align_claim(claim, [3], CHUNKS, CONTEXT)
    assert r["ok"] is True, r


def test_entity_check_can_be_disabled():
    """开关关掉要精确回到 ADR-052 的行为（只有覆盖率 + 数字 + 方向）。"""
    claim = "研发部负责人为赵敏，编制 25 人，办公地点在北京总部 5 层。"
    r = align_claim(claim, [1], CHUNKS, CONTEXT, entity_check=False)
    assert r["ok"] is True  # 旧判据确实放过它
