"""
检索层诊断（不调生成，只看召回质量）

回答三个问题：
  1. 图谱路、BM25 路各自召回了什么？谁把无关片段顶到了第一？
  2. 中文 embedding 到底能不能用？（all-MiniLM-L6-v2 是英文模型）
  3. BM25 的 300 字窗口是不是把不同段落拼在了一起？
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
os.environ.setdefault("APP_ENV", "local")

import numpy as np                                    # noqa: E402
from src.config import get_settings                   # noqa: E402
from src.knowledge_base import KnowledgeBaseManager   # noqa: E402
from src.rag.fusion import rrf_fuse                   # noqa: E402

KB_ID = sys.argv[1] if len(sys.argv) > 1 else "kb_2078ccc4"
QUERIES = [
    "公司2024年度营收是多少？同比增长多少？",
    "2024年公司净利润是多少？",
    "研发部负责人是谁？团队多少人？",
]

settings = get_settings()
kb = KnowledgeBaseManager(str(ROOT / "kb_data"))
engine = kb.get_engine(KB_ID)
if not engine:
    print(f"[错误] 找不到知识库 {KB_ID}")
    raise SystemExit(2)

print("=" * 78)
print(f"知识库 {KB_ID}")
print(f"BM25 统计: {engine.get_stats().get('bm25')}")
print("=" * 78)


def show(title, items, n=6):
    print(f"\n--- {title}（共 {len(items)} 条）---")
    for i, it in enumerate(items[:n], 1):
        txt = (it.get("text") or "").replace("\n", " ")[:90]
        print(f"  {i}. score={it.get('score')} from={it.get('from')} "
              f"matched={it.get('matched_by')} | {txt}")


# ---------------------------------------------------------------------------
# 1. 三路对比
# ---------------------------------------------------------------------------
for q in QUERIES:
    print("\n" + "=" * 78)
    print(f"Q: {q}")

    g = engine.retrieve(q, top_k=24, mode="mini")
    b = engine.bm25.search(q, top_k=24)
    f = rrf_fuse(
        [("graph", g, settings.graph_weight), ("bm25", b, settings.bm25_weight)],
        top_k=6, k=settings.rrf_k,
    )
    show("图谱路（MiniRAG mini 模式）", g)
    show("BM25 路", b)
    show("RRF 融合后（送进 LLM 的 top6）", f)

# ---------------------------------------------------------------------------
# 2. 中文 embedding 可用性
# ---------------------------------------------------------------------------
print("\n" + "=" * 78)
print("中文 embedding 可用性检测（all-MiniLM-L6-v2）")

rag = engine._get_rag()
tok = engine._tokenizer
model = engine._embed_model

import torch  # noqa: E402


def embed(texts):
    with torch.no_grad():
        enc = tok(texts, padding=True, truncation=True, max_length=512,
                  return_tensors="pt")
        out = model(**enc)
        # 与 minirag.llm.hf.hf_embed 一致：mean pooling + L2 归一化
        mask = enc["attention_mask"].unsqueeze(-1).float()
        v = (out.last_hidden_state * mask).sum(1) / mask.sum(1).clamp(min=1e-6)
        v = torch.nn.functional.normalize(v, p=2, dim=1)
    return v.cpu().numpy()


pairs = [
    ("公司2024年度营业收入", "2024 年度，公司实现营业收入 12,000.00 万元", "应高（同义改写）"),
    ("公司2024年度营业收入", "上海、深圳两地各设有联合测试机房", "应低（无关）"),
    ("研发部负责人是谁", "研发部编制 25 人，负责人为李四", "应高（同义改写）"),
    ("研发部负责人是谁", "运维部编制 18 人，负责人为王五", "应中（形近但不同）"),
]
a = embed([p[0] for p in pairs])
b2 = embed([p[1] for p in pairs])
sims = (a * b2).sum(1)
for (qa, qb, note), s in zip(pairs, sims):
    print(f"  sim={s:+.4f}  [{note}]  {qa} ↔ {qb[:26]}")

print("\n判读：若『应高』的相似度没有明显高于『应低』，说明该 embedding 对中文无区分力，"
      "图谱路召回基本是噪音，检索只能靠 BM25 兜底。")

# ---------------------------------------------------------------------------
# 3. BM25 切片是否跨段落
# ---------------------------------------------------------------------------
print("\n" + "=" * 78)
print("BM25 切片抽样（看是否把不同小节拼在一起）")
store = engine.bm25
chunks = getattr(store, "_chunks", None)
if chunks is None:
    # 兼容不同内部结构，直接遍历
    chunks = []
    for attr in ("chunks", "corpus", "docs"):
        v = getattr(store, attr, None)
        if isinstance(v, list):
            chunks = v
            break
print(f"  BM25 片段总数: {len(chunks)}")

bad = 0
for c in chunks:
    txt = c.get("text", "") if isinstance(c, dict) else str(c)
    heads = [ln for ln in txt.split("\n") if ln.strip().startswith("#")]
    if len(heads) >= 1 and len(txt) > 260:
        bad += 1
if bad:
    print(f"  含章节标题且长度>260 的片段: {bad} 个（这类片段语义跨节，容易误导）")

for c in chunks[:5]:
    txt = c.get("text", "") if isinstance(c, dict) else str(c)
    print(f"\n  · len={len(txt)} | {txt.replace(chr(10), ' ')[:150]}")
