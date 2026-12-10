"""
校验分流（claim_router）单测。

这里测的不是「分得准不准」——那是 `scripts/verify_routing.py` 用真实答案
对比 LLM 结论做的事。这里测的是**边界**：哪些必须去 LLM、哪些才可以快校。
分流判错的代价极不对称：错判成 LLM 只是慢 800ms，错判成快校是漏掉一个错答案，
所以断言都写成「必须去 LLM」的形式。
"""

from __future__ import annotations

import asyncio

import pytest

from src.claim_router import DEFAULT_MIN_COVERAGE, classify_claim, route

CTX = (
    "公司为全体正式员工提供带薪年假，入职满一年后享受五天年假。"
    "员工可申请远程办公，需部门负责人在系统中审批。"
    "差旅报销标准按照《差旅管理办法》执行，住宿费上限为每晚五百元。"
    "员工不得将客户资料带出办公场所。"
    "培训体系包含新员工入职培训与年度技能培训。"
)


def _route(claims, min_coverage=DEFAULT_MIN_COVERAGE):
    return route(claims, CTX, min_coverage=min_coverage)


# ---------------------------------------------------------------- 单条分类


def test_arabic_number_goes_to_llm():
    hit = classify_claim("年假为 5 天")
    assert hit["reasons"] == ["number"]
    assert hit["has_hard_fact"]


def test_chinese_number_with_unit_goes_to_llm():
    # 「三十天」这种写法 digit 正则抓不到，必须靠中文数量词 + 量词
    assert "number" in classify_claim("年假共三十天")["reasons"]


def test_chinese_number_without_unit_is_not_a_hard_fact():
    # 「统一」「一致」「万一」里也有中文数字，但它们不是可证伪的数量
    assert classify_claim("公司统一发放工牌")["reasons"] == []
    assert classify_claim("口径保持一致")["reasons"] == []


def test_quoted_title_and_latin_id_go_to_llm():
    assert "identifier" in classify_claim("报销依据《差旅管理办法》执行")["reasons"]
    assert "identifier" in classify_claim("流程由 CEO 审批")["reasons"]


def test_direction_words_go_to_llm():
    for text in (
        "员工不得将客户资料带出",
        "仅正式员工享受",
        "全体员工一律不得携带客户资料外出",
        "审批人是第一负责人",
    ):
        assert "direction" in classify_claim(text)["reasons"], text


def test_direction_words_do_not_fire_on_common_compounds():
    # 「成都」「平均」「非常」里的单字不是方向词。
    # 误伤的代价不是慢一点，而是分流永远不触发——门禁会看到 0% 而找不到原因。
    for text in ("成都分公司设置交付中心", "人均编制与平均薪酬另行核算", "客户非常认可该方案"):
        assert "direction" not in classify_claim(text)["reasons"], text


def test_plain_restatement_has_no_hard_fact():
    assert classify_claim("员工可申请远程办公")["reasons"] == []


# ---------------------------------------------------------------- 整段分流


def test_plain_restatement_takes_fast_route():
    d = _route(["员工可申请远程办公，需部门负责人审批"])
    assert d["route"] == "fast"
    assert d["reasons"] == []
    assert d["triggers"] == []
    assert d["coverage"][0] >= DEFAULT_MIN_COVERAGE


def test_deletion_style_restatement_still_passes():
    # LLM 压缩原文是最常见的重述方式：删词不该被拦
    d = _route(["员工可申请远程办公，需部门负责人审批"])
    assert d["route"] == "fast"
    d2 = _route(["培训体系包含入职培训与技能培训"])
    assert d2["route"] == "fast", d2


def test_one_hard_fact_sends_whole_answer_to_llm():
    # 关键行为：不做「一半规则一半 LLM」的混合打分。
    # 只要有一段带数字，整段都进 NLI，保证 faithfulness 是同一把尺子量的。
    d = _route(
        [
            "员工可申请远程办公",
            "年假为 5 天",
            "培训体系包含入职培训与技能培训",
        ]
    )
    assert d["route"] == "llm"
    assert d["reasons"] == ["number"]
    assert [t["i"] for t in d["triggers"]] == [2]


def test_unseen_proper_noun_drops_coverage():
    # 没人做 NER，但专名只要原文里没有，覆盖率必然掉下来
    d = _route(["员工可申请远程办公，需陈志远审批"])
    assert d["route"] == "llm"
    assert "low_coverage" in d["reasons"]
    # 必须指出是哪个片段原文里没有，否则线上无从判断是「专名」还是「分词噪声」
    assert d["triggers"][0]["missing"], d


def test_direction_asymmetry_blocks_fast_route():
    # 断言 "可以带出"、原文 "不得带出"：覆盖率 100%，结论正好相反。
    # 这是规则快校唯一能主动发现的「抄反了」，必须拦住。
    # 用「可将」而不是「可以」：后者会多出一个原文没有的词，
    # 那样就被 low_coverage 先拦住了，测不到不对称这一条
    d = _route(["员工可将客户资料带出办公场所"])
    assert d["route"] == "llm"
    assert any(r.startswith("direction_asymmetry") for r in d["reasons"])


