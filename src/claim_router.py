"""
校验分流（Verification Routing）：哪些答案可以不调 LLM 校验

## 为什么需要

`ADR-048` 之后一次问答的耗时结构是：检索 21ms + 生成 ~760ms + 校验 ~800ms。
校验占了 35%，而它调 LLM 只做一件事——判断每句断言是否被原文支持。

但对**一类答案**这件事可以不花这 800ms：答案如果只是把原文换个说法重述，
字面覆盖率就能说明问题，不需要语义模型。

## 为什么是「整段跳过」而不是「逐条跳过」

直觉方案是「含数字/专名的断言走 LLM，其余走规则」——但那行不通：

  1. 校验是一次批处理调用。把 4 条断言减到 2 条，延迟几乎不变
     （800ms 里绝大部分是首字延迟，不是 token 计算），省不出时间；
  2. 更糟的是它把 faithfulness 变成两把尺子量出来的数：同一份报告里
     一半断言的 1.0 来自关键词重合、一半来自 NLI，这份分数跨题跨版本就不可比了
     （与 ADR-050「不许把指标做漂亮」同一个原则）。

所以分流只有两种结果：**整段走 LLM**，或者**整段走规则快校**。

## 什么算「可以走规则」

任一条命中就去 LLM：

| 触发器 | 为什么规则看不住 |
|---|---|
| 数字 / 数量词（阿拉伯数字、三十天、5%） | 规则的强项恰恰是它的死穴：数字对得上不代表指标对得上（"营收 500 亿" vs "净利润 500 亿"）。只要出现数字，就交给 NLI |
| 方向词（否定/比较/排他：不、未、仅、最、超过） | 关键词重合看不出方向。"提供远程办公" 与 "不提供远程办公" 覆盖率一样高 |
| 引号内容 / 英文缩写（`《…》`、`CEO`、`ISO9001`） | 这些是标识符，错一个字符就是另一个东西 |
| 覆盖率不足（默认 0.8，按字符二元组算） | 这条兜住了专名：断言里出现原文没有的人名/机构名，覆盖率必然掉下来。**不需要 NER 也能发现「没见过的片段」**。「员工…需陈志远审批」对原文的覆盖率只有 0.71，而正常重述在 0.9 以上 |
| 方向不对称 | 断言本身没有否定词，但它最像的那句原文里有——说明答案把否定抄丢了。这是规则层唯一能主动发现「抄反了」的手段 |

只留下「可逐字比对的重述」：没有数字、没有方向、每个二元组都在原文里、
且原文对应句子没有相反的措辞。这类答案规则层判 supported 是有依据的，
不是把没校验说成校验过。

## 两个实现上的取舍

**覆盖率按字符二元组算，不按分词算。** 一开始用的是 jieba 分词覆盖率，两个问题：
jieba 会把「年假为天」切成「年 / 假为 / 天」，凭空造出一个原文根本不存在的词，
把正常答案的覆盖率打到 0；更根本的是 jieba 在本项目里是**可选依赖**
（`chunking.tokenize` 有二元组降级），同一个答案在不同环境会得到不同判定——
分流这种「决定要不要校验」的逻辑不能依赖它。字符二元组是纯函数，跨环境一致。

**带硬事实的断言不再算覆盖率。** 它反正要去 LLM，再算覆盖率只会让
`details` 里堆一堆无意义的 `low_coverage`，排查时反而看不清主因。

## 边界

分流**只影响「用哪把尺子量」，不影响「有没有校验」**。
`method` 会如实写成 `rule_fast`，`details.verification_route` 也会记录，
评测报告与前端底栏都据此区分——不允许规则快校的答案在界面上显示成 LLM 校验。

关掉开关（`VERIFY_ROUTING_ENABLED=false`）即回到「所有断言都进 NLI」，与改造前一致。
"""

from __future__ import annotations

import re
from typing import Sequence

# ---------------------------------------------------------------- 触发器

# 阿拉伯数字：不细分单位。宁可多送几次 LLM，也不要漏掉一条可证伪的具体事实
_ARABIC_NUMBER = re.compile(r"\d")

