"""
============================================================================
混合检索模块：MiniRAG 图检索 + BM25 关键词检索 + RRF 重排序
============================================================================

为什么需要混合检索？

  纯图/向量检索擅长语义匹配，但对"精确匹配"效果差。
  比如用户搜 "合同编号 HT-2025-0012"，向量检索可能返回一堆合同文档，
  但不一定把 HT-2025-0012 那条排第一名。
  BM25 关键词检索能弥补这一点——它看的是"这个词出现了几次、在哪些文档里"。

架构：
  用户问题
    ├──→ engine.retrieve() → MiniRAG 图检索（语义）──┐
    ├──→ BM25 关键词检索（精确匹配） ──────────────────┤
                                                       ├──→ RRF 融合 → Top-K
============================================================================
"""

from typing import List, Dict, Any, Optional
from rank_bm25 import BM25Okapi
import numpy as np
import re


# ============================================================================
# 文本分块（给 BM25 用，与 MiniRAG 的切片粒度对齐）
# ============================================================================

def chunk_text(text: str, chunk_size: int = 300, overlap: int = 50) -> List[str]:
    """
    把文档切成小块，供 BM25 建索引。

    MiniRAG 内部用自己的 token-level chunking，我们在这做字符级切片。
    BM25 不依赖 embedding，所以粒度有点差异不影响融合效果。
    """
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        # 尽量在句号、换行处断
        if end < len(text):
            for sep in ["\n", "。", "；", "，", " "]:
                pos = text.rfind(sep, start, end)
                if pos > start + chunk_size // 2:
                    end = pos + 1
                    break
        chunks.append(text[start:end])
        start = end - overlap
    return chunks


# ============================================================================
# 中文分词（带 fallback）
# ============================================================================

def tokenize(text: str) -> List[str]:
    """中文分词"""
    try:
        import jieba
        return list(jieba.cut(text))
    except ImportError:
        return list(text)


# ============================================================================
# 混合检索器
# ============================================================================

class HybridSearch:
    """
    混合检索器

    使用方式：
        hs = HybridSearch()
        hs.build_from_documents(engine.get_documents_for_bm25())
        results = hs.search(engine, "合同编号 HT-2025-0012", top_k=5)
    """

    def __init__(self):
        self._bm25: Optional[BM25Okapi] = None
        self._chunks: List[str] = []              # chunk 文本
        self._chunk_sources: List[str] = []        # 每个 chunk 的来源文档名

    # ---------- BM25 索引构建 ----------

    def build_from_documents(self, documents: Dict[str, str]) -> int:
        """
        从 engine 获取的文档字典构建 BM25 索引

        参数:
            documents: {"source_name": "全文内容", ...}

        返回:
            BM25 索引中的 chunk 总数
        """
        self._chunks = []
        self._chunk_sources = []

        for source, text in documents.items():
            doc_chunks = chunk_text(text)
            for chunk in doc_chunks:
                self._chunks.append(chunk)
                self._chunk_sources.append(source)

        if self._chunks:
            tokenized = [tokenize(c) for c in self._chunks]
            self._bm25 = BM25Okapi(tokenized)

        return len(self._chunks)

    @property
    def is_ready(self) -> bool:
        return self._bm25 is not None and len(self._chunks) > 0

    # ---------- 混合检索 ----------

    def search(
        self,
        engine,  # RAGEngine
        question: str,
        top_k: int = 5,
        graph_weight: float = 0.6,
        bm25_weight: float = 0.4,
    ) -> List[Dict[str, Any]]:
        """
        混合检索：图检索 + BM25 → RRF 融合

        返回:
            [
                {"text": "...", "source": "report.txt", "score": 0.92, "from": "graph"},
                ...
            ]
        """

        # 1. MiniRAG 图语义检索
        graph_results = engine.retrieve(question, top_k=top_k * 2)

        # 2. BM25 关键词检索
        bm25_results = self._bm25_search(question, top_k=top_k * 2)

        # 3. RRF 重排序
        merged = self._rrf_fusion(
            graph_results,
            bm25_results,
            graph_weight=graph_weight,
            bm25_weight=bm25_weight,
            top_k=top_k,
        )

        return merged

    # ---------- 内部方法 ----------

    def _bm25_search(self, question: str, top_k: int) -> List[Dict[str, Any]]:
        """BM25 关键词检索"""
        if self._bm25 is None or not self._chunks:
            return []

        tokenized_query = tokenize(question)
        scores = self._bm25.get_scores(tokenized_query)

        # 取 top_k
        top_indices = np.argsort(scores)[::-1][:top_k]

        results = []
        for idx in top_indices:
            if scores[idx] > 0:
                results.append({
                    "text": self._chunks[idx],
                    "source": self._chunk_sources[idx],
                    "score": float(scores[idx]),
                    "from": "bm25",
                    "index": int(idx),
                })
        return results

    def _rrf_fusion(
        self,
        list_a: List[Dict],
        list_b: List[Dict],
        graph_weight: float,
        bm25_weight: float,
        top_k: int,
    ) -> List[Dict]:
        """
        RRF（Reciprocal Rank Fusion）重排序

        原理：
          RRF_score = graph_weight / (K + rank_graph) + bm25_weight / (K + rank_bm25)

        每条结果按在两个来源中的排名加权求和，不需要训练，学术界验证有效。
        """
        K = 60  # RRF 平滑常数

        # 以 text 前 120 个字符作为去重 key
        def make_key(text: str) -> str:
            # 去掉空格和换行再比较，做模糊去重
            cleaned = re.sub(r'\s+', '', text)[:120]
            return cleaned

        merged: Dict[str, Dict] = {}

        for rank, item in enumerate(list_a, start=1):
            key = make_key(item.get("text", ""))
            merged[key] = {
                **item,
                "_graph_rank": rank,
                "_bm25_rank": float("inf"),
                "from": "graph",
            }

        for rank, item in enumerate(list_b, start=1):
            key = make_key(item.get("text", ""))
            if key in merged:
                merged[key]["_bm25_rank"] = rank
                merged[key]["from"] = "both"  # 双路都召回 → 高置信
            else:
                merged[key] = {
                    **item,
                    "_graph_rank": float("inf"),
                    "_bm25_rank": rank,
                    "from": "bm25",
                }

        # 计算 RRF 分数
        for item in merged.values():
            graph_rrf = graph_weight / (K + item["_graph_rank"])
            bm25_rrf = bm25_weight / (K + item["_bm25_rank"])
            item["score"] = round(graph_rrf + bm25_rrf, 4)

        # 排序
        sorted_items = sorted(
            merged.values(),
            key=lambda x: x["score"],
            reverse=True,
        )

        # 清理内部字段
        for item in sorted_items:
            item.pop("_graph_rank", None)
            item.pop("_bm25_rank", None)

        return sorted_items[:top_k]
