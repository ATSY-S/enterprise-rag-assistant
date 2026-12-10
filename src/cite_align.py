"""
引用 span 对齐（Citation-span Alignment）：让生成时的 `[n]` 标注直接充当证据指针

## 为什么需要它（ADR-051 的后续）

`src/claim_router.py` 的判据是**整段答案**级别的：只要答案里出现一个数字，
整段就去 NLI。它对「定性描述为主」的语料有效，但本项目的语料是年报、组织架构、
产品版本号——答案几乎必然带数字，于是实测 6 题 0 触发、收益 0。

问题不在判据保守，而在**它不知道去哪里找证据**：只能拿整段上下文（6 条片段、
3000+ 字）去比对一条断言，数字命中也只是「3000 字里某处有这个数」，
这不足以判 supported，所以只能送 LLM。

生成时其实已经标了来源：`营收同比增长 12.4%[1]`。`[1]` 就是模型自己声明的证据指针。
把它用起来，校验范围从「3000 字」缩到「这一条 600 字的片段」，
数字命中就变成强得多的信号——**这才是能真正省掉那 800ms 的那条路**。

## 判定（每条断言独立，全部通过才跳过 LLM）

1. 断言必须带有效引用编号（`[n]` 且 n 在片段范围内），否则 `no_citation`；
2. 断言对**被引用的那（几）条片段**的字符二元组覆盖率 ≥ `min_coverage`（默认 0.9），
   否则 `low_coverage`。整句不达标时会按枚举项（`、，：；` 分隔）逐段再判一次——
   把原文的列表压成一句话是正常改写，不是编造；
3. 断言里的每个数字都必须出现在被引用片段里，否则 `number_not_in_span`。
   串指标（「营收 500 亿」对「净利润 500 亿」）不靠这一条挡，靠二元组：
   「收5」这种相邻二元组只在数字真的跟在自己名词后面时才存在；
4. 断言里的机构/部门名必须在片段里出现，且同一位置没被换成别的词，
   否则 `entity_not_in_span` / `entity_swap`（见 `entity_align`，ADR-054）——
   覆盖率对「长句里换一个名字」不敏感，27 个二元组错 2 个仍是 0.926；
5. 那句话里的方向词不能是断言缺的（抄丢了否定），否则 `direction_asymmetry`。

全部通过 → 这些断言判 supported，`method=cite_align`，一次 LLM 都不调。
任何一条不通过 → 整段回到 NLI。不混合打分，理由同 ADR-051：
两把尺子量出来的 faithfulness 跨题不可比。

## 没有引用的断言

生成提示词要求「每个结论后标注来源」，但 LLM 偶尔会漏。漏标的断言：

- 带硬事实（数字/标识符/方向词）→ `no_citation_with_hard_fact`，直接回 NLI；
- 纯定性重述 → 退化成整段上下文的覆盖率比对（与 ADR-051 同判据），
  通过则算 `context` 档。

这一档是必要的：一条漏标的定性断言不该把整段答案拖回 NLI；
但它确实没有指针可依，所以判据必须和 ADR-051 一样保守。

## 边界

`method` 如实写 `cite_align`，`details` 里给每条断言的引用编号、命中句、覆盖率。
界面上必须写清「按引用片段逐字核对，未调用 LLM」——100% 可信度不解释，
就会被读成「每句都过了语义校验」。
"""

from __future__ import annotations

import re
from typing import Sequence

from .claim_router import FUNC_CHARS, _DIRECTION, _grams, classify_claim, coverage
from .entity_align import (
    SLOT_MIN_SIM,
    build_alias_map,
    missing_entities,
    slot_swaps,
)

# [1] / [12] / [1,3] / [1，3] 都认；[1-3] 这种区间写法不认（生成提示词没要求，也别猜）
_CITE = re.compile(r"\[\s*(\d{1,2}(?:\s*[,，]\s*\d{1,2})*)\s*\]")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")

# 被引用片段的覆盖率下限（内容二元组，见 _FUNC_CHARS）。
#
# 定在 0.85 是实测的结果（scripts/verify_cite_align.py，10 题）：
#   0.90 → 触发 22%：表格被口述成句子时，「的合同金额为」这类连接词
#          原文里不存在，覆盖率掉到 0.84，一条完全正确的断言会被拦下
#   0.85 → 触发 50%，且与 NLI 结论 100% 一致
# 串指标（「营收 500 亿」对「净利润 500 亿」）实测 0.79，仍在 0.85 之外；
# 改数字（「6 个」对「5 个」）由数字硬门槛拦住，不依赖这个值
DEFAULT_MIN_COVERAGE = 0.85


