"""
兼容层 —— 已废弃，仅为不破坏旧代码（tests/test_engine.py 等）而保留。

真正实现已经迁到 src/rag/：
    chunking / bm25_store / fusion / rerank / hybrid

旧类 `HybridSearch` 保留了原来的用法：
    hs = HybridSearch()
    hs.build_from_documents({"a.txt": "..."})     # 返回 chunk 数
    hs.search(engine, "问题", top_k=5)

差异：BM25 索引现在落在一个临时目录（可传 index_dir 指定），
生产路径不应再走这里，直接用 HybridRetriever + engine.bm25。
"""

from __future__ import annotations

import tempfile
from typing import Any, Dict, List, Optional

from .rag.bm25_store import Bm25Store
from .rag.chunking import chunk_text as _chunk_text_legacy
from .rag.chunking import tokenize as _tokenize
from .rag.fusion import rrf_fuse

__all__ = ["HybridSearch", "chunk_text", "tokenize"]


def chunk_text(text: str, chunk_size: int = 300, overlap: int = 50) -> List[str]:
    return _chunk_text_legacy(text, chunk_size, overlap)


def tokenize(text: str) -> List[str]:
    return _tokenize(text)


class HybridSearch:
    """旧接口适配器。"""

    def __init__(self, engine=None, index_dir: Optional[str] = None, **_):
        self.engine = engine
        self._index_dir = index_dir or tempfile.mkdtemp(prefix="bm25_compat_")
        self._store = Bm25Store(self._index_dir)

    # ---------- 索引 ----------

    def build_from_documents(self, documents: Dict[str, str]) -> int:
        """从 {source: text} 建索引，返回 chunk 总数。"""
        return self._store.replace_all(documents)

    @property
    def is_ready(self) -> bool:
        return self._store.is_ready

    # ---------- 检索 ----------

    def search(
        self,
        engine=None,
        question: str = "",
        top_k: int = 5,
        graph_weight: float = 0.6,
        bm25_weight: float = 0.4,
    ) -> List[Dict[str, Any]]:
        engine = engine or self.engine
        if engine is None:
            raise ValueError("HybridSearch.search 需要 engine 参数")

        graph_items = engine.retrieve(question, top_k=top_k * 2)
        bm25_items = self._store.search(question, top_k=top_k * 2)

        return rrf_fuse(
            [
                ("graph", graph_items, graph_weight),
                ("bm25", bm25_items, bm25_weight),
            ],
            top_k=top_k,
            k=60,
        )
