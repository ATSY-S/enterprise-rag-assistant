"""
多路召回融合（RRF, Reciprocal Rank Fusion）

为什么用 RRF 而不是"加权求和原始分数"？
  BM25 分数是无界的（可以是 3.7，也可以是 28.4），余弦相似度是 0~1，
  两者量纲不同，直接加权求和等于让 BM25 单方面决定排序。
  RRF 只看名次不看分数：score = Σ w_i / (k + rank_i)，
  天然免疫量纲差异，也不需要训练，是工业界常见的稳健做法。

相对原实现的修正：
  1. 去重 key 用「归一化文本」而非原文本——图谱片段和 BM25 片段常常是同一段话的
     不同截取，带空白/全半角差异，必须归一化后才能合并。
  2. 输出的 `score` 归一到 0~1（按本次第一名归一），方便前端展示；
     原始 RRF 值保留在 `rrf_score`，便于排查排序问题。
  3. 记录 `matched_by`，能看出这条结果是被哪几路召回的——
     双路命中是最强的相关性信号，也方便面试时讲清楚"为什么这条排第一"。
"""

from __future__ import annotations

import re
from typing import Any, Callable

_WS = re.compile(r"\s+")
_FULLWIDTH = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
)


def normalize_text(text: str) -> str:
    """去空白 + 全角转半角，用于跨通道去重。"""
    return _WS.sub("", (text or "").translate(_FULLWIDTH))


def _default_key(item: dict) -> str:
    # 归一化后取前 160 字：同一段落的不同截取常常只在尾部有差异
    return normalize_text(item.get("text", ""))[:160]


def _same_span(a: str, b: str) -> bool:
    """
    判断两段文本是否指向"同一处原文"。

    为什么不能只用 hash 相等：
      图谱通道返回的是 text_unit 原文，BM25 通道返回的是按标点切的片段，
      两者经常是「一段包含另一段」或「只差一个句号」的关系。
      如果只做精确匹配，同一段话会被当成两条结果，白白占掉 top_k 名额，
      而且"双路命中"这个强信号也会丢掉。

    判据（满足其一即合并）：
      - 短的是长的前缀（只差结尾标点）
      - 短的长度至少是长的一半，且被长文本完全包含
    """
    if not a or not b:
        return a == b
    if a == b:
        return True

    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) < 8:
        return False
    if long_.startswith(short):
        return True
    if len(short) / len(long_) >= 0.5 and short in long_:
        return True
    return False


def rrf_fuse(
    ranked_lists: list[tuple[str, list[dict[str, Any]], float]],
    top_k: int = 6,
    k: int = 60,
    key_fn: Callable[[dict], str] | None = None,
) -> list[dict[str, Any]]:
    """
    RRF 融合多路召回结果。

    参数:
        ranked_lists: [(通道名, 结果列表, 权重), ...]，列表需已按相关性降序
        top_k:        返回条数
        k:            RRF 平滑常数（经验值 60；越大越弱化头部差异）
        key_fn:       去重 key 生成器

    返回:
        [{text, source, score, rrf_score, rank, matched_by, from, ...}]
    """
    key_fn = key_fn or _default_key
    groups: list[dict[str, Any]] = []

    def find_group(key: str) -> dict[str, Any] | None:
        for g in groups:
            if _same_span(g["_key"], key):
                return g
        return None

    for channel, items, weight in ranked_lists:
        if not items or weight <= 0:
            continue
        for rank, item in enumerate(items, start=1):
            text = item.get("text", "")
            if not text or not text.strip():
                continue

            key = key_fn(item)
            slot = find_group(key)

            if slot is None:
                slot = {
                    "_key": key,
                    "text": text,
                    "source": item.get("source", ""),
                    "chunk_id": item.get("chunk_id", ""),
                    "matched_by": [],
                    "_rrf": 0.0,
                    "_best_channel_rank": rank,
                    "_channel": channel,
                    "_meta": {},
                }
                groups.append(slot)
            else:
                # 合并来源信息：优先保留有 chunk_id / 更完整的文本
                if not slot.get("chunk_id") and item.get("chunk_id"):
                    slot["chunk_id"] = item["chunk_id"]
                if not slot.get("source") and item.get("source"):
                    slot["source"] = item["source"]
                if len(text) > len(slot["text"]):
                    slot["text"] = text
                if rank < slot["_best_channel_rank"]:
                    slot["_best_channel_rank"] = rank
                    slot["_channel"] = channel

            slot["_rrf"] += weight / (k + rank)
            if channel not in slot["matched_by"]:
                slot["matched_by"].append(channel)
            # 保留各通道各自的原始分数，便于解释排序
            slot["_meta"][f"{channel}_score"] = item.get("score")

    if not groups:
        return []

    ordered = sorted(groups, key=lambda x: x["_rrf"], reverse=True)
    top = ordered[: max(top_k, 1)]
    best_rrf = top[0]["_rrf"] or 1.0

    results: list[dict[str, Any]] = []
    for rank, slot in enumerate(top, start=1):
        channels = slot.pop("matched_by")
        rrf_score = slot.pop("_rrf")
        slot.pop("_best_channel_rank", None)
        slot.pop("_key", None)
        primary = slot.pop("_channel", "")
        meta = slot.pop("_meta", {})

        results.append(
            {
                **slot,
                "score": round(rrf_score / best_rrf, 4),   # 归一到 0~1，供展示
                "rrf_score": round(rrf_score, 6),
                "rank": rank,
                "matched_by": channels,
                # both = 多路命中（强信号），单路则标注具体通道
                "from": "both" if len(channels) > 1 else (channels[0] if channels else primary),
                **meta,
            }
        )
    return results
