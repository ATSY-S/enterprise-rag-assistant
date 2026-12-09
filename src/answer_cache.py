"""
答案缓存：相同问题在 TTL 内直接复用「已校验的最终结果」

为什么缓存的是「最终结果」而不是「检索片段」
--------------------------------------------
本系统的成本结构（本机实测，演示语料 3 篇）：

    检索 ~21ms  →  生成 ~760ms  →  逐句校验 ~800ms

省检索没有意义。要省就省后面两段，而这两段的产物恰好就是一次查询的完整
返回体（答案 + 校验结论 + 逐句判定 + 引用片段）。缓存片段只能省 21ms，
还要多维护一个失效点——收益小、风险大。

为什么只缓存「校验通过」的答案
------------------------------
  - 低可信 / 拒答是「这一次没答好」的结论。把它缓存起来，等于把一次坏运气
    放大成两小时的坏运气；而重跑一次是有机会翻盘的（LLM 有随机性，
    重检索还会换召回路径）。
  - 评测若命中缓存，量到的是字典查询，指标会假性变好——这条记录在 ADR-050。

失效怎么保证
------------
key 里带「知识库指纹」：文档数 / 片段数 / 更新时刻 / documents 目录 mtime。
指纹一变，旧条目自然命中不到，**不需要谁记得去调 invalidate**——
「记得调」是最容易漏的一环（新加一个上传入口忘了失效，就会出现
「传了新文档、答的还是旧答案」这种最难解释的 bug）。

显式失效只用在两处：删库（回收内存）与人工清空（运维 / 门禁脚本要确定性）。
"""

from __future__ import annotations

import copy
import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

__all__ = [
    "AnswerCache",
    "cache_key",
    "history_signature",
    "kb_fingerprint",
    "normalize_question",
]

# key 结构版本：将来若改了 key 的组成（比如加入"是否带历史"以外的维度），
# 改这个前缀即可让老条目全部自然失效，不必等 TTL。
KEY_VERSION = "v1"

# 全角 → 半角：只处理「同一个问题的两种写法」，不做同义词替换。
# 「营收是多少？」与「营收是多少?」是同一个问题，必须命中同一份缓存；
# 而「营收」与「收入」是不是同一个问题，只有语义模型知道，缓存不猜。
_FULLWIDTH = str.maketrans(
    {
        "，": ",", "。": ".", "？": "?", "！": "!", "；": ";", "：": ":",
        "（": "(", "）": ")", "【": "[", "】": "]", "、": ",",
        "“": '"', "”": '"', "‘": "'", "’": "'", "　": " ",
        "／": "/", "％": "%",
    }
)

_ZERO_WIDTH = ("\u200b", "\u200c", "\u200d", "\ufeff")


def normalize_question(q: str) -> str:
    """
    把问题归一化成缓存 key 的一部分。

    做四件事：全角标点折半角、去零宽字符、折叠大小写与空白、去掉句尾标点。
    刻意**不**做：删句中标点、去停顿词、同义改写——那些会改变语义，
    让两个不同的问题共用一个答案，比不命中严重得多。

    为什么单独放行「句尾标点」：用户输入「营收多少」和「营收多少？」是同一个
    问题，把它们分成两条缓存只降低命中率，不增加任何正确性。
    """
    s = (q or "").translate(_FULLWIDTH)
    for ch in _ZERO_WIDTH:
        s = s.replace(ch, "")
    s = " ".join(s.split()).lower()
    # 句尾标点/空格一律去掉（"营收多少？" 与 "营收多少" 视为同一问题）
    return s.rstrip(" ?.!,;:").strip()


def history_signature(history: Any) -> str:
    """
    多轮历史的短指纹。

    当前前端是把上文拼进 question 再发（所以 history 为 None，天然隔离）；
    但 REST 调用方可以显式传 history，那种情况下同样的 question 配不同的
    历史必须算两个问题，否则追问会拿到上一轮的答案。
    """
    if not history:
        return ""
    try:
        parts = []
        for m in history:
            if isinstance(m, dict):
                parts.append(f"{m.get('role', '')}:{m.get('content', '')}")
            else:
                parts.append(str(m))
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]
    except Exception:  # noqa: BLE001 — 历史形状异常就不复用缓存
        return "unhashable"


def kb_fingerprint(meta: dict[str, Any] | None, docs_dir: str | Path | None) -> str:
    """
    知识库指纹：内容一变，指纹就变。

    四个分量各有分工：
      doc_count / chunk_count —— 走 API 增删文档时变
      updated_at              —— 重新索引同名文档（数量不变）时靠它区分
      documents 目录 mtime    —— 有人绕过 API 直接往目录里丢文件时靠它兜住

    成本是一次 stat + 读内存字典，比每次查询都去遍历目录便宜三个数量级。
    """
    m = meta or {}
    doc_count = int(m.get("doc_count") or 0)
    chunk_count = int(m.get("chunk_count") or 0)
    updated = str(m.get("updated_at") or "")
    mtime_ns = 0
    if docs_dir is not None:
        try:
            mtime_ns = Path(docs_dir).stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
    return f"{doc_count}|{chunk_count}|{updated}|{mtime_ns}"


