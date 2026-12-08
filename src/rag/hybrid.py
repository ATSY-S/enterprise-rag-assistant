"""
混合检索编排：语义/图召回 + 关键词召回 → RRF 融合 → 可选精排

这一层是"检索"的唯一入口。上层（pipeline）只调 `retrieve()`，
不关心底下是 MiniRAG 还是 BM25，也不关心重排有没有开。

调用链：
    question
      ├─ engine.retrieve(mode=mini, hl/ll_keywords=...)   → 图/语义召回（宽）
      ├─ bm25.search()                                    → 关键词召回（宽）
      ├─ rrf_fuse()                                       → 合并去重 + 排序
      └─ reranker.rerank()                                → 精排（窄，可选）

`hl_keywords` / `ll_keywords` 是为"真重检索"准备的能力：
MiniRAG 的 QueryParam 原生支持注入关键词，重试时我们可以把改写后的
关键词灌进去，让图召回走一条不同的路径——而不是把同一个问题再问一遍。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from ..config import Settings, get_settings
from .fusion import rrf_fuse
from .rerank import BaseReranker, NoopReranker

logger = logging.getLogger(__name__)


class HybridRetriever:
    def __init__(
        self,
        engine,
        bm25_store,
        settings: Settings | None = None,
        reranker: BaseReranker | None = None,
    ):
        self.engine = engine
        self.bm25 = bm25_store
        self.settings = settings or get_settings()

        if reranker is None:
            from .rerank import get_reranker

            reranker = get_reranker(
                self.settings.rerank_enabled, self.settings.rerank_model
            )
        self.reranker = reranker

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------

    def retrieve(
        self,
        question: str,
        top_k: int | None = None,
        recall_multiplier: int | None = None,
        mode: str = "mini",
        hl_keywords: list[str] | None = None,
        ll_keywords: list[str] | None = None,
        use_rerank: bool | None = None,
    ) -> dict[str, Any]:
        """同步检索，返回 {"chunks": [...], "meta": {...}}。"""
        t0 = time.perf_counter()

        top_k = top_k or self.settings.retrieve_top_k
        multiplier = recall_multiplier or self.settings.recall_multiplier
        recall_k = max(top_k * multiplier, top_k)

        # 1) 图 / 语义召回
        t_graph = time.perf_counter()
        graph_items = self._safe_graph_retrieve(
            question, recall_k, mode, hl_keywords, ll_keywords
        )
        graph_ms = int((time.perf_counter() - t_graph) * 1000)

        # 2) 关键词召回
        t_bm25 = time.perf_counter()
        bm25_items = self._safe_bm25_retrieve(question, recall_k)
        bm25_ms = int((time.perf_counter() - t_bm25) * 1000)

        # 3) 融合（+ 可选精排）
        fused = self._fuse_and_rerank(
            question, graph_items, bm25_items, top_k, use_rerank
        )

        return {
            "chunks": fused["chunks"],
            "meta": {
                "mode": mode,
                "top_k": top_k,
                "recall_k": recall_k,
                "graph_hits": len(graph_items),
                "bm25_hits": len(bm25_items),
                "reranker": self.reranker.name,
                "reranked": fused["reranked"],
                "rerank_ms": fused["rerank_ms"],
                "rerank_degrade": fused["degrade"],
                "graph_ms": graph_ms,
                "bm25_ms": bm25_ms,
                "retrieve_ms": int((time.perf_counter() - t0) * 1000),
                "hl_keywords": hl_keywords or [],
                "ll_keywords": ll_keywords or [],
            },
        }

    async def aretrieve(
        self,
        question: str,
        top_k: int | None = None,
        recall_multiplier: int | None = None,
        mode: str = "mini",
        hl_keywords: list[str] | None = None,
        ll_keywords: list[str] | None = None,
        use_rerank: bool | None = None,
    ) -> dict[str, Any]:
        """
        异步检索。

        MiniRAG 底层是同步阻塞的（内部 run_until_complete），所以在
        FastAPI 里必须丢进线程池，否则会卡住整个事件循环——这正是
        原实现最严重的并发问题之一。
        """
        import asyncio

        t0 = time.perf_counter()

        top_k = top_k or self.settings.retrieve_top_k
        multiplier = recall_multiplier or self.settings.recall_multiplier
        recall_k = max(top_k * multiplier, top_k)

        t_graph = time.perf_counter()
        graph_items = await self._safe_agraph_retrieve(
            question, recall_k, mode, hl_keywords, ll_keywords
        )
        graph_ms = int((time.perf_counter() - t_graph) * 1000)

        t_bm25 = time.perf_counter()
        bm25_items = await asyncio.to_thread(self._safe_bm25_retrieve, question, recall_k)
        bm25_ms = int((time.perf_counter() - t_bm25) * 1000)

        # 重排是 CPU 密集的同步计算，同样不能占用事件循环
        fused = await asyncio.to_thread(
            self._fuse_and_rerank, question, graph_items, bm25_items, top_k, use_rerank
        )

        return {
            "chunks": fused["chunks"],
            "meta": {
                "mode": mode,
                "top_k": top_k,
                "recall_k": recall_k,
                "graph_hits": len(graph_items),
                "bm25_hits": len(bm25_items),
                "reranker": self.reranker.name,
                "reranked": fused["reranked"],
                "rerank_ms": fused["rerank_ms"],
                "rerank_degrade": fused["degrade"],
                "graph_ms": graph_ms,
                "bm25_ms": bm25_ms,
                "retrieve_ms": int((time.perf_counter() - t0) * 1000),
                "hl_keywords": hl_keywords or [],
                "ll_keywords": ll_keywords or [],
            },
        }

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _safe_graph_retrieve(
        self,
        question: str,
        recall_k: int,
        mode: str,
        hl_keywords: list[str] | None,
        ll_keywords: list[str] | None,
    ) -> list[dict]:
        """单路失败不能拖垮整个检索：图检索挂了还有 BM25。"""
        try:
            return self.engine.retrieve(
                question,
                top_k=recall_k,
                mode=mode,
                hl_keywords=hl_keywords,
                ll_keywords=ll_keywords,
            )
        except Exception:
            return []

    async def _safe_agraph_retrieve(
        self,
        question: str,
        recall_k: int,
        mode: str,
        hl_keywords: list[str] | None,
        ll_keywords: list[str] | None,
    ) -> list[dict]:
        import asyncio

        try:
            return await self.engine.aretrieve(
                question,
                top_k=recall_k,
                mode=mode,
                hl_keywords=hl_keywords,
                ll_keywords=ll_keywords,
            )
        except Exception:
            return []

    def _safe_bm25_retrieve(self, question: str, recall_k: int) -> list[dict]:
        try:
            return self.bm25.search(question, top_k=recall_k)
        except Exception:
            return []

    def _ensure_reranker(self) -> None:
        """
        按需加载重排模型。

        为什么不在构造时加载：一次重排在这台机器上要 ~4.9s（ADR-013），
        把 1.1GB 权重和这份延迟摊到每个请求上是不可接受的。
        所以构造时只拿到 Noop，等到真有 high_precision 请求才拉起模型；
        `get_reranker` 内部有进程级单例 + 失败缓存，失败后不会每次重试下载。
        """
        if not isinstance(self.reranker, NoopReranker):
            return
        if not self.settings.rerank_allowed:
            return

        from .rerank import get_reranker

        self.reranker = get_reranker(True, self.settings.rerank_model)

    def _fuse_and_rerank(
        self,
        question: str,
        graph_items: list[dict],
        bm25_items: list[dict],
        top_k: int,
        use_rerank: bool | None,
    ) -> dict[str, Any]:
        s = self.settings

        # 是否想做重排：请求级开关优先，未指定则跟随全局默认
        want = s.rerank_enabled if use_rerank is None else bool(use_rerank)
        if want:
            self._ensure_reranker()

        # 重排可用 = 拿到的是真实重排器（Noop 说明被关闭、不可用或加载失败）
        available = not isinstance(self.reranker, NoopReranker)
        rerank_on = want and available

        degrade = None
        if want and not available:
            if not s.rerank_allowed:
                degrade = "not_allowed"
            else:
                degrade = getattr(self.reranker, "reason", "unavailable")

        # 精排时先多取候选，再让交叉编码器压到 top_k
        if rerank_on:
            fuse_k = min(max(top_k, s.rerank_recall_cap), max(top_k, 1) * 4)
        else:
            fuse_k = top_k

        fused = rrf_fuse(
            [
                ("graph", graph_items, s.graph_weight),
                ("bm25", bm25_items, s.bm25_weight),
            ],
            top_k=fuse_k,
            k=s.rrf_k,
        )

        if not fused:
            return {"chunks": [], "reranked": False, "rerank_ms": 0, "degrade": degrade}

        if rerank_on:
            t_rerank = time.perf_counter()
            try:
                chunks = self.reranker.rerank(question, fused, top_k)
                return {
                    "chunks": chunks,
                    "reranked": True,
                    "rerank_ms": int((time.perf_counter() - t_rerank) * 1000),
                    "degrade": None,
                }
            except Exception as e:
                # 重排运行期异常也要降级，不能把查询打挂
                logger.warning("重排执行失败，返回融合结果: %s", e)
                return {
                    "chunks": fused[:top_k],
                    "reranked": False,
                    "rerank_ms": int((time.perf_counter() - t_rerank) * 1000),
                    "degrade": f"runtime_error:{type(e).__name__}",
                }

        return {"chunks": fused[:top_k], "reranked": False, "rerank_ms": 0, "degrade": degrade}