# 中文数量词：必须跟量词/单位，否则「统一」「一致」「万一」这类词会被误伤
_UNIT = (
    r"(?:个|位|名|人|家|条|项|次|天|日|周|月|季度|年|小时|分钟|秒|倍|成|折"
    r"|元|万|亿|千|百|台|套|份|页|GB|MB|KB|TB|kg|km|%|％)"
)
_CN_NUMBER = re.compile(rf"[一二三四五六七八九十百千万亿两半]+\s*{_UNIT}")

# 方向词：否定 / 比较 / 排他 / 极值。这些词一出现，关键词重合就无法判断真假。
#
# 单字「都」「均」「非」刻意不收：它们是常见词的一部分——成都、平均、非常——
# 收了会让「成都分公司」这种纯陈述被判成方向性断言，分流永远不触发。
# 全称语义用「全部/所有/一律」表达，够用了；宁可少收，也别让误触发把开关变死。
_DIRECTION = re.compile(
    r"(?:不|无|未|没|禁止|不得|不能|无需|除外"
    r"|仅|只|唯一|全部|所有|一律|必须|无需"
    r"|超过|低于|高于|大于|小于|至少|至多|以上|以下|以内|之外"
    r"|最|第一|优先)"
)

# 标识符：书名号/直角引号里的内容、英文缩写与型号。
# 刻意不收中文弯引号 “”：它在公文式回答里几乎都是强调（“部门负责人—技术主管—工程师”），
# 收了等于给每条带引号的答案都判「必须 NLI」，和没收一样。
_QUOTED = re.compile(r"[《〈「『]([^》〉」』]{1,30})[》〉」』]")
_LATIN_ID = re.compile(r"(?<![A-Za-z])[A-Z][A-Za-z0-9]{1,9}(?![A-Za-z])")

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])|\n+")
# 只保留中日韩汉字与字母数字：标点、空白在算覆盖率时一律抹平，
# 否则「办公，需」里的逗号会让「公需」这个二元组凭空消失
_NOISE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")

# 覆盖率下限。取值依据见 `scripts/verify_routing.py` 的实测：
#   正常重述 0.90~1.00；替换掉一个人名 0.71（「员工…需陈志远审批」）
# 0.8 落在两者中间，且对「与年度技能培训」→「与技能培训」这种删词式重述有余量
DEFAULT_MIN_COVERAGE = 0.8

# 判定「方向不对称」时，句子相似度必须高于这个值——这里要的是**同一句话**，
# 0.5 的相似度只说明两句都提到「员工/办公」，拿它比方向会误报
_ASYMMETRY_MIN_SIM = 0.8


# 功能字：只承担语法连接，不承载「说的是哪件事」。
#
# 这里放的是**公开**的一份，理由同 `coverage`：cite_align 与 entity_align
# 都要用它剔二元组（原文表格被口述成句子时会插入「的合同金额为」这类连接词），
# 各写一份必然漂移。刻意**不收**否定词（不/未/无/非/没）与方向词（都/仅/只/最）——
# 收了会放过「抄丢否定」。
FUNC_CHARS = set("的了着过是为把被将对与和及或而之其且以于由从就也还又更很共占按所等")


def _grams(text: str) -> set[str]:
    """
    字符二元组集合（抹掉标点空白后）。

    跨语言的连续串会被连起来（"5天" → 抹掉数字后不在同一串），这不影响判定：
    带数字的断言本来就不会走到覆盖率这一步。
    """
    s = _NOISE.sub("", text or "").lower()
    if len(s) < 2:
        return set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def coverage(claim: str, context: str) -> float:
    """claim 的二元组有多大比例出现在 context 里。"""

    # 语义中立、纯字面：cite_align 也用它，所以公开（两个模块各写一份必然漂移）
    g = _grams(claim)
    if not g:
        # 少于两个字（例如 "好的"）：没有可比的片段，视为不可判定 —— 交 LLM
        return 0.0
    ctx = _grams(context)
    return sum(1 for x in g if x in ctx) / len(g)