def test_claim_with_its_own_direction_is_not_asymmetry():
    # 断言自己带方向词 → 交给 LLM 判方向对不对，不给 asymmetry 记一笔，
    # 否则统计上分不清「抄反了」和「本来就带否定」
    d = _route(["员工不得将客户资料带出办公场所"])
    assert d["route"] == "llm"
    assert d["reasons"] == ["direction"]


def test_appended_wording_is_deliberately_escalated():
    # 在原文后面加一句「通过后方可执行」，覆盖率就从 1.0 掉到 0.74 → 送 LLM。
    # 这看起来"过于保守"，但同一个门槛也是拦住「6 个词换掉 1 个人名」(0.71) 的东西。
    # 两者在字面上无法区分，所以宁可多调一次 LLM——本模块的取舍写在 docstring 里。
    d = _route(["员工可申请远程办公，需部门负责人在系统中审批通过后方可执行。"])
    assert d["route"] == "llm"
    assert "low_coverage" in d["reasons"]


def test_min_coverage_is_configurable():
    claim = "员工可申请远程办公，需本人发起"
    assert _route([claim], min_coverage=0.9)["route"] == "llm"
    assert _route([claim], min_coverage=0.5)["route"] == "fast"


def test_claim_of_less_than_two_chars_never_takes_fast_route():
    # 全是单字/虚词 → 没有可比的词 → 覆盖率 0 → 送 LLM。宁慢不错。
    d = _route(["好的"])
    assert d["route"] == "llm"
    assert "low_coverage" in d["reasons"]


@pytest.mark.parametrize("claims", [["员工可申请远程办公"], ["远程办公需要审批"]])
def test_coverage_is_reported_per_claim(claims):
    d = _route(claims)
    assert len(d["coverage"]) == len(claims)
    assert all(c is not None and 0.0 <= c <= 1.0 for c in d["coverage"])


def test_coverage_skipped_for_claims_with_hard_facts():
    # 带数字的断言反正要去 LLM，再报一个覆盖率只会让 details 更难读
    d = _route(["年假为 5 天"])
    assert d["route"] == "llm"
    assert d["coverage"] == [None]
    assert d["triggers"][0]["reasons"] == ["number"]


# ---------------------------------------------------------------- 与校验器集成

from src.grounding import GroundingChecker  # noqa: E402

CTX_CHUNK = [
    {
        "text": (
            "公司为全体正式员工提供带薪年假，入职满一年后享受五天年假。"
            "员工可申请远程办公，需部门负责人在系统中审批。"
            "员工不得将客户资料带出办公场所。"
        ),
        "source": "员工手册.md",
        "score": 0.9,
    }
]


# 注意：答案必须长于 20 字，否则会先被拒答规则拦掉（"答案过短且无实质内容"），
# 根本走不到分流这一步
ANSWER_PLAIN = "员工可申请远程办公，需部门负责人在系统中审批。"
ANSWER_NUMERIC = "入职满一年后享受五天带薪年假，年假共计 5 天，可分次使用。"


class Recorder:
    """记录 LLM 调用次数，并可注入固定返回或异常。"""

    def __init__(self, payload: str | None = None, raises: Exception | None = None):
        self.calls = 0
        self.payload = payload
        self.raises = raises

    async def __call__(self, messages, **kwargs):
        self.calls += 1
        if self.raises:
            raise self.raises
        return self.payload or '{"verdicts":[]}'


def _check(answer, checker):
    import asyncio

    return asyncio.run(checker.acheck(answer, CTX_CHUNK))


def test_checker_takes_fast_route_and_skips_llm():
    llm = Recorder()
    # 分流默认已改为关（与生产配置一致），这里要测快校就必须显式打开
    c = GroundingChecker(llm_call=llm, use_llm=True, routing_enabled=True)
    r = _check(ANSWER_PLAIN, c)

    assert r["method"] == "rule_fast"
    assert r["details"]["verification_route"] == "fast"
    assert r["details"]["llm_calls_saved"] == 1
    assert llm.calls == 0, "快校不许偷偷调 LLM"
    assert r["passed"] and r["faithfulness"] == 1.0


def test_checker_goes_to_llm_when_answer_has_numbers():
    llm = Recorder(
        '{"verdicts":[{"i":1,"v":"supported","cite":1,"why":"原文一致"}]}'
    )
    # 分流默认已改为关（与生产配置一致），这里要测快校就必须显式打开
    c = GroundingChecker(llm_call=llm, use_llm=True, routing_enabled=True)
    r = _check(ANSWER_NUMERIC, c)

    assert r["method"] == "llm_nli"
    assert r["details"]["verification_route"] == "llm"
    assert "number" in r["details"]["route_reasons"]
    assert llm.calls == 1