def citations_of(text: str) -> list[int]:
    """按出现顺序取出去重后的引用编号。"""
    out: list[int] = []
    for group in _CITE.findall(text or ""):
        for part in re.split(r"[,，]", group):
            part = part.strip()
            if part.isdigit():
                n = int(part)
                if n not in out:
                    out.append(n)
    return out


def strip_citations(text: str) -> str:
    return _CITE.sub("", text or "")


def _sentences(text: str) -> list[str]:
    """
    只按句末标点切句，换行当空白。

    不能用 `_SENT_SPLIT`：它把 `\\n` 也当分隔符，而原文里「不设办公场所，\\n
    不计入分支机构数量」是被排版折断的一句话——切开之后覆盖率从 1.0 掉到 0.7，
    一条本来能对齐的断言会因此被判 `low_coverage`。这是实测踩到的第一个坑。
    """
    joined = re.sub(r"[ \t]*\n+[ \t]*", "", text or "")
    return [s.strip() for s in re.split(r"(?<=[。！？!?；;])", joined) if s.strip()]


def _numbers(text: str) -> list[str]:
    return _NUMBER.findall(text or "")


_NOISE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")


def _flat(text: str) -> str:
    return _NOISE.sub("", text or "").lower()


def _unbound_numbers(claim: str, span: str) -> list[str]:
    """
    找出「数字对得上、但绑在错的指标上」的情况。

    只看数字存不存在是不够的：「净利润 500 亿」的片段里也有 500，
    「营收 500 亿」会因此过关。所以当数字前面紧跟两个实词（多半就是指标名），
    就要求「指标名 + 数字」这一串在片段里原样出现。

    反过来说，数字前面是「为 / 的 / 共」这类连接字时不做绑定检查——
    那是把表格口述成句子时正常会加的连接词（「合同金额为 860 万元」），
    拿它去要求原文一字不差，等于把正确的答案判成错的。

    「原样相连」这一条在表格上会误伤：原文是
    `### 2.3 某大型制造集团设备运维知识库` + `- 合同金额：215.00 万元`，
    断言写成「知识库：215.00 万元」，抹平后是「识库21500」——
    名词和数字在原文里被列名「合同金额」隔开，永远连不上，一条正确的断言被判
    `number_not_in_span`，然后被打回 NLI（那条路上有 33% 的概率翻成 unsupported，
    见 ADR-053 的复验）。所以加一档放宽：**数字前面 8 个字以内出现这个名词**也算绑定。
    窗口不能放到整句——`净利润 500 亿元，营收 480 亿元` 里「营收」和 500 同句，
    整句匹配等于放过串指标（实测把这条单测直接打红）。
    """
    c = _flat(claim)
    s = _flat(span)
    sents = [_flat(x) for x in _sentences(span)]
    unbound: list[str] = []
    for m in re.finditer(r"\d+(?:\.\d+)?", c):
        num = m.group(0)
        prefix = c[max(0, m.start() - 2) : m.start()]
        if len(prefix) == 2 and not (set(prefix) & _FUNC_CHARS):
            if prefix + num in s:
                continue
            if _noun_binds(sents, prefix, num):
                continue
            unbound.append(prefix + num)
        elif num not in s:
            unbound.append(num)
    return unbound


def _noun_binds(sents: Sequence[str], noun: str, num: str, window: int = 8) -> bool:
    """
    数字前面 `window` 个字以内出现过这个名词 → 认为绑在同一指标上。

    解决的是表格排版：`### 2.3 …知识库` 与 `- 合同金额：215.00 万元` 是两行，
    抹平后名词和数字之间夹着列名「合同金额」，原样相连永远匹配不上。
    """
    for sent in sents:
        start = sent.find(num)
        while start != -1:
            if noun in sent[max(0, start - window) : start]:
                return True
            start = sent.find(num, start + 1)
    return False


# 功能字：只承担语法连接，不承载「说的是哪件事」。
#
# 为什么需要它：原文常常是表格（`| 省级电网项目 | 860.00 | 万元 |`），
# 答案会把它说成「…项目的合同金额为 860.00 万元」——「的合同金额为」这串字
# 原文里根本没有，二元组覆盖率直接从 1.0 掉到 0.75，一条完全正确的断言被拦下。
# 把这些字参与构成的二元组从分母里去掉，量的才是「内容是否对得上」。
#
# 表本身放在 claim_router（entity_align 也要用），这里只保留旧名给历史引用。
_FUNC_CHARS = FUNC_CHARS