# 旧名保留：脚本与历史测试里有引用
_coverage = coverage


def _direction_asymmetry(claim: str, context: str) -> str | None:
    """
    断言与它最像的那句原文，方向词是否不对称。

    返回原文有、断言没有的方向词，没有则返回 None。
    抓的是「抄丢否定」：断言 "员工可将资料带出"，原文 "员工不得将资料带出"——
    覆盖率 100%，结论正好相反。
    """
    claim_has = set(_DIRECTION.findall(claim or ""))
    if claim_has:
        # 断言自己也带方向词 → 交给 LLM 判方向对不对，规则层不猜
        return None

    best_gap: str | None = None
    best_sim = _ASYMMETRY_MIN_SIM
    for raw in _SENT_SPLIT.split(context or ""):
        sent = raw.strip()
        if not sent:
            continue
        sim = coverage(claim, sent)
        if sim <= best_sim:
            continue
        gap = set(_DIRECTION.findall(sent)) - claim_has
        if gap:
            best_sim = sim
            best_gap = "".join(sorted(gap))
    return best_gap


def classify_claim(claim: str) -> dict:
    """
    单条断言的风险分类（与上下文无关的部分）。

    reasons 里的取值是稳定字符串，会进 details，便于统计「为什么没走快校」。
    """
    text = claim or ""
    reasons: list[str] = []

    numbers = _ARABIC_NUMBER.findall(text)
    cn_numbers = _CN_NUMBER.findall(text)
    if numbers or cn_numbers:
        reasons.append("number")

    if _QUOTED.search(text) or _LATIN_ID.search(text):
        reasons.append("identifier")

    if _DIRECTION.search(text):
        reasons.append("direction")

    return {
        "reasons": reasons,
        "numbers": numbers + cn_numbers,
        "has_hard_fact": bool(reasons),
    }


def route(
    claims: Sequence[str],
    context: str,
    min_coverage: float = DEFAULT_MIN_COVERAGE,
) -> dict:
    """
    决定整段答案走哪条路。

    返回:
      {
        "route": "fast" | "llm",
        "reasons": [...],          # 去重后的触发器，进 details
        "triggers": [              # 逐条命中的明细，排查用
            {"i": 2, "claim": "...", "reasons": ["low_coverage"],
             "missing": ["需陈", "陈志"]}
        ],
        "coverage": [1.0, 0.71],   # 每条断言的覆盖率（带硬事实的记 None）
        "min_coverage": 0.8,
      }

    空 claims 不该调用本函数（无断言时压根没有校验动作）。
    """
    claims = list(claims)
    triggers: list[dict] = []
    reasons: list[str] = []
    coverages: list[float | None] = []

    for i, claim in enumerate(claims, start=1):
        hit = classify_claim(claim)
        item_reasons = list(hit["reasons"])
        missing: list[str] = []
        cov: float | None = None

        # 带硬事实的断言已经确定要去 LLM，不再算覆盖率：
        # 省一次比对，也避免 details 里堆满无意义的 low_coverage
        if not item_reasons:
            cov = coverage(claim, context)
            coverages.append(round(cov, 3))
            if cov < min_coverage:
                item_reasons.append("low_coverage")
                ctx = _grams(context)
                missing = sorted(x for x in _grams(claim) if x not in ctx)
            else:
                gap = _direction_asymmetry(claim, context)
                if gap:
                    item_reasons.append(f"direction_asymmetry:{gap}")
        else:
            coverages.append(None)

        if item_reasons:
            triggers.append(
                {
                    "i": i,
                    "claim": claim,
                    "reasons": item_reasons,
                    # 把「哪些片段原文里没有」直接写出来：线上排查
                    # 「为什么每次都走 LLM」时不用再复现计算
                    "missing": missing[:5],
                }
            )
            for r in item_reasons:
                if r not in reasons:
                    reasons.append(r)

    return {
        "route": "llm" if triggers else "fast",
        "reasons": reasons,
        "triggers": triggers,
        "coverage": coverages,
        "min_coverage": min_coverage,
    }
