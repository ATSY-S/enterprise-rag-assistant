"""
带校验的查询管道（Verified Query Pipeline）

一次完整链路：

    question
      → [1] 混合检索（图/语义 + BM25 → RRF → 可选精排）
      → [2] 用这批 chunks 生成答案（固定上下文）
      → [3] 用同一批 chunks 校验答案（LLM NLI）
      → 通过 → 返回
      → 不通过 → [4] 真重检索 → 重新生成 → 重新校验（最多 N 次）
      → 耗尽 → 返回历史最佳结果 + 明确告警

[4] 是本次重构的重点。原实现的写法是：

    engine.query(question, mode="mini")   # 问题没变，MiniRAG 内部上下文一模一样

也就是说"重试"只是重新校验了一遍同一份上下文，什么都没改变。
现在的重检索同时做三件事，确保上下文真的会变：
    1. LLM 改写关键词（失败则从问题+失败断言里抽词），注入 QueryParam 的 hl/ll_keywords
    2. 检索模式递进：mini（图拓扑） → light（关系） → naive（纯向量）
    3. 扩大 top_k（1x → 2x → 3x）
并且重试时给生成器追加"纠正指令"，把上一条没找到依据的断言点出来——
所以第二次生成的输入（上下文 + 指令）和第一次完全不同。
"""

from __future__ import annotations

import inspect
import logging
import time
from typing import Any, Awaitable, Callable, Sequence

from .answer_cache import AnswerCache, cache_key, history_signature
from .config import Settings, get_settings
from .generation import AnswerGenerator
from .grounding import GroundingChecker
from .rag.hybrid import HybridRetriever

logger = logging.getLogger(__name__)

LLMCall = Callable[..., Awaitable[str]]

# 进度回调：同步/异步都接受，异常必须吞掉（进度上报失败不能拖垮查询）
StepCallback = Callable[[dict[str, Any]], Any]

# 答案事件回调：比步骤事件更早把「可读内容」交出去。
#
# 存在理由：生成完成（~760ms）到校验完成（~1570ms）之间有一整段空窗，
# 原实现让用户干等到校验跑完才看到第一个字。而这个空窗里答案本身
# 已经写好、引用片段也已经确定，没有任何理由压着不发。
#
# 两类事件（payload.kind 区分）：
#   draft    —— 生成完成即发，带答案与引用片段。前端立刻渲染，可信度位置显示「校验中」
#   verified —— 校验完成再发，带可信度/拒答判定/逐句结论。前端只更新结论性元素，不动正文
#
# 注意：draft 是**未校验**的。校验不通过时由 verified 回填警示文案，
# 而不是把答案撤回——撤回会让用户看到文字消失，比看到「低可信度」更糟。
AnswerCallback = Callable[[dict[str, Any]], Any]

# 模式递进：越往后越"宽"，用来在首次召回不足时换一条路。
#
# 首档用 naive（纯 chunk 向量检索 → 原文片段，可引用、可校验）；
# 重试时切到 light（图/关系检索），这是真正换了召回路径，
# 而不是把同一个问题再问一遍。
MODE_LADDER = ["naive", "light"]


