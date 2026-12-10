"""
事实验证（Grounding / Faithfulness）

原来的实现是什么：把答案拆成句子，提取数字，看数字是否在原文中出现；
数字出现就判"有支撑"。它有两个致命问题：

  1. 语义盲："公司营收 500 亿" 与 "公司净利润 500 亿" 里都有 "500亿"，
     原实现会判为有支撑——而这正是 RAG 最典型的错误类型（把指标搞混）。
  2. 公式是拍的：forward*0.5 + completeness*0.3 + info_weight*0.2，
    其中 info_weight 是 if claims>=4: 1.0 elif ... 这种硬编码常数。
     这种"指标"在面试里被追问一句"为什么是 0.5/0.3/0.2"就答不上来。

现在的定义回到学术界通用形式：

    faithfulness = Σ verdict_score(claim) / claim 总数
    supported=1.0  partial=0.5  unsupported=0.0  contradicted=0.0

判定由 LLM 做 NLI（把 claim 和上下文一起给它，让它判断"是否被支持/是否矛盾"），
规则层只负责：拒答检测、claim 切分、以及 LLM 不可用时的兜底。
兜底时 `method` 会明确标成 `rule_fallback`，不伪装成 NLI —— 这是可信度的一部分。
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Awaitable, Callable, Sequence

from .cite_align import DEFAULT_MIN_COVERAGE as CITE_MIN_COVERAGE
from .cite_align import citations_of, route as route_citations, strip_citations
from .claim_router import DEFAULT_MIN_COVERAGE, route as route_claims

logger = logging.getLogger(__name__)

LLMCall = Callable[..., Awaitable[str]]

VERDICT_SCORE = {
    "supported": 1.0,
    "partial": 0.5,
    "unsupported": 0.0,
    "contradicted": 0.0,
}

# 拒答 / 无信息量表达
REFUSAL_PATTERNS = [
    r"未找到.*(?:相关|对应|匹配)",
    r"(?:知识库|系统|资料|文档|上下文).*(?:没有|不包含|未包含)",
    r"无法(?:回答|提供|检索|查询|确定)",
    r"(?:抱歉|不好意思|对不起).*(?:无法|不能)",
    r"资料中未找到",
    r"没有(?:找到|检索到|搜到).*(?:相关|信息)",
    r"(?:暂不|尚不|不)支持.*(?:查询|回答|检索)",
]

# 不当作"事实性断言"的句子（过渡句、致谢、建议）
NON_FACT_PATTERNS = [
    r"^如果.*需要",
    r"^建议",
    r"^请注意",
    r"^以上",
    r"^供您",
    r"^如有",
    r"^如需",
    r"^希望",
    r"^您(?:可以|可)",
    r"^总结",
    r"^综上",
]

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])|\n+")
_CITATION = re.compile(r"\[\d{1,2}\]")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_NON_FACT_COMPILED = [re.compile(p) for p in NON_FACT_PATTERNS]
_REFUSAL_COMPILED = [re.compile(p) for p in REFUSAL_PATTERNS]


class GroundingChecker:
    """
    事实验证器。

    - 有 LLM：逐 claim 做 NLI 判定（默认）
    - 无 LLM / 显式关闭：退化为规则校验，并标记 method=rule_fallback
    - 开了引用对齐且每条断言都落在它自己标注的引用片段上：跳过 LLM，
      标记 method=cite_align（判定依据见 src/cite_align.py，ADR-052）
    - 开了分流（ADR-051）且整段答案没有「硬事实」：走规则快校，标记 method=rule_fast。
      默认关闭，因为本语料答案几乎都带数字，实测 0 触发
    """

    def __init__(
        self,
        threshold: float = 0.6,
        llm_call: LLMCall | None = None,
        use_llm: bool = True,
        max_claims: int = 12,
        # 默认与生产配置一致（VERIFY_ROUTING_ENABLED=false），**不能默认 True**：
        # 分流命中时走 `_rule_verify`，那条路不经过引用对齐，也不经过实体比对
        # （ADR-052 / ADR-054），等于静默把校验强度降一档。忘记传参时应该退回
        # 最严格的 NLI，而不是悄悄走快校。
        routing_enabled: bool = False,
        min_coverage: float = DEFAULT_MIN_COVERAGE,
        cite_align_enabled: bool = False,
        cite_min_coverage: float = CITE_MIN_COVERAGE,
        entity_check_enabled: bool = True,
        entity_map: dict[str, list[str]] | None = None,
    ):
        self.threshold = threshold
        self._llm_call = llm_call
        self.use_llm = bool(use_llm and llm_call is not None)
        self.max_claims = max_claims
        # 分流关掉时行为与改造前完全一致：所有断言都进 NLI
        self.routing_enabled = bool(routing_enabled)
        self.min_coverage = min_coverage
        # 引用对齐：用生成时的 [n] 当证据指针，把校验范围从「整段上下文」
        # 缩到「被引用的那一条」，这是唯一能在这套数字密集语料上省下 NLI 的路。
        #
        # 构造默认关、配置默认开（VERIFY_CITE_ALIGN_ENABLED=true）：
        # 直接 new 一个 checker 的调用方（测试、脚本、外部集成）不该因为升级
        # 就悄悄换了校验策略；而应用层已经用 verify_cite_align.py 量过一致率，
        # 所以服务端默认打开。要改行为，改配置，别依赖构造默认值。
        self.cite_align_enabled = bool(cite_align_enabled)
        self.cite_min_coverage = cite_min_coverage
        # 实体级比对（ADR-054）：覆盖率对「长句换一个名字」不敏感，
        # 这一段用后缀实体 + 序列差分补上「主语还是不是同一个」。
        # 只在对齐这条路上生效——它是对齐的补丁，不是独立策略
        self.entity_check_enabled = bool(entity_check_enabled)
        # 别名表由应用层注入（ENTITY_ALIAS_FILE）；没注入时用内置的样例表
        self.entity_map = entity_map

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------

    async def acheck(
        self,
        answer: str,
        chunks: Sequence[dict],
        routing: bool | None = None,
        cite_align: bool | None = None,
    ) -> dict[str, Any]:
        """
        routing：本次是否允许「整段快校」（ADR-051）。None = 跟随构造时的开关。
        cite_align：本次是否允许「引用对齐」（ADR-052）。None = 跟随构造时的开关。

        两个旋钮显式传值只给门禁/A-B 用：业务链路不该按请求改校验策略。
        """
        t0 = time.perf_counter()

        refusal, reason = self._detect_refusal(answer)
        if refusal:
            # 拒答：没有做出任何事实性断言，就没有「忠实度」这回事。
            # 记 0.0 会让「宁可拒答也不编」的正确行为在评测里被当成最差答案，
            # 进而诱导调参偏向冒险生成——这是 RAG 指标里最常见的坑（ADR-024）
            return self._pack(
                faithfulness=None,
                verdicts=[],
                claims=[],
                is_refusal=True,
                refusal_reason=reason,
                method="rule",
                extra={"flag": "REFUSAL_DETECTED", "verification_route": "skipped"},
                elapsed_ms=time.perf_counter() - t0,
            )

        items = self.extract_claims_with_cites(answer)
        if not items:
            # 同理：没有断言 → 无从校验 → 不适用，而不是 0 分
            return self._pack(
                faithfulness=None,
                verdicts=[],
                claims=[],
                is_refusal=False,
                refusal_reason="",
                method="rule",
                extra={"flag": "NO_CLAIMS_EXTRACTED", "verification_route": "skipped"},
                elapsed_ms=time.perf_counter() - t0,
            )
        claims = [it["claim"] for it in items]

        context, used = self._build_context(chunks)

        # ---- 引用 span 对齐（比整段快校更具体，先试它）----
        align_on = self.cite_align_enabled if cite_align is None else bool(cite_align)
        if align_on and self.use_llm and context:
            decision = route_citations(
                items,
                [c.get("text") or "" for c in used],
                context,
                min_coverage=self.cite_min_coverage,
                entity_check=self.entity_check_enabled,
                entity_map=self.entity_map,
            )
            if decision["route"] == "cite_align":
                verdicts = [
                    {
                        "claim": r["claim"],
                        "verdict": "supported",
                        "cite": (r["cites"] or [None])[0],
                        "reason": (
                            f"与引用片段[{','.join(str(c) for c in r['cites'])}]"
                            f"逐字对齐（覆盖率 {r['coverage']:.0%}）"
                            if r["tier"] == "cite"
                            else f"纯定性重述，上下文覆盖率 {r['coverage']:.0%}"
                        ),
                        "score": 1.0,
                    }
                    for r in decision["claims"]
                ]
                return self._pack(
                    faithfulness=self._score(verdicts),
                    verdicts=verdicts,
                    claims=claims,
                    is_refusal=False,
                    refusal_reason="",
                    method="cite_align",
                    extra={
                        "context_chunks": len(used),
                        "verification_route": "cite_align",
                        "llm_calls_saved": 1,
                        "align_min_coverage": decision["min_coverage"],
                        "aligned_claims": decision["cited_claims"],
                        # 逐条断言的证据 span 落盘：报告里能看到「凭什么判 supported」，
                        # 不是只看到一个 1.0
                        "align": [
                            {
                                "i": i,
                                "cites": r["cites"],
                                "tier": r["tier"],
                                "coverage": r["coverage"],
                                "evidence": r["evidence"],
                            }
                            for i, r in enumerate(decision["claims"], start=1)
                        ],
                        "route_note": (
                            "引用对齐：每条断言都在它自己标注的引用片段上逐字核对"
                            "（数字与方向均一致），未调用 LLM"
                        ),
                    },
                    elapsed_ms=time.perf_counter() - t0,
                )
            align_failed = {
                "align_failed": decision["failed"][:5],
                "align_reasons": decision["reasons"],
            }
        else:
            align_failed = {}

        # ---- 分流 ----
        # 只有「开了开关 + LLM 可用 + 有上下文」时才谈得上选路。
        # 其余情况本来就走规则，没有可省的东西，不动。
        #
        # 还有一条硬约束：引用对齐已经判过「证据不成立」时，不许再用整段快校覆盖它。
        # 否则同一份输入，cite_align 判 entity_swap（李四→赵敏）、分流判 fast、
        # `_rule_verify` 按关键词重合判 supported —— 更强的尺子量出来的结论被更弱的推翻。
        # 只放过 `no_citation_with_hard_fact`：那是「没标引用」，不是「证据不支持」，
        # 而分流本来就是为无引用的定性答案设计的。
        align_blocked = any(
            r != "no_citation_with_hard_fact"
            for r in (align_failed.get("align_reasons") or [])
        )
        routing_on = self.routing_enabled if routing is None else bool(routing)
        decision = None
        if routing_on and self.use_llm and context and not align_blocked:
            decision = route_claims(claims, context, min_coverage=self.min_coverage)

        if decision is not None and decision["route"] == "fast":
            # 整段答案是「可逐字比对的重述」：没有数字、没有方向词、
            # 每条断言的关键词都在原文里，且原文对应句没有相反的措辞。
            # 这种情况下规则层判 supported 是有依据的，不是把没校验当校验过。
            verdicts = self._rule_verify(claims, context)
            return self._pack(
                faithfulness=self._score(verdicts),
                verdicts=verdicts,
                claims=claims,
                is_refusal=False,
                refusal_reason="",
                method="rule_fast",
                extra={
                    "context_chunks": len(used),
                    "verification_route": "fast",
                    "llm_calls_saved": 1,
                    "min_coverage": decision["min_coverage"],
                    "coverage": decision["coverage"],
                    "route_note": (
                        "规则快校：断言均为可逐字比对的重述（无数字/标识符/方向词），"
                        "关键词覆盖率达标，未调用 LLM"
                    ),
                },
                elapsed_ms=time.perf_counter() - t0,
            )

        if decision is not None:
            # 走到这里说明分流判了「必须 NLI」，把触发原因一起带进 details，
            # 否则线上只会看到「怎么老是走 LLM」，无从优化触发器
            route_extra = {
                "verification_route": "llm",
                "route_reasons": decision["reasons"],
                "route_triggers": decision["triggers"][:5],
                "min_coverage": decision["min_coverage"],
                "coverage": decision["coverage"],
                **align_failed,
            }
        else:
            # 没走分流要说清楚是哪一种「没走」，否则线上只看得到「怎么每次都走 LLM」
            if not self.use_llm:
                route_reason = "routing_or_llm_off"
            elif align_blocked:
                route_reason = "cite_align_blocked"
            elif not context:
                route_reason = "no_context"
            else:
                route_reason = "routing_off"
            route_extra = {
                "verification_route": "llm" if self.use_llm else "disabled",
                "route_reason": route_reason,
                **align_failed,
            }

        if self.use_llm and context:
            try:
                verdicts = await self._nli_verify(claims, context, used)
                return self._pack(
                    faithfulness=self._score(verdicts),
                    verdicts=verdicts,
                    claims=claims,
                    is_refusal=False,
                    refusal_reason="",
                    method="llm_nli",
                    extra={"context_chunks": len(used), **route_extra},
                    elapsed_ms=time.perf_counter() - t0,
                )
            except Exception as e:
                logger.warning("LLM NLI 校验失败，降级为规则校验: %s", e)

        verdicts = self._rule_verify(claims, context)
        return self._pack(
            faithfulness=self._score(verdicts),
            verdicts=verdicts,
            claims=claims,
            is_refusal=False,
            refusal_reason="",
            method="rule_fallback",
            extra={
                "context_chunks": len(used),
                "degraded_reason": "llm_unavailable" if self.use_llm else "llm_disabled",
                "note": "规则校验只能发现数字/字面冲突，语义等价与矛盾可能漏判",
                # 兜底时旧的分流结论已不成立（LLM 挂了），只保留「本来要去 LLM」
                "verification_route": "fallback",
            },
            elapsed_ms=time.perf_counter() - t0,
        )

    def check(
        self,
        answer: str,
        chunks: Sequence[dict],
        routing: bool | None = None,
        cite_align: bool | None = None,
    ) -> dict[str, Any]:
        """同步入口（脚本、评测、旧代码兼容）。"""
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.acheck(answer, chunks, routing=routing, cite_align=cite_align))

        # 已在事件循环里（例如被同步函数从 async 链路调到）→ 开新线程跑
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(
                lambda: asyncio.run(
                    self.acheck(answer, chunks, routing=routing, cite_align=cite_align)
                )
            ).result()

    # ------------------------------------------------------------------
    # claim 切分
    # ------------------------------------------------------------------

    def extract_claims_with_cites(self, answer: str) -> list[dict]:
        """
        切分成原子断言，并把 `[n]` 引用编号留在断言上。

        引用是生成时的证据指针（`营收同比增长 12.4%[1]`），
        `src/cite_align.py` 靠它把校验范围从「整段上下文」缩到「被引用的那一条」。
        丢掉它就只能退回「整段覆盖率」那条在数字密集语料上 0 触发的路（ADR-051）。

        分句规则与原实现一致（同一份 `_SENT_SPLIT` 与跳过规则）：
        校验的断言和打分的断言必须是同一批，否则报告里分母对不上。
        """
        # 不能在这里整体删 [n]：那正是要给 cite_align 用的证据指针，
        # 删掉就退化成「整段覆盖率」判定（ADR-051 的 0 触发那条路）
        text = re.sub(r"[*#>`]", "", answer or "")

        items: list[dict] = []
        for raw in _SENT_SPLIT.split(text):
            sent = raw.strip(" \t-—·")
            if not sent:
                continue
            cites = citations_of(sent)
            clean = strip_citations(sent).strip(" \t-—·")
            if not clean:
                # 整句只有一个 “[1]”（模型把它单独放一行）：归属上一条断言。
                # 引用通常跟在它支撑的句子后面，所以是「往前」而不是「往后」挂。
                if cites and items:
                    items[-1]["cites"] = list(dict.fromkeys(items[-1]["cites"] + cites))
                continue
            if len(clean) < 8:
                continue
            if any(p.match(clean) for p in _NON_FACT_COMPILED):
                continue
            items.append({"claim": clean, "cites": cites})
            if len(items) >= self.max_claims:
                break
        return items

    def extract_claims(self, answer: str) -> list[str]:
        """
        只要断言文本的旧接口。

        注意：这里的分句只影响"验证的粒度"，不影响判定的正确性；
        真正的判定在 LLM 手里，所以分句不完美也不会造成系统性偏差。
        """
        return [it["claim"] for it in self.extract_claims_with_cites(answer)]

    # ------------------------------------------------------------------
    # LLM NLI
    # ------------------------------------------------------------------

    async def _nli_verify(
        self, claims: list[str], context: str, used: Sequence[dict]
    ) -> list[dict]:
        numbered = "\n".join(f"{i}. {c}" for i, c in enumerate(claims, start=1))

        prompt = f"""你是严格的事实核查员。请逐条判断【断言】是否被【资料】支持。