def _content_grams(text: str) -> set[str]:
    """去掉「含功能字的二元组」后的集合。"""
    return {g for g in _grams(text) if not (set(g) & _FUNC_CHARS)}


def _cov(claim: str, span: str) -> float:
    """内容二元组覆盖率（cite_align 专用，不改 claim_router 的口径）。"""
    g = _content_grams(claim)
    if not g:
        return 0.0
    return sum(1 for x in g if x in _content_grams(span)) / len(g)


# 枚举分隔符：答案常把「一句话 + 一张表」压成「A：x、y、z」，
# 这时整句覆盖率会被分隔符处的相邻二元组拖低（「治理、边缘」的「理边」
# 在原文里根本不存在，因为原文是两条 bullet），但每个枚举项本身是逐字对齐的
_SEG_SPLIT = re.compile(r"[、，,：:；;，]")
# 枚举项可能就是两个字（「北京」「上海」），不能因为「二元组少于 2 个」就跳过：
# 跳过的后果是这些项之间的相邻二元组（「京上」「海深」）被算成「缺失」，
# 一条完全对齐的压缩式答案会被判不合格
_SEG_MIN_GRAMS = 1

# `format_context` 给每个片段拼的块头：`[1] 来源：xxx`
_BLOCK_HEADER = re.compile(r"^[ \t]*\[\d+\][ \t]*来源[:：][^\n]*$", re.M)


def strip_block_headers(text: str) -> str:
    """
    去掉块头，只留原文。

    块头是给 LLM 看的排版，不属于证据。留着有两个害处：
    1. 缺 source 时拼出「未知来源」，`_SEG_SPLIT` 按逗号切段后会把
       「未知来源\\n研发部负责人为李四」并成一段，其中的「未」被方向检测
       当成否定词 → 正确断言判 `direction_asymmetry` → 白回 NLI；
    2. 来源文件名（`2024年报.md`）会混进覆盖率比对的分母之外，
       让「证据 span」在报告里显示成文件名而不是原文。
    """
    return _BLOCK_HEADER.sub("", text or "")


def _covered(claim: str, span: str, min_coverage: float) -> tuple[bool, float, list[str]]:
    """
    断言是否被 span 覆盖。整句通过就直接通过；不通过时再按枚举项逐段判。

    逐段判的理由：LLM 把列表压成一句话是正常改写，不是编造。
    但每一段仍要独立达标——所以「6 个分支机构」这种改数字的断言会被
    它自己那一段拦住，不会因为其它段对得上就整体放过。
    """
    span_grams = _content_grams(span)
    whole = _cov(claim, span)
    if whole >= min_coverage:
        return True, whole, []

    missing = sorted(
        (x for x in _content_grams(claim) if x not in span_grams), key=len, reverse=True
    )[:5]

    segs = [s for s in _SEG_SPLIT.split(claim) if len(_content_grams(s)) >= _SEG_MIN_GRAMS]
    if len(segs) < 2:
        return False, whole, missing

    # 逐段判：每个枚举项都必须自己达标。这样「6 个分支机构」这种改数字的断言
    # 会被它自己那一段拦住，不会因为别的段对得上就整体放过
    worst_cov = min(_cov(s, span) for s in segs)
    if worst_cov >= min_coverage:
        return True, worst_cov, []
    return False, min(whole, worst_cov), missing


# 判「抄丢否定」时，只接受长度与断言相当的句子。
# 原文里一张 bullet 块被合并成「一句」时，块里随便一个「不」都会误伤
# （实测：「合同金额为 860 万元」引的那段里有一句「不是年度营业收入」，
# 断言本身完全正确，却被判成抄丢否定）
_ASYM_MAX_LEN_RATIO = 2.5
_ASYM_MIN_SIM = 0.8


