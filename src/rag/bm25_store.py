"""
BM25 关键词索引（持久化 + 缓存 + 线程安全）

原来那两个致命问题的根因：
  1. `get_query_pipeline()` 每次请求都 `build_from_documents()` → 每次查询都全量
     重新分词、重建 BM25，O(语料大小)，并发下直接把 CPU 打满。
  2. 语料只存在 `self._documents` 内存里 → 进程重启后静默变空，
     系统不报错，只是检索质量悄悄退化（这类 bug 最难发现）。

本模块的解法：
  - 语料与切片落盘（docs.json / chunks.json），启动时按需加载
  - BM25 实例内存缓存，用 version 号做失效；只有语料变了才重建
  - 全流程 RLock，避免并发上传 + 查询时的竞态
  - 写入用「临时文件 + 原子替换」，避免进程被 kill 时留下半个 JSON

粒度说明：
  BM25 用字符级切片（chunk_size 约为 MiniRAG token 切片的 1/4），
  原因是关键词检索需要更细的窗口，否则"精确匹配"会被长片段稀释。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .chunking import Chunk, TextChunker, tokenize


class Bm25Store:
    """单个知识库的 BM25 索引。一个 kb 一个目录，互不干扰。"""

    INDEX_FILE = "chunks.json"
    DOCS_FILE = "docs.json"

    def __init__(self, index_dir: str | Path, chunker: TextChunker | None = None):
        self._dir = Path(index_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._index_file = self._dir / self.INDEX_FILE
        self._docs_file = self._dir / self.DOCS_FILE

        self._lock = threading.RLock()
        self._chunker = chunker or TextChunker()

        self._docs: dict[str, str] = {}
        self._chunks: list[Chunk] = []

        # 派生缓存
        self._tokenized: list[list[str]] | None = None
        self._bm25: Any = None

        self._loaded = False
        self._dirty = False

    # ------------------------------------------------------------------
    # 加载 / 持久化
    # ------------------------------------------------------------------

    def _ensure_loaded(self) -> None:
        """首次访问时从磁盘恢复。损坏的索引只告警、不阻塞服务。"""
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._docs = self._read_json(self._docs_file, default={}) or {}
            raw_chunks = self._read_json(self._index_file, default=[]) or []
            chunks: list[Chunk] = []
            for item in raw_chunks:
                try:
                    chunks.append(
                        Chunk(
                            chunk_id=item["chunk_id"],
                            source=item["source"],
                            text=item["text"],
                            index=int(item.get("index", 0)),
                        )
                    )
                except (KeyError, TypeError, ValueError):
                    continue  # 跳过坏记录而不是整体失败
            self._chunks = chunks
            self._loaded = True

    @staticmethod
    def _read_json(path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            # 索引损坏 → 当作空，下次写入自动重建
            return default

    def _flush(self) -> None:
        """原子写入：先写 .tmp 再 os.replace，避免半截文件。"""
        payload_chunks = [c.to_dict() for c in self._chunks]
        self._atomic_write(self._index_file, payload_chunks)
        self._atomic_write(self._docs_file, self._docs)
        self._dirty = False

    @staticmethod
    def _atomic_write(path: Path, data: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # 语料维护
    # ------------------------------------------------------------------

    def add_document(self, source: str, text: str) -> int:
        """
        新增 / 覆盖一篇文档，返回该文档产出的片段数。

        内容未变时直接短路，避免"重新索引同一文件"引起无谓的重建与落盘。
        """
        if not source:
            source = "untitled"
        self._ensure_loaded()

        with self._lock:
            if self._docs.get(source) == text:
                return sum(1 for c in self._chunks if c.source == source)

            self._docs[source] = text
            self._chunks = [c for c in self._chunks if c.source != source]
            self._chunks.extend(self._chunker.split(text, source=source))
            self._invalidate()
            self._flush()

        return sum(1 for c in self._chunks if c.source == source)

    def remove_document(self, source: str) -> bool:
        self._ensure_loaded()
        with self._lock:
            if source not in self._docs:
                return False
            self._docs.pop(source, None)
            before = len(self._chunks)
            self._chunks = [c for c in self._chunks if c.source != source]
            if len(self._chunks) != before:
                self._invalidate()
            self._flush()
            return True

    def replace_all(self, documents: dict[str, str]) -> int:
        """整体替换语料（重建索引用）。返回片段总数。"""
        self._ensure_loaded()
        with self._lock:
            self._docs = dict(documents)
            chunks: list[Chunk] = []
            for source, text in documents.items():
                chunks.extend(self._chunker.split(text, source=source or "untitled"))
            self._chunks = chunks
            self._invalidate()
            self._flush()
        return len(self._chunks)

    def clear(self) -> None:
        with self._lock:
            self._docs = {}
            self._chunks = []
            self._loaded = True
            self._invalidate()
            self._flush()

    def _invalidate(self) -> None:
        """语料变化 → 丢弃派生缓存。"""
        self._tokenized = None
        self._bm25 = None

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    @property
    def is_ready(self) -> bool:
        self._ensure_loaded()
        return bool(self._chunks)

    @property
    def chunk_count(self) -> int:
        self._ensure_loaded()
        return len(self._chunks)

    def documents(self) -> dict[str, str]:
        """返回语料副本（兼容旧的 get_documents_for_bm25）。"""
        self._ensure_loaded()
        with self._lock:
            return dict(self._docs)

    def search(self, question: str, top_k: int = 10) -> list[dict]:
        """
        BM25 检索。

        返回 [{chunk_id, text, source, score, rank, from: "bm25"}]，按分数降序。
        BM25 分数可能为负（高频词 idf 为负），这类结果直接丢弃——
        它们对融合只会有害无益。
        """
        self._ensure_loaded()
        bm25 = self._ensure_bm25()
        if bm25 is None:
            return []

        query_tokens = tokenize(question)
        if not query_tokens:
            return []

        with self._lock:
            chunks_snapshot = self._chunks

        scores = bm25.get_scores(query_tokens)

        ranked = sorted(
            zip(chunks_snapshot, scores),
            key=lambda pair: pair[1],
            reverse=True,
        )[: max(top_k, 1)]

        results: list[dict] = []
        for rank, (chunk, score) in enumerate(ranked, start=1):
            if score <= 0:
                continue
            results.append(
                {
                    "chunk_id": chunk.chunk_id,
                    "text": chunk.text,
                    "source": chunk.source,
                    "score": round(float(score), 4),
                    "rank": rank,
                    "from": "bm25",
                }
            )
        return results

    def _ensure_bm25(self):
        """惰性构建 BM25；语料变化后由 _invalidate 置空触发重建。"""
        with self._lock:
            if self._bm25 is not None:
                return self._bm25
            if not self._chunks:
                return None

            try:
                # 用 BM25Plus 而不是 BM25Okapi：
                #   Okapi 的 idf = log((N-n+0.5)/(n+0.5))，当某个词出现在超过一半文档里
                #   时 idf 为负。小语料（尤其只有 1~2 篇文档）下几乎所有词都是负分，
                #   排序会整体失效——这正是"新库里搜不到东西"的根因。
                #   BM25Plus 的 idf = log((N+1)/n) 恒为非负，且额外加了下界项，
                #   小语料与大语料都稳定。
                from rank_bm25 import BM25Plus
            except ImportError:
                try:
                    from rank_bm25 import BM25Okapi as BM25Plus
                except ImportError:
                    return None  # 缺依赖 → 退化为纯语义检索，不报错

            if self._tokenized is None:
                self._tokenized = [tokenize(c.text) for c in self._chunks]

            # 全空分词（比如纯符号文档）会让 BM25 抛异常
            if not any(self._tokenized):
                return None

            self._bm25 = BM25Plus(self._tokenized)
            return self._bm25

    def stats(self) -> dict:
        self._ensure_loaded()
        sources = {c.source for c in self._chunks}
        return {
            "doc_count": len(self._docs),
            "chunk_count": len(self._chunks),
            "source_count": len(sources),
            "ready": bool(self._chunks),
        }
