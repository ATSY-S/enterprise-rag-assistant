"""
切片与分词

为什么切片要独立成模块？
  原来的问题是"两套切片各切各的"：MiniRAG 内部用 tiktoken 切一次，
  BM25 又用另一套字符规则切一次，两边片段对不上，引用（citation）就无法回溯。

  本模块只负责"给 BM25 / 重排用的那一套片段"，且**切片结果是确定性、可持久化的**：
  同一份文档永远切出同一批 chunk_id，这样索引落盘后重启仍可复用，引用也能稳定指向原文。

切片策略：
  1. 先按段落（空行）切，段落是天然的语义边界
  2. 段落超长再按中文句末标点（。！？；）切句
  3. 单句仍超长才硬切
  4. 相邻片段保留 overlap，避免答案被切在边界上

分词策略：
  jieba（精确模式）优先；不可用时退化为「中文二元组 + 英文/数字词」，
  比逐字切分对 BM25 更有效（逐字会让"合同"和"同合"这类无意义组合参与打分）。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable

# 中文句末 / 子句分隔符，按"从强到弱"排列
_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])")
_PARA_SPLIT = re.compile(r"\n\s*\n+")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_ASCII_WORD = re.compile(r"[A-Za-z0-9_]+(?:[.\-_][A-Za-z0-9_]+)*")

# 小节标题：Markdown 标题、中文序号标题（"一、"）、编号标题（"2.1 xxx"）
# 命中即视为"语义边界"——切片不允许跨越边界拼接，
# 否则会产出「上海机房 + 2023年度对比数据」这种一段话讲两件事的片段，
# 送进 LLM 只会误导生成，BM25 打分也会失真。
_SECTION_HEAD = re.compile(
    r"^\s*(?:#{1,6}\s|[一二三四五六七八九十百]+、|第[一二三四五六七八九十百]+[章节]|\d+(?:\.\d+)*[、.]\s*\S)"
)


@dataclass(frozen=True)
class Chunk:
    """检索片段。frozen 是为了能安全地放进缓存/集合。"""

    chunk_id: str          # 稳定哈希，跨进程一致
    source: str            # 来源文档名
    text: str              # 原文片段
    index: int             # 在本文档内的序号

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "source": self.source,
            "text": self.text,
            "index": self.index,
        }


def make_chunk_id(source: str, index: int, text: str) -> str:
    """
    稳定 chunk_id：同一文档同一位置同一内容 → 同一 ID。

    不用 uuid / 自增计数，因为它们重启或重排后会变，
    导致持久化索引与引用全部失效。
    """
    payload = f"{source}\x00{index}\x00{text}".encode("utf-8")
    return "ck_" + hashlib.sha1(payload).hexdigest()[:16]


class TextChunker:
    """按字符数切片，尽量不切断句子。"""

    def __init__(self, chunk_size: int = 300, overlap: int = 60, min_size: int = 40):
        if chunk_size <= 0:
            raise ValueError("chunk_size 必须为正数")
        if overlap < 0 or overlap >= chunk_size:
            raise ValueError("overlap 必须满足 0 <= overlap < chunk_size")
        self.chunk_size = chunk_size
        self.overlap = overlap
        self.min_size = min_size

    # ---------- 对外接口 ----------

    def split(self, text: str, source: str = "") -> list[Chunk]:
        """把一篇文档切成片段。文本相同则结果完全可复现。"""
        if not text or not text.strip():
            return []

        units = self._split_units(text)
        packed = self._pack(units)

        chunks: list[Chunk] = []
        for i, body in enumerate(packed):
            body = body.strip()
            if not body:
                continue
            chunks.append(
                Chunk(
                    chunk_id=make_chunk_id(source, i, body),
                    source=source,
                    text=body,
                    index=i,
                )
            )
        return chunks

    # ---------- 内部：结构切分 ----------

    def _split_units(self, text: str) -> list[str]:
        """段落 → 句子 → 硬切，产出一串"不可再分"的最小单元。"""
        units: list[str] = []
        for para in _PARA_SPLIT.split(text):
            para = para.strip()
            if not para:
                continue
            if len(para) <= self.chunk_size:
                units.append(para)
                continue

            for sent in _SENT_SPLIT.split(para):
                sent = sent.strip()
                if not sent:
                    continue
                if len(sent) <= self.chunk_size:
                    units.append(sent)
                else:
                    # 单句仍超长（表格行、无标点长文本）→ 硬切
                    for i in range(0, len(sent), self.chunk_size):
                        piece = sent[i:i + self.chunk_size]
                        if piece.strip():
                            units.append(piece)
        return units

    def _pack(self, units: list[str]) -> list[str]:
        """
        把最小单元贪心装进不超过 chunk_size 的桶，桶间带 overlap。

        overlap 用"上一桶尾部若干单元"实现，而不是字符级切割——
        字符级 overlap 会产生大量"从中间开始的半句"，反而污染检索。

        小节边界硬隔离：遇到标题行先落盘当前桶，且不把上一桶的尾巴重叠过来。
        跨小节的片段（"上海机房……## 五、2023 年度对比数据"）语义断裂，
        既误导生成，也让 BM25 把两件事的关键词混在一起打分。
        """
        if not units:
            return []

        packed: list[str] = []
        buf: list[str] = []
        buf_len = 0

        def flush(carry_overlap: bool) -> None:
            nonlocal buf, buf_len
            if not buf:
                return
            packed.append("\n".join(buf))
            if not carry_overlap:
                buf, buf_len = [], 0
                return
            # 保留尾部若干单元作为下一桶的前缀（重叠）
            tail: list[str] = []
            tail_len = 0
            for prev in reversed(buf):
                if tail_len + len(prev) + 1 > self.overlap:
                    break
                tail.insert(0, prev)
                tail_len += len(prev) + 1
            # 防御：若上一桶被整段复用，避免死循环
            if len(tail) >= len(buf):
                tail = tail[-1:] if tail else []
            buf = list(tail)
            buf_len = sum(len(x) + 1 for x in buf)

        for unit in units:
            is_head = bool(_SECTION_HEAD.match(unit))

            # 小节标题永远另起一桶，且不与上一节共享 overlap
            if is_head and buf:
                flush(carry_overlap=False)
            elif buf and buf_len + len(unit) + 1 > self.chunk_size:
                flush(carry_overlap=True)

            buf.append(unit)
            buf_len += len(unit) + 1

        if buf:
            packed.append("\n".join(buf))

        # 丢掉过短的尾块（多半是签名、页脚等噪声），但若全文只有一块则保留
        if len(packed) > 1 and len(packed[-1]) < self.min_size:
            packed.pop()
        return packed


# ---------------------------------------------------------------------------
# 分词
# ---------------------------------------------------------------------------

_jieba_ready: bool | None = None


def _has_jieba() -> bool:
    global _jieba_ready
    if _jieba_ready is None:
        try:
            import jieba  # noqa: F401

            _jieba_ready = True
        except Exception:
            _jieba_ready = False
    return _jieba_ready


def _bigram_tokens(text: str) -> list[str]:
    """
    jieba 缺失时的兜底分词：中文按二元组切，英文/数字按词切。

    单字切分会让 BM25 被"的/了/是"这类高频字主导，
    二元组虽然不是真分词，但能显著提升中文关键词召回质量。
    """
    tokens: list[str] = []
    cjk_run: list[str] = []

    def flush() -> None:
        if not cjk_run:
            return
        if len(cjk_run) == 1:
            tokens.append(cjk_run[0])
        else:
            for i in range(len(cjk_run) - 1):
                tokens.append(cjk_run[i] + cjk_run[i + 1])
        cjk_run.clear()

    for word in _ASCII_WORD.findall(text):
        flush()
        tokens.append(word.lower())

    for ch in text:
        if _CJK.match(ch):
            cjk_run.append(ch)
        else:
            flush()
    flush()

    return [t for t in tokens if t.strip()]


def tokenize(text: str) -> list[str]:
    """分词入口：jieba 优先，失败自动退化为二元组。"""
    if not text or not text.strip():
        return []

    if _has_jieba():
        try:
            import jieba

            tokens = [t.strip() for t in jieba.cut(text)]
            return [t for t in tokens if t and not t.isspace()]
        except Exception:
            pass  # jieba 运行时异常也要能降级

    return _bigram_tokens(text)


def chunk_text(text: str, chunk_size: int = 300, overlap: int = 60) -> list[str]:
    """兼容旧接口：只返回文本列表。"""
    return [c.text for c in TextChunker(chunk_size, overlap).split(text)]


def iter_all_chunks(documents: dict[str, str], chunker: TextChunker) -> Iterable[Chunk]:
    """遍历文档字典，产出全部片段。"""
    for source, text in documents.items():
        yield from chunker.split(text, source=source)
