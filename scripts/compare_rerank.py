"""
重排（Cross-Encoder）的检索层 A/B：开与不开，差多少？

控制变量：同一个知识库、同一批问题、同一个 embedding、同一份融合候选，
唯一变量是"融合之后要不要用交叉编码器重排"。

指标口径（这里踩过一次坑，必须写清楚）：
  最初按"命中的金标片段数"当分母算 Recall@k，结果重排多召回几条金标后
  分母跟着变大，Recall@3 反而"下降"——那是分母在动，不是排序变差。
  现在改成**按事实（probe 分组）算名次**：
    每个 probe 分组 = 一条必须被检索到的事实，
    该分组第一次出现的位置 = 这条事实的名次。
    Recall@k = "名次 ≤ k 的事实数 / 事实总数"，分母恒定，粒度无关。
  这样 MiniRAG 的 400 token 片段和 BM25 的 300 字片段可以公平比较。

  无 probe 的题（trap_year：问一个文档里没有的年份）不参与检索指标，
  它检验的是"该拒答时能不能拒答"，属生成层，见 run_real_eval.py。

用法：
    python scripts/compare_rerank.py
    python scripts/compare_rerank.py --kb-id kb_xxxx --model models/bge-reranker-base
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

os.environ.setdefault("APP_ENV", "local")

from scripts.run_real_eval import CASES, normalize      # noqa: E402
from src.knowledge_base import KnowledgeBaseManager     # noqa: E402
from src.rag.hybrid import HybridRetriever              # noqa: E402
from src.rag.rerank import (                            # noqa: E402
    CrossEncoderReranker,
    NoopReranker,
    reset_reranker_cache,
)

KS = (1, 3, 6)
TOP_K = 6


def fact_ranks(chunks: list[dict], probes: list[list[str]]) -> list[int | None]:
    """每条事实（probe 分组）在返回片段里的最好名次；没出现就是 None。"""
    ranks: list[int | None] = []
    blobs = [normalize(c.get("text") or "") for c in chunks]
    for group in probes:
        best = None
        for i, blob in enumerate(blobs, start=1):
            if any(normalize(p) in blob for p in group):
                best = i
                break
        ranks.append(best)
    return ranks


def score_rows(chunks: list[dict], probes: list[list[str]]) -> dict:
    ranks = fact_ranks(chunks, probes)
    total = len(ranks)
    found = [r for r in ranks if r]
    return {
        "ranks": ranks,
        "total": total,
        "found": len(found),
        # MRR 用"第一条被检索到的事实的名次"，衡量"最快命中速度"
        "mrr": (1.0 / min(found)) if found else 0.0,
        "recall": {
            k: (sum(1 for r in found if r <= k) / total) if total else 0.0
            for k in KS
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb-id", default="")
    ap.add_argument("--model", default="models/bge-reranker-base")
    ap.add_argument("--top-k", type=int, default=TOP_K)
    args = ap.parse_args()

    kb = KnowledgeBaseManager("./kb_data")
    kbs = kb.list_kbs()
    kb_id = args.kb_id or (kbs[0]["id"] if kbs else "")
    if not kb_id:
        print("没有可用知识库，请先跑 scripts/run_real_eval.py 建库")
        return 1
    engine = kb.get_engine(kb_id)
    print(f"知识库 {kb_id}：{engine.bm25.chunk_count} 个 BM25 片段\n")

    base = HybridRetriever(engine, engine.bm25, reranker=NoopReranker("ab_baseline"))

    print(f"加载重排模型：{args.model} ...")
    t0 = time.perf_counter()
    reset_reranker_cache()
    try:
        ce = CrossEncoderReranker(args.model)
    except Exception as e:
        print(f"[失败] 重排模型加载不了：{type(e).__name__}: {e}")
        return 2
    load_ms = int((time.perf_counter() - t0) * 1000)
    print(f"就绪（{ce.name}，加载 {load_ms} ms）\n")

    cand = HybridRetriever(engine, engine.bm25, reranker=ce)

    agg = {
        "base": {"mrr": 0.0, "recall": {k: 0.0 for k in KS}, "ms": 0},
        "rerank": {"mrr": 0.0, "recall": {k: 0.0 for k in KS}, "ms": 0},
    }
    rows, pool_hits = [], 0
    scored_n = 0          # 参与检索指标的题数（排除无 probe 的不可答题）
    skipped = []

    for case in CASES:
        q, probes = case["q"], case.get("probes") or []

        r0 = base.retrieve(q, top_k=args.top_k, mode="naive", use_rerank=False)
        r1 = cand.retrieve(q, top_k=args.top_k, mode="naive", use_rerank=True)
        s0 = score_rows(r0["chunks"], probes)
        s1 = score_rows(r1["chunks"], probes)

        # 重排前的候选池（top_k*4 条）里有没有金标 —— 这是重排效果的天花板。
        # 重排关闭时 fuse 结果会被截到 top_k，所以这里显式要 top_k*4 条。
        pool = cand.retrieve(
            q, top_k=args.top_k * 4, mode="naive", use_rerank=False
        )["chunks"]
        pool_covered = len([r for r in fact_ranks(pool, probes) if r])

        if not probes:
            skipped.append(case["id"])
            rows.append((case["id"], "不可答（无 probe）", "-", "-", "-"))
            continue

        scored_n += 1
        pool_hits += 1 if pool_covered else 0
        for key, res, s in (("base", r0, s0), ("rerank", r1, s1)):
            agg[key]["mrr"] += s["mrr"]
            agg[key]["ms"] += res["meta"]["retrieve_ms"]
            for k in KS:
                agg[key]["recall"][k] += s["recall"][k]

        rows.append(
            (
                case["id"],
                ",".join(str(r) if r else "-" for r in s0["ranks"]),
                ",".join(str(r) if r else "-" for r in s1["ranks"]),
                f"{s0['found']}/{s0['total']}",
                f"{s1['found']}/{s1['total']}",
            )
        )

    print(f"{'题目':<14}{'RRF 名次':<20}{'重排后名次':<24}{'RRF命中':<10}{'重排命中'}")
    for row in rows:
        print(f"{row[0]:<14}{row[1]:<20}{row[2]:<24}{row[3]:<10}{row[4]}")

    n = max(scored_n, 1)
    print("\n" + "=" * 66)
    print(f"{'指标':<16}{'纯 RRF':<16}{'RRF+重排':<16}{'差值'}")
    for k in KS:
        a, b = agg["base"]["recall"][k] / n, agg["rerank"]["recall"][k] / n
        print(f"Recall@{k:<8}{a:<16.2%}{b:<16.2%}{b - a:+.2%}")
    a, b = agg["base"]["mrr"] / n, agg["rerank"]["mrr"] / n
    print(f"{'MRR':<16}{a:<16.4f}{b:<16.4f}{b - a:+.4f}")
    print(f"{'候选池含金标':<16}{pool_hits}/{scored_n}{'':<14}{pool_hits}/{scored_n}")
    print(f"{'平均检索耗时':<16}{agg['base']['ms'] // n:<16}"
          f"{agg['rerank']['ms'] // n:<16}"
          f"{agg['rerank']['ms'] // n - agg['base']['ms'] // n:+d} ms")

    if skipped:
        print(f"\n未计入检索指标：{', '.join(skipped)}（答案在语料里不存在，考察拒答）")
    print("\n注：重排只能在候选池里重新排序，池里没有的事实它也无能为力——")
    print("    所以「候选池含金标」就是重排的天花板，超不过它。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