def cache_key(
    *,
    kb_id: str,
    fingerprint: str,
    question: str,
    top_k: int,
    use_rerank: bool,
    history_sig: str = "",
) -> str:
    """
    组装缓存 key。

    必须包含的维度（漏一个就会串答案）：
      kb_id      —— 不同知识库对同一问题有不同答案，这是租户隔离的底线
      fingerprint—— 知识库内容版本
      top_k      —— 取 3 条和取 6 条得到的上下文不同
      use_rerank —— 重排开与关的片段顺序不同（MRR 0.68 vs 0.94）
      question   —— 归一化后的问题本身
      history    —— 多轮上下文
    """
    raw = "\x1f".join(
        [
            KEY_VERSION,
            kb_id,
            fingerprint,
            str(int(top_k)),
            "rerank" if use_rerank else "rrf",
            normalize_question(question),
            history_sig,
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@dataclass
class _Entry:
    payload: dict[str, Any]
    kb_id: str
    stored_at: float
    hits: int = 0


class AnswerCache:
    """
    进程内 LRU + TTL 缓存。

    为什么是进程内而不是 Redis：
      本项目要能「本地 Windows 双击就跑」并免费部署到单实例平台。
      引入 Redis 等于多一个必挂的依赖，而多实例部署时缓存本来也该往上提一层
      （那时换 Redis 是顺理成章的，接口就这几个方法）。

    并发：查询跑在事件循环里、上传跑在线程池里，两边都会碰这个字典，
    所以全流程持锁。锁内只做字典操作与深拷贝，没有 IO，不会成为瓶颈。
    """

    def __init__(
        self,
        ttl_s: float = 7200,
        max_entries: int = 256,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        if ttl_s < 0:
            raise ValueError("ttl_s 不能为负")
        self.ttl_s = float(ttl_s)
        self.max_entries = max(1, int(max_entries))
        # 用单调时钟：系统时间被 NTP 往回调时，墙上时钟会让 TTL 变成负数/永不过期
        self._clock = clock
        self._data: "OrderedDict[str, _Entry]" = OrderedDict()
        self._lock = threading.RLock()
        self._hits = 0
        self._misses = 0
        self._expired = 0
        self._evicted = 0
        self._stores = 0

    # ---------------- 读写 ----------------

    def get(self, key: str) -> tuple[dict[str, Any], int] | None:
        """
        命中返回 (payload 深拷贝, 条目年龄 ms)，未命中返回 None。

        返回深拷贝：调用方（管道整形、SSE 事件）会往里写字段，
        共享同一个 dict 会让「第二次命中」看到第一次被改过的内容。
        """
        if not key:
            return None
        now = self._clock()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self._misses += 1
                return None

            age = now - entry.stored_at
            if age > self.ttl_s:
                del self._data[key]
                self._expired += 1
                self._misses += 1
                return None

            entry.hits += 1
            self._hits += 1
            self._data.move_to_end(key)
            payload = copy.deepcopy(entry.payload)
        return payload, int(age * 1000)

    def set(self, key: str, kb_id: str, payload: dict[str, Any]) -> bool:
        """写入并做 LRU 淘汰。payload 会被深拷贝，调用方之后改它不影响缓存。"""
        if not key:
            return False
        with self._lock:
            self._data[key] = _Entry(
                payload=copy.deepcopy(payload), kb_id=kb_id, stored_at=self._clock()
            )
            self._data.move_to_end(key)
            self._stores += 1
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)
                self._evicted += 1
        return True

    # ---------------- 失效 ----------------

    def invalidate_kb(self, kb_id: str) -> int:
        """清掉某个知识库的全部条目（删库 / 批量导入后立刻刷新）。"""
        if not kb_id:
            return self.clear()
        with self._lock:
            keys = [k for k, e in self._data.items() if e.kb_id == kb_id]
            for k in keys:
                del self._data[k]
        return len(keys)

    def clear(self) -> int:
        with self._lock:
            n = len(self._data)
            self._data.clear()
        return n

    # ---------------- 观测 ----------------

    def stats(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            ages = [int((now - e.stored_at) * 1000) for e in self._data.values()]
            by_kb: dict[str, int] = {}
            for e in self._data.values():
                by_kb[e.kb_id] = by_kb.get(e.kb_id, 0) + 1
            total = self._hits + self._misses
            return {
                "entries": len(self._data),
                "max_entries": self.max_entries,
                "ttl_s": int(self.ttl_s),
                "hits": self._hits,
                "misses": self._misses,
                "expired": self._expired,
                "evicted": self._evicted,
                "stores": self._stores,
                "hit_rate": round(self._hits / total, 3) if total else None,
                "oldest_age_ms": max(ages) if ages else None,
                "by_kb": by_kb,
            }

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)
