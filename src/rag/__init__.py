"""
检索层（Retrieval Layer）

这一层只负责"找到相关片段"，不做生成、不做校验：

    chunking    切片与分词（BM25 / 重排共用同一份片段，保证可引用）
    bm25_store  关键词索引：磁盘持久化 + 内存缓存 + 线程安全
    fusion      多路召回融合（RRF）
    rerank      交叉编码器精排（可关闭，失败自动降级）
    hybrid      编排：召回 → 融合 → 精排

设计原则：
  - 与 MiniRAG 解耦：MiniRAG 只提供"语义/图召回"一种通道，其余能力在本层补齐
  - 任何可选组件（jieba / reranker）缺失都必须能降级运行，不允许因此启动失败
"""

from .chunking import Chunk, TextChunker, chunk_text, tokenize
from .bm25_store import Bm25Store
from .fusion import rrf_fuse
from .hybrid import HybridRetriever

__all__ = [
    "Chunk",
    "TextChunker",
    "chunk_text",
    "tokenize",
    "Bm25Store",
    "rrf_fuse",
    "HybridRetriever",
]