class VerifiedQueryPipeline:
    def __init__(
        self,
        retriever: HybridRetriever,
        generator: AnswerGenerator,
        checker: GroundingChecker,
        llm_call: LLMCall | None = None,
        settings: Settings | None = None,
        max_retries: int | None = None,
        cache: AnswerCache | None = None,
        kb_id: str = "",
        fingerprint_fn: Callable[[], str] | None = None,
    ):
        self.retriever = retriever
        self.generator = generator
        self.checker = checker
        self._llm_call = llm_call
        self.settings = settings or get_settings()
        self.max_retries = (
            self.settings.query_max_retries if max_retries is None else max_retries
        )
        # 缓存三件套：容器 + 归属（哪个知识库）+ 内容指纹来源。
        # 三者缺一就不缓存——宁可每次都算，也不能把 A 库的答案发给 B 库。
        self.cache = cache
        self.kb_id = kb_id
        self.fingerprint_fn = fingerprint_fn

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------

    async def aquery(
        self,
        question: str,
        top_k: int | None = None,
        history: Sequence[dict] | None = None,
        use_rerank: bool | None = None,
        on_step: StepCallback | None = None,
        on_answer: AnswerCallback | None = None,
        use_cache: bool = True,
        verify_routing: bool | None = None,
        cite_align: bool | None = None,
    ) -> dict[str, Any]:
        """
        use_rerank：
          None  → 跟随全局配置 RERANK_ENABLED（默认关闭）
          True  → 本次查询强制开高精度重排（懒加载模型，CPU 上约 +3~5s）
          False → 本次查询强制走纯 RRF

        on_step：
          进度回调。每进入/离开一个阶段上报一次，供 SSE 端点推送「思考链」。
          它只观测、不参与决策——不传就是原来的行为，一个字节都不变。

        on_answer：
          答案回调。生成完成先发 draft（未校验答案），校验完成再发 verified
          （可信度与判定）。前端因此可以提前 ~800ms 开始渲染正文。
          同样只观测、不参与决策；不传则时序与原来完全一致。

        use_cache：
          是否允许命中答案缓存。默认开；**评测与耗时机禁必须传 False**，
          否则量到的是字典查询，指标会假性变好（ADR-050）。

        verify_routing：
          本次查询强制开/关校验分流。None = 跟随服务端配置（默认）。
          这是给门禁与 A/B 用的观测旋钮，所以**显式传值时本次不进缓存**：
          它的目的就是对比「同一条链路的分流与否」，被缓存接住就对比不到了。

        cite_align：
          本次查询强制开/关引用对齐（ADR-052），语义同上：
          显式传值时本次不进缓存，否则 A/B 的两组会互相命中对方的结果。
        """
        t_start = time.perf_counter()

        top_k = top_k or self.settings.retrieve_top_k
        attempts: list[dict] = []
        trace: list[dict] = []

        want_rerank = (
            self.settings.rerank_enabled if use_rerank is None else bool(use_rerank)
        )

        # ---- 缓存查找 ----
        # 命中就在这一步返回：不检索、不生成、不校验，事件照常推给前端
        # （前端看到的协议与真实查询完全一样，只是快）。
        # 显式指定分流开关的请求（门禁/AB）不进缓存：缓存 key 里没有这个维度，
        # 混进去会让「分流开」和「分流关」互相命中对方的结果
        cache_allowed = use_cache and verify_routing is None and cite_align is None
        key = (
            self._cache_key(question, top_k, want_rerank, history)
            if cache_allowed
            else None
        )
        if key is not None:
            hit = self.cache.get(key)  # type: ignore[union-attr]
            if hit is not None:
                payload, age_ms = hit
                return await self._serve_cached(
                    payload, age_ms=age_ms, t_start=t_start,
                    on_step=on_step, on_answer=on_answer,
                )

        mode = MODE_LADDER[0]
        hl_keywords: list[str] | None = None
        ll_keywords: list[str] | None = None
        instruction = ""
        search_text = question

        best: dict | None = None

        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                t_refine = time.perf_counter()
                await self._emit(
                    on_step,
                    key=f"refine#{attempt}",
                    title=f"第 {attempt + 1} 轮：重写检索线索",
                    status="running",
                    detail="上一轮答案未被资料支撑，换一条召回路径",
                )
                mode = MODE_LADDER[min(attempt, len(MODE_LADDER) - 1)]
                widened = top_k * (attempt + 1)
                refine = await self._refine_keywords(
                    question,
                    failed_claims=attempts[-1]["failed_claims"],
                    chunks=attempts[-1]["chunks"],
                )
                hl_keywords = refine["hl_keywords"]
                ll_keywords = refine["ll_keywords"]
                instruction = refine["instruction"]

                # 关键：naive 通道不读 hl/ll_keywords（那只有图检索模式才用），
                # 所以必须把改写后的词拼进查询串，否则重新检索拿到的还是同一批片段，
                # "重试"就又变成了原地打转。
                extra = " ".join(hl_keywords or [])
                search_text = f"{question} {extra}".strip() if extra else question

                trace.append(
                    {
                        "stage": f"refine#{attempt}",
                        "mode": mode,
                        "top_k": widened,
                        "keywords": hl_keywords,
                        "search_text": search_text,
                    }
                )
                await self._emit(
                    on_step,
                    key=f"refine#{attempt}",
                    title=f"第 {attempt + 1} 轮：重写检索线索",
                    status="success",
                    detail=(
                        "关键词：" + "、".join(hl_keywords[:4])
                        if hl_keywords
                        else "沿用原问题扩召回"
                    ),
                    elapsedMs=int((time.perf_counter() - t_refine) * 1000),
                )
            else:
                widened = top_k

            # ---- 检索 ----
            # 重排发生在 retriever 内部，此处先把「打算重排 / 纯融合」说清楚，
            # 具体有没有生效要等 retriever 回来才知道（可能被降级）。
            # want_rerank 在循环外算好了：它也参与缓存 key，不能每轮重算。
            t_retrieve = time.perf_counter()
            await self._emit(
                on_step,
                key=f"retrieve#{attempt}",
                title="混合检索",
                status="running",
                detail=f"图谱 + 关键词双路召回 · 通道 {mode} · top_k {widened}",
            )
            if want_rerank:
                await self._emit(
                    on_step,
                    key=f"rerank#{attempt}",
                    title="交叉编码器重排",
                    status="running",
                    detail="按语义相关性重排候选片段（CPU 上约 3~5 秒）",
                )

            retrieval = await self.retriever.aretrieve(
                search_text,
                top_k=widened,
                mode=mode,
                hl_keywords=hl_keywords,
                ll_keywords=ll_keywords,
                use_rerank=use_rerank,
            )
            chunks = retrieval["chunks"]
            meta = retrieval["meta"]
            trace.append({"stage": f"retrieve#{attempt}", **meta})

            await self._emit(
                on_step,
                key=f"retrieve#{attempt}",
                title="混合检索",
                status="success",
                detail=(
                    f"召回 {len(chunks)} 个片段"
                    f"（图谱 {meta.get('graph_hits', 0)} · 关键词 {meta.get('bm25_hits', 0)}）"
                ),
                elapsedMs=int((time.perf_counter() - t_retrieve) * 1000),
            )
            if want_rerank:
                reranked = meta.get("reranked", False)
                degrade = meta.get("rerank_degrade")
                await self._emit(
                    on_step,
                    key=f"rerank#{attempt}",
                    title="交叉编码器重排",
                    status="success" if reranked else "skipped",
                    detail=(
                        f"重排完成（+{meta.get('rerank_ms', 0)}ms）"
                        if reranked
                        else "重排未生效，已退回 RRF 融合排序"
                        + (f"（{degrade}）" if degrade else "")
                    ),
                    elapsedMs=meta.get("rerank_ms", 0),
                )

            # ---- 生成（固定上下文）----
            t_gen = time.perf_counter()
            await self._emit(
                on_step,
                key=f"generate#{attempt}",
                title="生成回答",
                status="running",
                detail=f"基于 {len(chunks)} 个片段作答，只使用资料中的事实",
            )
            gen = await self.generator.agenerate(
                question, chunks, history=history, extra_instruction=instruction
            )
            used_chunks = gen["used_chunks"] or chunks
            trace.append(
                {
                    "stage": f"generate#{attempt}",
                    "status": gen["status"],
                    "gen_ms": gen["gen_ms"],
                    "context_chunks": len(used_chunks),
                }
            )
            await self._emit(
                on_step,
                key=f"generate#{attempt}",
                title="生成回答",
                status="success",
                detail=f"已生成 {len(gen['answer'])} 字，引用 {len(used_chunks)} 个片段",
                elapsedMs=int((time.perf_counter() - t_gen) * 1000),
            )

            # ---- 答案先走一步 ----
            # 到这里正文已经写完、引用片段也已确定，剩下的校验（~800ms）
            # 只影响「可信度」，不影响「有没有内容可看」。
            # 所以先把未校验的答案交出去，让用户在这一刻就开始读，
            # 而不是盯着「逐句校验」转圈。校验结果随后由 verified 事件补上。
            await self._emit_answer(
                on_answer,
                kind="draft",
                attempt=attempt,
                answer=gen["answer"],
                chunks=self._shape_chunks(used_chunks),
                chars=len(gen["answer"]),
                cites=len(used_chunks),
                cached=False,
                elapsedMs=int((time.perf_counter() - t_start) * 1000),
            )

            # ---- 校验（同一批 chunks）----
            t_check = time.perf_counter()
            await self._emit(
                on_step,
                key=f"ground#{attempt}",
                title="逐句校验",
                status="running",
                detail="把每条断言拆开，逐条与原文比对",
            )
            check = await self.checker.acheck(
                gen["answer"], used_chunks, routing=verify_routing, cite_align=cite_align
            )
            trace.append(
                {
                    "stage": f"ground#{attempt}",
                    "method": check["method"],
                    # 分流结果要进 trace：回看一次问答时，「这一步到底调没调 LLM」
                    # 是解释耗时差异的第一手证据
                    "route": check.get("details", {}).get("verification_route"),
                    "faithfulness": check["faithfulness"],
                    "check_ms": check["details"].get("check_ms", 0),
                }
            )

            await self._emit(
                on_step,
                key=f"ground#{attempt}",
                title="逐句校验",
                status="success" if check["passed"] else "error",
                detail=self._ground_detail(check),
                elapsedMs=int((time.perf_counter() - t_check) * 1000),
            )

            record = {
                "attempt": attempt,
                "answer": gen["answer"],
                "chunks": used_chunks,
                "faithfulness": check["faithfulness"],
                "passed": check["passed"],
                "is_refusal": check["is_refusal"],
                "check": check,
                "failed_claims": [h["claim"] for h in check["hallucinations"]],
                "retrieval_meta": retrieval["meta"],
            }
            attempts.append(record)

            # ---- 校验结论回填 ----
            # 前端此时正文已经在打字了，这里只更新结论性元素：
            # 可信度、是否拒答、逐句判定、警示文案。
            # 不撤回正文——文字消失比「低可信度」更让人怀疑系统坏了。
            await self._emit_answer(
                on_answer,
                kind="verified",
                attempt=attempt,
                faithfulness=check["faithfulness"],
                faithfulness_applicable=check.get("faithfulness_applicable", True),
                passed=check["passed"],
                is_refusal=check["is_refusal"],
                refusal_reason=check.get("refusal_reason", ""),
                hallucinations=check["hallucinations"],
                verdicts=check.get("verdicts", []),
                method=check["method"],
                cached=False,
                elapsedMs=int((time.perf_counter() - t_start) * 1000),
            )

            if check["passed"]:
                best = record
                break

            # 记录"历史最佳"：分数高者优先，其次优先非拒答
            if best is None or self._is_better(record, best):
                best = record

        total_ms = int((time.perf_counter() - t_start) * 1000)
        result = self._shape(best, attempts, trace, total_ms, top_k)
        result["cache_served_ms"] = total_ms

        # ---- 写缓存 ----
        # 只存「校验通过 + 非拒答 + 有分数」的答案：否则等于把一次坏运气
        # 复制成两小时的坏运气（详见 src/answer_cache.py 的模块注释）。
        if key is not None:
            ok, reason = self._cacheable(result)
            result["cache_reason"] = None if ok else reason
            if ok:
                self.cache.set(key, self.kb_id, result)  # type: ignore[union-attr]
        elif self.cache is None:
            result["cache_reason"] = "disabled"
        else:
            # 请求要求绕过（use_cache=False）或指纹取不到——两种都不写缓存
            result["cache_reason"] = "bypassed"
        return result

    def query(
        self,
        question: str,
        top_k: int | None = None,
        history: Sequence[dict] | None = None,
        use_rerank: bool | None = None,
        use_cache: bool = False,
    ) -> dict[str, Any]:
        """
        同步入口（评测脚本、旧代码兼容）。

        use_cache 默认 **False**：这条路径主要给评测与批处理用，
        评测必须量真实成本——命中缓存会让「通过率不变、耗时暴跌」这种
        假进步混进报告（ADR-050）。
        """
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(
                self.aquery(question, top_k, history, use_rerank, use_cache=use_cache)
            )

        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(
                lambda: asyncio.run(
                    self.aquery(question, top_k, history, use_rerank, use_cache=use_cache)
                )
            ).result()

    # ------------------------------------------------------------------
    # 缓存
    # ------------------------------------------------------------------

    def _cache_key(
        self,
        question: str,
        top_k: int,
        use_rerank: bool,
        history: Sequence[dict] | None,
    ) -> str | None:
        """
        算缓存 key。任一前提不满足就返回 None（= 本次不碰缓存）。

        指纹取不到时也不缓存而不是抛错：缓存是加速手段，
        它坏掉最多是慢一点，绝不能让查询因此失败。
        """
        if self.cache is None or self.fingerprint_fn is None:
            return None
        try:
            fp = self.fingerprint_fn()
        except Exception as e:  # noqa: BLE001
            logger.debug("缓存指纹获取失败，本次不使用缓存: %s", e)
            return None
        return cache_key(
            kb_id=self.kb_id,
            fingerprint=fp,
            question=question,
            top_k=top_k,
            use_rerank=use_rerank,
            history_sig=history_signature(history),
        )

    @staticmethod
    def _cacheable(result: dict) -> tuple[bool, str]:
        """能不能存。返回 (可否, 不能的原因)，原因会回给前端便于排查「为什么没缓存」。"""
        status = str(result.get("status"))
        if status != "ok":
            return False, f"status={status}"
        if result.get("is_refusal"):
            return False, "refusal"
        if result.get("faithfulness") is None:
            return False, "no_faithfulness"
        return True, ""

    async def _serve_cached(
        self,
        payload: dict[str, Any],
        *,
        age_ms: int,
        t_start: float,
        on_step: StepCallback | None,
        on_answer: AnswerCallback | None,
    ) -> dict[str, Any]:
        """
        把缓存里的结果「回放」成一次正常查询的事件流。

        为什么还要推 draft / verified 而不是直接返回：
          SSE 的消费者（前端）只认这套事件协议。缓存命中如果省掉事件，
          前端会一直停在「正在检索…」——省掉的是算力，不该顺带改协议。
        """
        served = int((time.perf_counter() - t_start) * 1000)
        answer = str(payload.get("answer", ""))
        chunks = payload.get("chunks", [])

        await self._emit(
            on_step,
            key="cache",
            title="命中缓存",
            status="success",
            detail=(
                f"相同问题 {self._fmt_age(age_ms)}内已回答过，直接复用已校验结果"
                "（未重新检索与生成）"
            ),
            elapsedMs=served,
        )
        await self._emit_answer(
            on_answer,
            kind="draft",
            attempt=0,
            answer=answer,
            chunks=chunks,
            chars=len(answer),
            cites=len(chunks),
            cached=True,
            cache_age_ms=age_ms,
            elapsedMs=served,
        )
        await self._emit_answer(
            on_answer,
            kind="verified",
            attempt=0,
            faithfulness=payload.get("faithfulness"),
            faithfulness_applicable=payload.get("faithfulness_applicable", True),
            passed=str(payload.get("status")) == "ok",
            is_refusal=payload.get("is_refusal", False),
            refusal_reason=payload.get("refusal_reason", ""),
            hallucinations=payload.get("hallucinations", []),
            verdicts=payload.get("verdicts", []),
            method=payload.get("grounding_method", ""),
            cached=True,
            cache_age_ms=age_ms,
            elapsedMs=served,
        )

        result = dict(payload)
        result["cached"] = True
        result["cache_age_ms"] = age_ms
        result["cache_served_ms"] = served
        result["cache_original_query_time_ms"] = int(payload.get("query_time_ms") or 0)
        result["cache_ttl_s"] = int(self.cache.ttl_s) if self.cache else 0
        result["cache_reason"] = None
        # trace 必须说清「这一条不是现跑的」。原样回放旧 trace 会让回看的人
        # 以为检索、生成、校验刚刚都跑过——那是另一种形式的假账。
        result["trace"] = [
            {"stage": "cache", "hit": True, "age_ms": age_ms, "served_ms": served}
        ]
        # query_time_ms 保持**原始计算成本**，不改成这次的 2ms：
        # 缓存不该让耗时指标变漂亮，否则下次分不清「真变快了」还是「被缓存糊住了」。
        return result

    @staticmethod
    def _fmt_age(age_ms: int) -> str:
        sec = max(0, age_ms // 1000)
        if sec < 60:
            return f"{sec} 秒"
        if sec < 3600:
            return f"{sec // 60} 分钟"
        return f"{sec / 3600:.1f} 小时"

    # ------------------------------------------------------------------
    # 进度上报
    # ------------------------------------------------------------------

    @staticmethod
    async def _emit(on_step: StepCallback | None, **payload: Any) -> None:
        """
        上报一个步骤状态。

        三个约束：
          - 不传回调 = 零开销（普通 REST 查询不付这份钱）
          - 回调可以是同步也可以是异步（SSE 端点用同步 put_nowait）
          - 回调抛异常一律吞掉：进度是观测量，不能反过来影响被观测的查询
        """
        if on_step is None:
            return
        try:
            ret = on_step(payload)
            if inspect.isawaitable(ret):
                await ret
            # 步骤日志：前端「思考链」看到的耗时，后端必须有一份同源可核对的数据，
            # 否则验收时只能拿前端的数字自证（前端说 1.9s，日志里查不到出处）。
            # 只在有回调时打：普通 REST 查询不产生这些行。
            # 用 loguru（get_logger）而非标准 logging：标准 logging 未被接管，
            # 打出来是 `INFO:src.pipeline:` 这种无时间戳的裸格式，没法与请求日志对齐。
            from .logging_config import get_logger

            elapsed = payload.get("elapsedMs")
            get_logger().info(
                "[step] {} {} {} {}",
                payload.get("key", "-"),
                payload.get("status", "-"),
                f"{elapsed}ms" if elapsed is not None else "start",
                payload.get("title", ""),
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("进度回调失败，已忽略: %s", e)

    @staticmethod
    async def _emit_answer(on_answer: AnswerCallback | None, **payload: Any) -> None:
        """
        上报答案事件（draft / verified）。

        与 _emit 同一套约束：不传零开销、同步异步都收、异常一律吞掉。
        额外打一行日志——「首答可见时刻」是这次改造的核心指标，
        验收时要能从后端日志核对，而不是只信前端自报的数字。
        """
        if on_answer is None:
            return
        try:
            ret = on_answer(payload)
            if inspect.isawaitable(ret):
                await ret

            from .logging_config import get_logger

            log = get_logger()
            # 缓存命中的日志要和真实生成分开：否则日志里看到一条「draft 3ms」，
            # 事后没人分得清那是缓存还是真的 3ms 就生成完了。
            if payload.get("cached"):
                if payload.get("kind") == "draft":
                    log.info(
                        "[cache] 命中缓存 age={}ms {} 字 {} 个引用",
                        payload.get("cache_age_ms", 0),
                        payload.get("chars", 0),
                        payload.get("cites", 0),
                    )
                return

            if payload.get("kind") == "draft":
                log.info(
                    "[answer] draft#{} {}ms {} 字 {} 个引用",
                    payload.get("attempt", 0),
                    payload.get("elapsedMs", 0),
                    payload.get("chars", 0),
                    payload.get("cites", 0),
                )
            else:
                log.info(
                    "[answer] verified#{} {}ms faithfulness={} passed={} refusal={}",
                    payload.get("attempt", 0),
                    payload.get("elapsedMs", 0),
                    payload.get("faithfulness"),
                    payload.get("passed"),
                    payload.get("is_refusal"),
                )
        except Exception as e:  # noqa: BLE001
            logger.debug("答案回调失败，已忽略: %s", e)

    @staticmethod
    def _shape_chunks(chunks: Sequence[dict]) -> list[dict[str, Any]]:
        """
        片段对外形状。

        draft 事件与 final 必须共用这一份口径：否则前端在 draft 阶段点开引用
        看到的字段和 final 之后不一样，会出现「同一批片段前后排版变了」。
        score 保持 None 原样透传——RRF 只看名次，本来就没有可比的相似度分数，
        在这里兜底成 0 会被前端算成「相关性 0%」（ADR-009）。
        """
        return [
            {
                "text": c.get("text", ""),
                "source": c.get("source", ""),
                "score": c.get("score"),
                "from": c.get("from", ""),
                "chunk_id": c.get("chunk_id", ""),
                "matched_by": c.get("matched_by", []),
                "rank": c.get("rank"),
            }
            for c in chunks
        ]

    @staticmethod
    def _ground_detail(check: dict) -> str:
        faith = check.get("faithfulness")
        details = check.get("details") or {}
        route = details.get("verification_route")
        if check.get("is_refusal"):
            return "资料中未找到可支撑该问题的内容，按规则拒答"
        if check.get("passed"):
            if faith is None:
                return "未抽取出事实性断言，无需打分"
            if route == "fast":
                # 快校要如实说「跳过了 LLM」：底栏只写「可信度 100%」会让人以为
                # 也走了逐句 NLI，那是另一种假账（ADR-051）
                return f"断言均可逐字比对原文（覆盖率达标），跳过 LLM 校验（可信度 {faith:.0%}）"
            if route == "cite_align":
                # 同理：引用对齐也没调 LLM，但它的依据比整段快校更强——每条断言
                # 都落在自己标注的片段上，所以要说出「按引用核对」而不是笼统的「跳过」
                return f"断言均与引用片段逐字对齐（数字/方向一致），跳过 LLM 校验（可信度 {faith:.0%}）"
            return f"全部断言均有原文支撑（可信度 {faith:.0%}）"
        bad = len(check.get("hallucinations") or [])
        score = "未校验" if faith is None else f"可信度 {faith:.0%}"
        return f"{bad} 条断言缺少原文支撑（{score}），将触发重检索"

    # ------------------------------------------------------------------
    # 重检索的关键词改写
    # ------------------------------------------------------------------

    async def _refine_keywords(
        self,
        question: str,
        failed_claims: list[str],
        chunks: Sequence[dict],
    ) -> dict[str, Any]:
        """
        为下一次检索生成新的线索。

        有 LLM：让它从"问题 + 失败断言 + 已召回片段"里提炼检索词并给纠正指令；
        无 LLM：用分词从问题与失败断言里抽词，并把失败断言直接作为纠正指令。

        无论哪条路，返回的 keywords 都不会是空的（除非问题本身没有有效词），
        这样重检索至少能改变召回路径。
        """
        fallback = self._fallback_refine(question, failed_claims)

        if self._llm_call is None:
            return fallback

        prompt = f"""你在为一个检索系统设计第二次检索线索。

用户问题：{question}

上一次已召回但仍未能支撑答案的断言：
{chr(10).join('- ' + c for c in failed_claims[:5]) or '（无，可能是资料不足）'}

已召回片段摘要：
{chr(10).join('- ' + (c.get('text','')[:80]).replace(chr(10), ' ') for c in list(chunks)[:3]) or '（无）'}

请输出 JSON：
{{"keywords": ["3到6个中文检索关键词或实体名"], "instruction": "给生成模型的一句纠正指令"}}
要求：
- keywords 要指向能回答问题的实体、指标、时间、专有名词
- 不要重复用户原句，要换成更具体的词
- instruction 针对上次失败点，例如数字无依据时要求"只引用资料原文数字"
只输出 JSON。"""

        try:
            raw = await self._llm_call(
                [
                    {"role": "system", "content": "你只输出严格 JSON。"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.0,
                max_tokens=400,
            )
            data = GroundingChecker._parse_json(raw)
            keywords = [str(k).strip() for k in data.get("keywords", []) if str(k).strip()]
            instruction = str(data.get("instruction", "")).strip()
            if not keywords:
                return fallback
            return {
                "hl_keywords": keywords[:6],
                "ll_keywords": keywords[:6],
                "instruction": instruction or fallback["instruction"],
                "source": "llm",
            }
        except Exception as e:
            logger.debug("关键词改写失败，使用兜底策略: %s", e)
            return fallback

    def _fallback_refine(self, question: str, failed_claims: list[str]) -> dict[str, Any]:
        from .rag.chunking import tokenize

        # 从"失败断言"里抽词更有价值：这些是模型编出来但资料里没有的表述
        pool = " ".join(failed_claims) if failed_claims else question
        words = [w for w in tokenize(pool) if len(w) >= 2]

        seen: set[str] = set()
        keywords: list[str] = []
        for w in words:
            if w in seen:
                continue
            seen.add(w)
            keywords.append(w)
            if len(keywords) >= 6:
                break

        if not keywords:
            keywords = [question.strip()[:20]]

        instruction = (
            "上一次回答中的以下内容在资料中没有依据："
            + "；".join(failed_claims[:3])
            + "。请删除或改为资料中明确陈述的内容，数字必须与资料原文完全一致。"
            if failed_claims
            else "资料可能不足，请只回答资料能直接支持的内容。"
        )
        return {
            "hl_keywords": keywords,
            "ll_keywords": keywords,
            "instruction": instruction,
            "source": "rule",
        }

    # ------------------------------------------------------------------
    # 结果整形
    # ------------------------------------------------------------------

    @staticmethod
    def _faithfulness_key(record: dict) -> float:
        """
        None（不适用）不参与「谁更可信」比较，按最低处理。

        注意这是**排序内部**的折算，不是对外语义：对外仍然是 None，
        因为把「没打分」写成「0 分」会让聚合均值被错误拉低（ADR-024）。
        """
        v = record.get("faithfulness")
        return -1.0 if v is None else float(v)

    @classmethod
    def _is_better(cls, a: dict, b: dict) -> bool:
        if a["is_refusal"] != b["is_refusal"]:
            return not a["is_refusal"]  # 非拒答永远优于拒答
        return cls._faithfulness_key(a) > cls._faithfulness_key(b)

    def _cache_fields(self) -> dict[str, Any]:
        """
        缓存相关字段的默认值（未命中时的形态）。

        一次性铺满所有字段而不是「有就带」：前端与 API 消费者拿到的是
        形状稳定的 JSON，不需要为「这个字段有时存在有时不存在」写分支。
        """
        return {
            "cached": False,
            "cache_age_ms": None,
            "cache_served_ms": None,
            "cache_original_query_time_ms": None,
            "cache_ttl_s": int(self.cache.ttl_s) if self.cache else 0,
            "cache_reason": "disabled" if self.cache is None else None,
        }

    def _shape(
        self,
        best: dict | None,
        attempts: list[dict],
        trace: list[dict],
        total_ms: int,
        top_k: int,
    ) -> dict[str, Any]:
        if best is None:  # 理论不可达，防御
            return {
                "answer": "",
                "chunks": [],
                "faithfulness": None,
                "faithfulness_applicable": False,
                "hallucinations": [],
                "is_refusal": True,
                "refusal_reason": "no_attempt",
                "details": {},
                "retries": 0,
                "query_time_ms": total_ms,
                "status": "error",
                "warning": "查询未产生结果",
                "reranked": False,
                "reranker": "none",
                "rerank_ms": 0,
                "rerank_degrade": None,
                "trace": trace,
                **self._cache_fields(),
            }

        check = best["check"]
        passed = check["passed"]
        is_refusal = check["is_refusal"]

        if passed:
            status = "ok"
            warning = None
        elif is_refusal:
            status = "refusal_exhausted"
            warning = f"经 {self.max_retries} 次重检索，知识库中仍未找到可支撑答案的内容"
        elif check["faithfulness"] is None:
            # 不是拒答、但也抽不出可校验的断言（例如只有客套话）：
            # 这种「无法校验」和「校验不通过」是两回事，提示要能区分
            status = "low_confidence"
            warning = "本次回答未能抽取出可校验的事实性断言，可信度未评估，请人工确认"
        else:
            status = "low_confidence"
            warning = (
                f"经 {self.max_retries} 次重检索，答案可信度仍为 "
                f"{check['faithfulness']:.2f}（阈值 {self.checker.threshold}），请谨慎参考"
            )

        chunks = self._shape_chunks(best["chunks"])

        return {
            "answer": best["answer"],
            "chunks": chunks,
            "faithfulness": check["faithfulness"],
            # None 表示「不适用」而不是「0 分」（ADR-024）：
            # 拒答 / 无可校验断言时压根没打分，前端应显示「未校验」而非 0%
            "faithfulness_applicable": check.get("faithfulness_applicable", True),
            "grounding_method": check["method"],
            # 校验走的是哪条路：llm=逐句 NLI，fast=规则快校（没调 LLM），
            # fallback=本想调 LLM 但失败了，skipped=拒答/无断言。前端据此如实标注
            "verification_route": check.get("details", {}).get("verification_route"),
            "hallucinations": check["hallucinations"],
            "verdicts": check.get("verdicts", []),
            "is_refusal": is_refusal,
            "refusal_reason": check.get("refusal_reason", ""),
            "details": check.get("details", {}),
            "retries": len(attempts) - 1,
            # 本次最终答案实际走的检索形态：让前端能说清「这题开没开重排」
            "reranked": best["retrieval_meta"].get("reranked", False),
            "reranker": best["retrieval_meta"].get("reranker", "none"),
            "rerank_ms": best["retrieval_meta"].get("rerank_ms", 0),
            "rerank_degrade": best["retrieval_meta"].get("rerank_degrade"),
            "attempts": [
                {
                    "attempt": a["attempt"],
                    "faithfulness": a["faithfulness"],
                    "is_refusal": a["is_refusal"],
                    "passed": a["passed"],
                    "retrieval": {
                        k: a["retrieval_meta"].get(k)
                        for k in ("mode", "top_k", "graph_hits", "bm25_hits", "reranked")
                    },
                }
                for a in attempts
            ],
            "query_time_ms": total_ms,
            "status": status,
            "warning": warning,
            "trace": trace,
            **self._cache_fields(),
        }