def test_routing_switch_off_restores_old_behaviour():
    llm = Recorder(
        '{"verdicts":[{"i":1,"v":"supported","cite":1,"why":"原文一致"}]}'
    )
    c = GroundingChecker(llm_call=llm, use_llm=True, routing_enabled=False)
    r = _check(ANSWER_PLAIN, c)

    assert r["method"] == "llm_nli", "关掉分流后必须回到全部走 NLI"
    assert llm.calls == 1


def test_llm_failure_after_routing_falls_back():
    llm = Recorder(raises=RuntimeError("upstream 502"))
    # 分流默认已改为关（与生产配置一致），这里要测快校就必须显式打开
    c = GroundingChecker(llm_call=llm, use_llm=True, routing_enabled=True)
    r = _check(ANSWER_NUMERIC, c)

    assert r["method"] == "rule_fallback"
    # 走到兜底就说明「本来要去 LLM」这个结论已经不成立，route 必须如实改写
    assert r["details"]["verification_route"] == "fallback"


def test_refusal_and_no_claim_paths_are_marked_skipped():
    c = GroundingChecker(llm_call=Recorder(), use_llm=True)
    refusal = _check("资料中未找到相关信息。", c)
    assert refusal["is_refusal"] and refusal["details"]["verification_route"] == "skipped"


def test_config_matches_module_default():
    """
    配置默认值必须与模块默认值一致。

    这一条是给「门禁测的和线上跑的不是一回事」立的桩：脚本直接调 route()
    吃模块默认值，线上经 settings 装配吃配置默认值，两边曾经差 0.2
    （0.8 vs 1.0），换到定性语料上就是两个触发率。
    """
    from src.claim_router import DEFAULT_MIN_COVERAGE
    from src.config import Settings

    assert (
        Settings.model_fields["verify_router_min_coverage"].default == DEFAULT_MIN_COVERAGE
    ), "config.verify_router_min_coverage 与 claim_router.DEFAULT_MIN_COVERAGE 不一致"


def test_routing_is_off_by_default():
    """
    分流必须默认关。

    命中分流走 `_rule_verify`，那条路只比数字与关键词重合，不跑引用对齐、
    不跑实体比对（ADR-052 / ADR-054）。默认开等于让「忘了传参」变成
    「静默降低校验强度」，方向必须是 fail-safe。
    """
    c = GroundingChecker(llm_call=lambda *a, **k: "", use_llm=True)

    assert c.routing_enabled is False
    # 生产配置也得是关的，否则这条测试只锁住了一半
    from src.config import Settings

    assert Settings.model_fields["verify_routing_enabled"].default is False


def test_fast_route_blocked_when_align_found_evidence_problem():
    """
    引用对齐判过「证据不成立」时，分流不许再用更弱的尺子判 supported。

    这是两条路径的交互缺陷：cite_align 判 entity_swap（赵敏→李四），
    align_failed 只写进 details、不阻断分流，route 因为 cov=0.931≥0.8 判 fast，
    `_rule_verify` 只看关键词重合，于是同一条错答案被判 1.0 且一次 LLM 都没调。
    实测过：修复前 method=rule_fast / faith=1.0，修复后 llm_nli / unsupported。
    """
    ctx = (
        "研发部负责人为李四，办公地点在北京总部，全面负责研发体系的日常管理与技术规划工作。"
        "运维部负责人为王五，办公地点在成都分公司，负责基础设施与线上稳定性。"
    )
    claim = "研发部负责人为赵敏，办公地点在北京总部，全面负责研发体系的日常管理与技术规划工作。[1]"
    llm = Recorder('{"verdicts":[{"claim":"x","verdict":"unsupported"}]}')
    c = GroundingChecker(
        llm_call=llm, use_llm=True, cite_align_enabled=True,
        entity_check_enabled=True, routing_enabled=True, min_coverage=0.8,
    )

    r = asyncio.run(c.acheck(claim, [{"text": ctx}]))

    assert r["method"] == "llm_nli", "分流吞掉了实体比对结论"
    assert r["details"]["route_reason"] == "cite_align_blocked"
    assert llm.calls == 1
    assert r["verdicts"][0]["verdict"] == "unsupported"


def test_fast_route_still_works_when_align_only_lacked_citation():
    """
    反过来：只是「没标引用」不该堵死分流。

    那类断言分流本来就会因为带数字/方向词去 LLM，或者真的是纯定性重述；
    拿它当阻断条件会让分流永不触发，等于开关形同虚设。
    """
    llm = Recorder()
    c = GroundingChecker(
        llm_call=llm, use_llm=True, cite_align_enabled=True,
        entity_check_enabled=True, routing_enabled=True, min_coverage=0.8,
    )

    # 无引用、无硬事实、与原文逐字重合 → cite_align 走 context tier 就能过，
    # 过不了时失败原因是 no_citation_with_hard_fact，不阻断分流
    r = asyncio.run(c.acheck("员工可申请远程办公，需部门负责人在系统中审批。", CTX_CHUNK))

    assert r["method"] in ("cite_align", "rule_fast"), r["method"]
    assert r["details"].get("route_reason") != "cite_align_blocked"