【资料】
{context}

【断言】
{numbered}

判定标准：
- supported：资料明确陈述了同一事实（数字、主体、指标都一致）
- partial：资料支持其中一部分，或表述更笼统但方向一致
- unsupported：资料中找不到相关陈述
- contradicted：资料陈述了不同甚至相反的事实（例如主体或指标不同、数字不同）

特别注意易错点：
- "营收 500 亿" 与 "净利润 500 亿" 属于不同指标 → 若资料只提净利润，则营收那条为 unsupported 或 contradicted
- 数量级、单位（万/亿/%）、年份、主体名称必须一致

只输出 JSON，不要任何解释文字，格式：
{{"verdicts":[{{"i":1,"v":"supported","cite":资料编号或null,"why":"简短理由"}}]}}"""

        raw = await self._llm_call(
            [
                {"role": "system", "content": "你只输出严格的 JSON，不输出任何其他内容。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=1500,
        )

        data = self._parse_json(raw)
        items = data.get("verdicts") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("NLI 返回格式不合法")

        by_index: dict[int, dict] = {}
        for item in items:
            try:
                idx = int(item.get("i"))
            except (TypeError, ValueError):
                continue
            verdict = str(item.get("v", "")).lower().strip()
            if verdict not in VERDICT_SCORE:
                verdict = "unsupported"
            by_index[idx] = {
                "verdict": verdict,
                "cite": item.get("cite"),
                "reason": str(item.get("why") or "")[:200],
            }

        results: list[dict] = []
        for i, claim in enumerate(claims, start=1):
            hit = by_index.get(i)
            if hit is None:
                # LLM 漏答某条 → 保守判 unsupported（宁严不宽）
                hit = {"verdict": "unsupported", "cite": None, "reason": "模型未返回该条判定"}
            results.append(
                {
                    "claim": claim,
                    "verdict": hit["verdict"],
                    "cite": hit.get("cite"),
                    "reason": hit["reason"],
                    "score": VERDICT_SCORE[hit["verdict"]],
                }
            )
        return results

    @staticmethod
    def _parse_json(raw: str) -> Any:
        text = (raw or "").strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
            text = re.sub(r"\n?```$", "", text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, re.DOTALL)
            if not match:
                raise
            return json.loads(match.group(0))

    # ------------------------------------------------------------------
    # 规则兜底
    # ------------------------------------------------------------------

    def _rule_verify(self, claims: list[str], context: str) -> list[dict]:
        """
        规则校验：只做"字面级"判断，能力明显弱于 NLI，仅作兜底。

        逻辑：claim 中的数字若在上下文中找不到 → 可疑；
        无数字时看关键词重合度。
        """
        norm_context = re.sub(r"\s+", "", context or "")
        context_numbers = set(_NUMBER.findall(norm_context))

        results: list[dict] = []
        for claim in claims:
            norm_claim = re.sub(r"\s+", "", claim)
            numbers = _NUMBER.findall(norm_claim)

            if numbers:
                missing = [n for n in numbers if n not in context_numbers]
                if not missing:
                    verdict, reason = "supported", "数字均可在资料中找到"
                elif len(missing) == len(numbers):
                    verdict, reason = "unsupported", f"数字 {missing[:3]} 未在资料中出现"
                else:
                    verdict, reason = "partial", f"部分数字 {missing[:3]} 未找到"
            else:
                overlap = self._keyword_overlap(norm_claim, norm_context)
                if overlap >= 0.5:
                    verdict, reason = "supported", f"关键词重合 {overlap:.0%}"
                elif overlap >= 0.2:
                    verdict, reason = "partial", f"关键词重合仅 {overlap:.0%}"
                else:
                    verdict, reason = "unsupported", f"关键词几乎无重合（{overlap:.0%}）"

            results.append(
                {
                    "claim": claim,
                    "verdict": verdict,
                    "cite": None,
                    "reason": reason,
                    "score": VERDICT_SCORE[verdict],
                }
            )
        return results

    @staticmethod
    def _keyword_overlap(claim: str, context: str) -> float:
        from .rag.chunking import tokenize

        words = {w for w in tokenize(claim) if len(w) >= 2}
        if not words:
            return 0.0
        hit = sum(1 for w in words if w in context)
        return hit / len(words)

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def _detect_refusal(self, answer: str) -> tuple[bool, str]:
        stripped = (answer or "").strip()
        if not stripped:
            return True, "答案为空"

        for pattern in _REFUSAL_COMPILED:
            m = pattern.search(stripped)
            if not m:
                continue

            # 关键区分：「纯拒答」vs「澄清式回答」。
            #   「资料中未找到相关信息。」                    → 真拒答
            #   「资料中未找到 CEO 称谓；仅提及总经理为陈志远。」 → 有价值，不该判拒答
            # 判据：把命中的拒答片段剔除后，若仍残留实质内容，则视为澄清式回答，
            # 交给后续 NLI 去核验那条实质断言是否被资料支持。
            residual = stripped[: m.start()] + stripped[m.end():]
            residual = re.sub(r"[（）()\[\]【】「」\"'，。；：、\s]", "", residual)
            if len(residual) >= 8:
                return False, ""
            return True, f"匹配拒答模式: {pattern.pattern}"

        if len(stripped) <= 20 and not _NUMBER.search(stripped):
            return True, f"答案过短（{len(stripped)} 字）且无实质内容"

        return False, ""

    @staticmethod
    def _build_context(chunks: Sequence[dict], max_chars: int = 6000) -> tuple[str, list[dict]]:
        from .generation import format_context

        return format_context(chunks, max_chars)

    def _score(self, verdicts: Sequence[dict]) -> float:
        if not verdicts:
            return 0.0
        total = sum(v["score"] for v in verdicts)
        return round(total / len(verdicts), 3)

    def _pack(
        self,
        faithfulness: float | None,
        verdicts: list[dict],
        claims: list[str],
        is_refusal: bool,
        refusal_reason: str,
        method: str,
        extra: dict,
        elapsed_ms: float,
    ) -> dict[str, Any]:
        hallucinations = [
            {
                "claim": v["claim"],
                "reason": v["reason"],
                "verdict": v["verdict"],
                "cite": v.get("cite"),
            }
            for v in verdicts
            if v["verdict"] in ("unsupported", "contradicted")
        ]
        partials = [v for v in verdicts if v["verdict"] == "partial"]

        applicable = faithfulness is not None
        passed = applicable and (not is_refusal) and faithfulness >= self.threshold

        return {
            "faithfulness": faithfulness,
            # 显式告诉下游「这个 None 是不适用，不是 0 分」——
            # 否则聚合代码一定会写出 `faithfulness or 0`，语义又丢了
            "faithfulness_applicable": applicable,
            "is_refusal": is_refusal,
            "refusal_reason": refusal_reason,
            "hallucinations": hallucinations,
            "passed": passed,
            "need_re_retrieve": not passed,
            "method": method,
            "verdicts": verdicts,
            "claims": claims,
            "details": {
                "method": method,
                "total_claims": len(claims),
                "supported_claims": sum(1 for v in verdicts if v["verdict"] == "supported"),
                "partial_claims": len(partials),
                "unsupported_claims": len(hallucinations),
                "contradicted_claims": sum(
                    1 for v in verdicts if v["verdict"] == "contradicted"
                ),
                "threshold": self.threshold,
                "formula": "faithfulness = (supported + 0.5*partial) / total_claims",
                "check_ms": int(elapsed_ms * 1000),
                **extra,
            },
        }
