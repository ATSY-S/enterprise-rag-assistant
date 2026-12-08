"""
Embedding 检索能力对比（纯检索层，不调 LLM、不建图）

目的：回答"该不该换中文向量模型"这个问题，且要控制变量——
同一批 chunk、同一批 query，只换 embedding，比较 Recall@k 与 MRR。

为什么不在生成层比：
  生成层有 LLM 采样随机性（temperature=0.2 时同一题两次答案就不同），
  拿"某题答没答全"去判断 embedding 好坏是不成立的。

用法：
    python scripts/compare_embeddings.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import numpy as np                                     # noqa: E402
import torch                                           # noqa: E402
from transformers import AutoModel, AutoTokenizer      # noqa: E402

from src.rag.chunking import TextChunker               # noqa: E402
from scripts.run_real_eval import CASES, normalize     # noqa: E402

MODELS = [
    ("sentence-transformers/all-MiniLM-L6-v2", "英文通用（原配置）"),
    ("BAAI/bge-small-zh-v1.5", "中文专用（新配置）"),
]
KS = (1, 3, 6)


def load(model_name):
    tok = AutoTokenizer.from_pretrained(model_name)
    mdl = AutoModel.from_pretrained(model_name)
    mdl.eval()
    return tok, mdl


def embed(tok, mdl, texts, batch=16):
    out_vecs = []
    for i in range(0, len(texts), batch):
        batch_texts = [t[:1200] for t in texts[i:i + batch]]
        enc = tok(batch_texts, padding=True, truncation=True, max_length=512,
                  return_tensors="pt")
        with torch.no_grad():
            out = mdl(**enc)
        mask = enc["attention_mask"].unsqueeze(-1).float()
        v = (out.last_hidden_state * mask).sum(1) / mask.sum(1).clamp(min=1e-6)
        v = torch.nn.functional.normalize(v, p=2, dim=1)
        out_vecs.append(v.cpu().numpy())
    return np.concatenate(out_vecs, axis=0)


def main() -> int:
    docs = {p.name: p.read_text(encoding="utf-8")
            for p in (ROOT / "kb_samples").glob("*.md")}
    # 近似 MiniRAG 的 400 token（中文约 1 tok ≈ 1.5 字）
    chunker = TextChunker(chunk_size=600, overlap=90)
    chunks, meta = [], []
    for name, text in docs.items():
        for c in chunker.split(text, source=name):
            chunks.append(c.text)
            meta.append(name)
    print(f"语料：{len(docs)} 篇 → {len(chunks)} 个片段（600 字/片）\n")

    # 每个 query 的"相关片段"：probe 覆盖率 >= 0.5
    def relevant(q_idx):
        probes = CASES[q_idx]["probes"]
        if not probes:
            return []
        rel = []
        for ci, c in enumerate(chunks):
            blob = normalize(c)
            hit = sum(1 for g in probes if any(normalize(p) in blob for p in g))
            if hit / len(probes) >= 0.5:
                rel.append(ci)
        return rel

    queries = [c["q"] for c in CASES]
    rels = [relevant(i) for i in range(len(CASES))]
    print("相关片段数（每题）：", [len(r) for r in rels])

    results = {}
    for model_name, note in MODELS:
        try:
            tok, mdl = load(model_name)
        except Exception as e:
            print(f"[跳过] {model_name}: {e}")
            continue
        cv = embed(tok, mdl, chunks)
        qv = embed(tok, mdl, queries)
        sim = qv @ cv.T          # (Q, C)

        rec = {k: 0.0 for k in KS}
        mrr, rows = 0.0, []
        for qi, rel in enumerate(rels):
            order = np.argsort(-sim[qi])
            ranks = [int(np.where(order == c)[0][0]) + 1 for c in rel] if rel else []
            first = min(ranks) if ranks else None
            mrr += (1.0 / first) if first else 0.0
            for k in KS:
                got = sum(1 for r in ranks if r <= k)
                rec[k] += (got / len(rel)) if rel else 0.0
            rows.append((CASES[qi]["id"], len(rel), first))
        n = len(rels)
        results[model_name] = {
            "note": note,
            "recall": {k: round(rec[k] / n, 4) for k in KS},
            "mrr": round(mrr / n, 4),
        }
        print(f"\n=== {model_name}  ({note}) ===")
        for k in KS:
            print(f"  Recall@{k}: {rec[k] / n:.2%}")
        print(f"  MRR      : {mrr / n:.4f}")
        print("  逐题首个命中排名：", {r[0]: r[2] for r in rows})

    # 对比
    if len(results) == 2:
        a, b = list(results.values())
        print("\n" + "=" * 60)
        print(f"{'指标':<12}{a['note']:<22}{b['note']:<22}差")
        for k in KS:
            va, vb = a["recall"][k], b["recall"][k]
            print(f"Recall@{k:<2}    {va:<22.2%}{vb:<22.2%}{vb - va:+.2%}")
        print(f"MRR         {a['mrr']:<22.4f}{b['mrr']:<22.4f}{b['mrr'] - a['mrr']:+.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