def _direction_gap(claim: str, sents: Sequence[str]) -> str | None:
    """
    断言是否漏抄了原文的否定/排他词。

    与 `claim_router._direction_asymmetry` 的区别：那个是「找最像的一句，一句定生死」，
    适合整段快校时的小上下文；这里片段里可能是一整块表格/bullet，粒度太粗。
    所以：把所有「足够像且长度相当」的句子都算候选，只要有一句不带额外方向词，
    就认为断言有依据（它可能引的正是那一句）。
    """
    claim_has = set(_DIRECTION.findall(claim or ""))
    if claim_has:
        # 断言自己也带方向词 → 交给 NLI 判方向对不对，规则层不猜
        return None

    limit = max(60, int(len(claim) * _ASYM_MAX_LEN_RATIO))
    candidates = [
        s for s in sents if len(s) <= limit and _cov(claim, s) >= _ASYM_MIN_SIM
    ]
    if not candidates:
        return None

    extra = [set(_DIRECTION.findall(s)) - claim_has for s in candidates]
    if any(not e for e in extra):
        return None
    merged: set[str] = set()
    for e in extra:
        merged |= e
    return "".join(sorted(merged))


def _entity_fail(
    claim: str,
    span: str,
    best_sent: str,
    best_cov: float,
    entity_map: dict[str, list[str]] | None,
) -> dict | None:
    """
    实体级比对（ADR-054）：覆盖率量的是「是不是同一件事」，这里量「主语是不是同一个」。

    有引用（span = 被引片段）和无引用（span = 整个上下文）两条路共用。
    通过返回 None，不通过返回 {reason, missing, evidence}。
    """
    ent_gap = missing_entities(claim, span, entity_map)
    if ent_gap:
        return {
            "reason": "entity_not_in_span",
            "missing": ent_gap,
            "evidence": best_sent or span,
        }
    # 无后缀实体（人名、地名）靠差分：不要求「认出这是人名」，
    # 只要求「这个位置在原文里是别的东西」。仅在最佳匹配句上做，
    # 否则表格/列表被压成一句时的排版差异会全算成替换
    if best_cov >= SLOT_MIN_SIM:
        swaps = slot_swaps(claim, best_sent, full_span=span)
        if swaps:
            return {
                "reason": "entity_swap",
                "missing": [f"{s['claim']}→{s['span']}" for s in swaps],
                "evidence": best_sent,
            }
    return None


