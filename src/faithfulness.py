"""
兼容层 —— 已废弃，仅为不破坏旧代码（main.py / tests / eval_platform）而保留。

真正实现已经迁到：
    src/grounding.py    事实验证（LLM NLI + 规则兜底）
    src/pipeline.py     校验 + 真重检索

旧类名 `FaithfulnessChecker` 仍可用，但语义已修正：
  - 不再把"数字字面匹配"当作结论，数字只作为规则兜底时的可疑信号
  - 不再使用 forward*0.5 + completeness*0.3 + info_weight*0.2 这种拍脑袋加权
  - 默认 use_llm=False（没有 LLM 可调时退化为规则），显式传入 llm_call 才启用 NLI
"""

from __future__ import annotations

import warnings

from .grounding import REFUSAL_PATTERNS, VERDICT_SCORE, GroundingChecker
from .rag.chunking import tokenize as _tokenize  # noqa: F401 (eval_platform 依赖)

__all__ = [
    "FaithfulnessChecker",
    "VerifiedQueryPipeline",
    "REFUSAL_PATTERNS",
    "VERDICT_SCORE",
    "_tokenize",
]


class FaithfulnessChecker(GroundingChecker):
    """兼容旧名字，默认走规则校验（不偷偷调用 LLM 花钱）。"""

    def __init__(self, threshold: float = 0.6, llm_call=None, use_llm: bool = False, **_):
        super().__init__(
            threshold=threshold,
            llm_call=llm_call,
            use_llm=use_llm,
        )


class VerifiedQueryPipeline:
    """
    兼容旧签名 VerifiedQueryPipeline(engine=..., hybrid_search=..., checker=...)

    内部换成新管道，检索直接使用 engine 自带的 BM25Store
    （旧参数 hybrid_search 自带的索引会被忽略——现在 BM25 只有一个真源）。
    """

    def __init__(self, engine=None, hybrid_search=None, checker=None, max_retries=2, **_):
        warnings.warn(
            "src.faithfulness.VerifiedQueryPipeline 已废弃，请改用 src.pipeline.VerifiedQueryPipeline",
            DeprecationWarning,
            stacklevel=2,
        )
        if engine is None:
            raise TypeError("VerifiedQueryPipeline 需要 engine 参数")

        from .generation import AnswerGenerator
        from .pipeline import VerifiedQueryPipeline as _NewPipeline
        from .rag.hybrid import HybridRetriever
        from .rag.rerank import NoopReranker

        retriever = HybridRetriever(
            engine,
            engine.bm25,
            reranker=NoopReranker("legacy_shim"),
        )
        self._inner = _NewPipeline(
            retriever=retriever,
            generator=AnswerGenerator(engine.acall_llm),
            checker=checker or FaithfulnessChecker(),
            llm_call=engine.acall_llm,
            max_retries=max_retries,
        )

    def query(self, question: str, top_k: int = 5, **kwargs):
        return self._inner.query(question, top_k=top_k, **kwargs)

    async def aquery(self, question: str, top_k: int = 5, **kwargs):
        return await self._inner.aquery(question, top_k=top_k, **kwargs)