def align_claim(
    claim: str,
    cites: Sequence[int],
    chunk_texts: Sequence[str],
    full_context: str,
    min_coverage: float = DEFAULT_MIN_COVERAGE,
    entity_map: dict[str, list[str]] | None = None,
    entity_check: bool = True,
) -> dict:
    """
    单条断言的对齐判定。

    返回 {ok, tier, reason, cites, evidence, coverage, missing}
      tier: "cite"（有引用）| "context"（无引用但纯定性）| None（不通过）
    """
    # 剥掉 `[n] 来源：xxx` 块头。那是 format_context 给 LLM 看的排版，不是原文；
    # 缺 source 时它会拼出「未知来源」，而这里的切段按逗号走，会把
    # 「未知来源\n研发部负责人为李四」并成一段，于是「未」被当成否定词
    # → 正确断言判 direction_asymmetry → 白回 NLI（命中率就是这么被压低的）。
    full_context = strip_block_headers(full_context)

    valid = [c for c in cites if 1 <= c <= len(chunk_texts)]

    if not valid:
        hit = classify_claim(claim)
        if hit["has_hard_fact"]:
            # 没指针 + 有硬事实：规则层没有任何依据，必须回 NLI
            return {
                "ok": False,
                "tier": None,
                "reason": "no_citation_with_hard_fact",
                "cites": [],
                "evidence": "",
                "coverage": None,
                "missing": hit["reasons"],
            }
        ok, cov, missing = _covered(claim, full_context, min_coverage)
        if not ok:
            return {
                "ok": False,
                "tier": None,
                "reason": "low_coverage",
                "cites": [],
                "evidence": "",
                "coverage": round(cov, 3),
                "missing": missing,
            }
        sents_ctx = _sentences(full_context)
        gap = _direction_gap(claim, sents_ctx)
        if gap:
            return {
                "ok": False,
                "tier": None,
                "reason": f"direction_asymmetry:{gap}",
                "cites": [],
                "evidence": "",
                "coverage": round(cov, 3),
                "missing": [],
            }
        # 无引用不等于不用查主语。覆盖率对「长句换一个名字」不敏感
        # （27 个二元组错 2 个仍是 0.93），实体检查必须两条路都跑，
        # 否则「李四→赵敏」在没标引用的定性答案上照样被放过。
        if entity_check:
            best_cov, best_sent = 0.0, ""
            for sent in sents_ctx:
                c2 = _cov(claim, sent)
                if c2 > best_cov:
                    best_cov, best_sent = c2, sent
            ent = _entity_fail(claim, full_context, best_sent, best_cov, entity_map)
            if ent:
                return {
                    "ok": False,
                    "tier": None,
                    "reason": ent["reason"],
                    "cites": [],
                    "evidence": ent["evidence"][:120],
                    "coverage": round(cov, 3),
                    "missing": ent["missing"],
                }
        return {
            "ok": True,
            "tier": "context",
            "reason": "纯定性重述且覆盖率达标",
            "cites": [],
            "evidence": "",
            "coverage": round(cov, 3),
            "missing": [],
        }

    span = "\n".join(chunk_texts[c - 1] for c in valid)
    sents = _sentences(span)

    # 覆盖率按**整条被引用片段**算，不按「最像的那一句」：
    # 答案常把原文两句压成一句（「共设 5 个分支机构：北京、上海…」
    # 在原文档里是「一句话 + 一张表」），按单句比会把这种正常压缩判成不合格。
    # 句子级只用来做两件更细的事：看方向有没有抄反、给排查留一条证据句。
    ok, span_cov, missing = _covered(claim, span, min_coverage)
    if not ok:
        return {
            "ok": False,
            "tier": None,
            "reason": "low_coverage",
            "cites": valid,
            "evidence": span[:120],
            "coverage": round(span_cov, 3),
            "missing": missing,
        }

    best_sent = ""
    best_cov = 0.0
    for sent in sents:
        cov = _cov(claim, sent)
        if cov > best_cov:
            best_cov, best_sent = cov, sent

    numbers = _numbers(claim)
    if numbers:
        # 数字必须出现在被引用的片段里，而且**绑在同一个名词上**：
        # 「净利润 500 亿」的片段里当然有 500，那不足以支撑「营收 500 亿」。
        unbound = _unbound_numbers(claim, span)
        if unbound:
            return {
                "ok": False,
                "tier": None,
                "reason": "number_not_in_span",
                "cites": valid,
                "evidence": (best_sent or span)[:120],
                "coverage": round(span_cov, 3),
                "missing": unbound[:5],
            }

    # ---------------- 实体级比对（ADR-054） ----------------
    #
    # 覆盖率对「长句换一个名字」不敏感：27 个二元组错 2 个仍是 0.926。
    # 数字门槛也拦不住——那句话里的数字可能全是原文里的真数字。
    # 这一段量的是另一件事：主语还是不是同一个。
    if entity_check:
        ent = _entity_fail(claim, span, best_sent, best_cov, entity_map)
        if ent:
            return {
                "ok": False,
                "tier": None,
                "reason": ent["reason"],
                "cites": valid,
                "evidence": ent["evidence"][:120],
                "coverage": round(span_cov, 3),
                "missing": ent["missing"],
            }

    gap = _direction_gap(claim, sents)
    if gap:
        return {
            "ok": False,
            "tier": None,
            "reason": f"direction_asymmetry:{gap}",
            "cites": valid,
            "evidence": best_sent[:120],
            "coverage": round(span_cov, 3),
            "missing": [],
        }

    return {
        "ok": True,
        "tier": "cite",
        "reason": "与引用片段对齐",
        "cites": valid,
        "evidence": best_sent[:120],
        "coverage": round(span_cov, 3),
        "missing": [],
    }


def route(
    claims_with_cites: Sequence[dict],
    chunk_texts: Sequence[str],
    full_context: str,
    min_coverage: float = DEFAULT_MIN_COVERAGE,
    entity_map: dict[str, list[str]] | None = None,
    entity_check: bool = True,
) -> dict:
    """
    决定整段答案能否走「引用对齐」，返回逐条明细供 details 落盘。

    route: "cite_align" | "llm"
    """
    if entity_map is None and entity_check:
        entity_map = build_alias_map()

    results: list[dict] = []
    for item in claims_with_cites:
        r = align_claim(
            item["claim"],
            item.get("cites") or [],
            chunk_texts,
            full_context,
            min_coverage,
            entity_map=entity_map,
            entity_check=entity_check,
        )
        r["claim"] = item["claim"]
        results.append(r)

    failed = [r for r in results if not r["ok"]]
    return {
        "route": "cite_align" if not failed else "llm",
        "claims": results,
        "failed": [
            {"claim": r["claim"][:60], "reason": r["reason"], "missing": r["missing"][:3]}
            for r in failed
        ],
        "reasons": sorted({r["reason"] for r in failed}),
        "min_coverage": min_coverage,
        "cited_claims": sum(1 for r in results if r["tier"] == "cite"),
    }
