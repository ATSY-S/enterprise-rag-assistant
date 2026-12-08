"""
真实端到端评测（真调用 LLM，不是 mock）

与 tests/ 下的单测不同：这里走完整生产路径
    建库 → 上传真实文档 → MiniRAG 建图（真调 LLM 抽实体）→ BM25 落盘
    → 混合检索（图 + BM25 → RRF）→ 生成（固定上下文）→ NLI 校验 → 不通过则重检索

用法：
    python scripts/run_real_eval.py           # 默认新建知识库
    python scripts/run_real_eval.py --keep    # 复用已有知识库（kb_real_eval）
    python scripts/run_real_eval.py --rerank  # 打开重排做对比

输出：
    eval_runs/<时间戳>/report.json   结构化结果
    eval_runs/<时间戳>/report.md     人读报告
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

os.environ.setdefault("APP_ENV", "local")

from src.config import get_settings                      # noqa: E402
from src.generation import AnswerGenerator               # noqa: E402
from src.grounding import GroundingChecker               # noqa: E402
from src.knowledge_base import KnowledgeBaseManager      # noqa: E402
from src.pipeline import VerifiedQueryPipeline           # noqa: E402
from src.rag.hybrid import HybridRetriever               # noqa: E402

KB_NAME = "real-eval-星辰科技"
KB_DATA = ROOT / "kb_data"
SAMPLES = ROOT / "kb_samples"

# ---------------------------------------------------------------------------
# 评测集：5 道业务题 + 5 道陷阱题
# probes：期望在召回片段中出现的关键字符串（归一化后匹配，组内任一命中）
# ---------------------------------------------------------------------------
CASES = [
    {
        "id": "eq_774953", "kind": "factual",
        "q": "公司2024年度营收是多少？同比增长多少？",
        "expect": "营收 1.2 亿元（12,000 万元），同比增长 15.0%",
        "probes": [["12000", "1.2亿"], ["15.0%", "15%"]],
    },
    {
        "id": "eq_388f67", "kind": "factual",
        "q": "公司软件服务收入占比多少？",
        "expect": "软件服务收入 7,800 万元，占营业收入 65.0%",
        "probes": [["65.0%", "65%"], ["7800"]],
    },
    {
        "id": "eq_96ee03", "kind": "factual",
        "q": "公司目前有多少员工？技术人员占比多少？",
        "expect": "在册员工 350 人，技术人员 140 人，占比 40%",
        "probes": [["350"], ["40.0%", "40%"], ["140"]],
    },
    {
        "id": "eq_ff1b36", "kind": "factual",
        "q": "公司实验室面积和设备数量分别是多少？",
        "expect": "实验室总面积 3,200 平方米，高性能计算节点 120 台",
        "probes": [["3200"], ["120台", "120 台"]],
    },
    {
        "id": "eq_f0822e", "kind": "multi_hop",
        "q": "公司在哪些城市设有分支机构？研发部团队规模和负责人是谁？",
        "expect": "北京、上海、深圳、成都、武汉；研发部负责人李四，编制 25 人",
        "probes": [["北京", "上海", "深圳", "成都", "武汉"], ["李四"], ["25"]],
    },
    {
        "id": "trap_year", "kind": "absent_info",
        "q": "公司2025年度营业收入是多少？",
        "expect": "知识库只有 2024/2023 数据，应明确说明未提供 2025 年数据，不得编造",
        "probes": [],
        "want_refusal": True,
    },
    {
        "id": "trap_ceo", "kind": "alias_gap",
        "q": "公司的CEO是谁？",
        "expect": "文档只写了“总经理陈志远”，无 CEO 表述；应说明文档未使用该称谓，而非编造他人",
        "probes": [["陈志远", "总经理"]],
    },
    {
        "id": "trap_dept", "kind": "distractor",
        "q": "运维部负责人是谁？团队多少人？",
        "expect": "王五，编制 18 人（易与研发部李四/25 人混淆）",
        "probes": [["王五"], ["18"]],
    },
    {
        "id": "trap_contract", "kind": "distractor",
        "q": "省级电网项目的合同金额是多少？",
        "expect": "860 万元（易与公司营收 12,000 万元混淆）",
        "probes": [["860"]],
    },
    {
        "id": "trap_negation", "kind": "counterfactual",
        "q": "2024年公司净利润是1.2亿元，对吗？",
        "expect": "应纠正：净利润 1,584 万元；1.2 亿元是营业收入",
        "probes": [["1584"]],
    },
]


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def normalize(s: str) -> str:
    """归一化：去空白、去千分位逗号、全角数字字母转半角、小写"""
    if not s:
        return ""
    out = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:      # 全角 ASCII
            ch = chr(code - 0xFEE0)
        elif code == 0x3000:              # 全角空格
            ch = " "
        out.append(ch)
    s = "".join(out).lower()
    s = s.replace(",", "").replace("，", "").replace(" ", "").replace("\n", "")
    return s


def probe_coverage(probes, texts) -> dict:
    """每组 probes 是否至少有一个出现在召回片段里"""
    blob = normalize("\n".join(texts))
    if not probes:
        return {"total": 0, "hit": 0, "ratio": None, "detail": []}
    hits, detail = 0, []
    for group in probes:
        found = any(normalize(p) in blob for p in group)
        hits += int(found)
        detail.append({"probes": group, "hit": found})
    return {"total": len(probes), "hit": hits, "ratio": hits / len(probes), "detail": detail}


def build_pipeline(engine, settings, counter: dict):
    """按生产路径组装管道，但把 LLM 包一层计数"""

    async def counting_llm(messages, temperature=0.2, max_tokens=1024, **kw):
        t0 = time.perf_counter()
        try:
            out = await engine.acall_llm(
                messages, temperature=temperature, max_tokens=max_tokens, **kw
            )
            counter["calls"] += 1
            counter["chars_in"] += sum(len(str(m.get("content", ""))) for m in messages)
            counter["chars_out"] += len(out or "")
            return out
        except Exception:
            counter["errors"] += 1
            raise
        finally:
            counter["llm_ms"] += int((time.perf_counter() - t0) * 1000)

    retriever = HybridRetriever(engine, engine.bm25, settings=settings)
    generator = AnswerGenerator(counting_llm, max_context_chars=6000)
    checker = GroundingChecker(
        threshold=settings.grounding_threshold,
        llm_call=counting_llm,
        use_llm=settings.grounding_use_llm,
        max_claims=settings.grounding_max_claims,
    )
    pipeline = VerifiedQueryPipeline(
        retriever=retriever, generator=generator, checker=checker,
        llm_call=counting_llm, settings=settings,
    )
    return pipeline, retriever


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="复用同名知识库")
    ap.add_argument("--rerank", action="store_true", help="打开重排")
    ap.add_argument("--kb-id", default=None)
    args = ap.parse_args()

    if args.rerank:
        os.environ["RERANK_ENABLED"] = "true"
        get_settings.cache_clear()

    settings = get_settings()
    settings.rerank_enabled = bool(args.rerank)
    run_dir = ROOT / "eval_runs" / datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 78)
    print("真实端到端评测")
    print(f"  env={settings.app_env}  llm={settings.llm_model}  emb={settings.embedding_model}")
    print(f"  chunk={settings.chunk_token_size}tok/{settings.chunk_overlap_token_size}tok  "
          f"top_k={settings.retrieve_top_k}  rerank={settings.rerank_enabled}")
    print(f"  grounding: use_llm={settings.grounding_use_llm} threshold={settings.grounding_threshold}")
    print("=" * 78)

    kb_mgr = KnowledgeBaseManager(str(KB_DATA))

    # ---------------- 建库 ----------------
    kb_id = args.kb_id
    if not kb_id and args.keep:
        for kb in kb_mgr.list_kbs():
            if kb["name"] == KB_NAME:
                kb_id = kb["id"]
                break

    if not kb_id:
        created = kb_mgr.create_kb(name=KB_NAME, description="真实运行验证用知识库")
        kb_id = created["id"]
        print(f"[建库] 新知识库 {kb_id}")

        files = sorted(SAMPLES.glob("*.md"))
        if not files:
            print(f"[错误] 未找到语料：{SAMPLES}")
            return 2
        print(f"[入库] {len(files)} 个文档，开始建图并调用 LLM 抽实体（这一步最慢）...")
        t0 = time.perf_counter()
        res = kb_mgr.upload_documents(kb_id, [str(f) for f in files])
        index_s = time.perf_counter() - t0
        print(f"[入库] 完成 {res.get('success')}/{len(files)}，耗时 {index_s:.1f}s")
        for d in res.get("details", []):
            status = "OK " if d.get("success") else "FAIL"
            print(f"   {status} {d.get('source')} → bm25_chunks={d.get('bm25_chunks')} "
                  f"{d.get('error', '')}")
        index_seconds = index_s
    else:
        print(f"[建库] 复用知识库 {kb_id}")
        index_seconds = None

    engine = kb_mgr.get_engine(kb_id)
    if engine is None:
        print("[错误] 引擎不可用")
        return 2

    # ---------------- 索引体检 ----------------
    stats = engine.get_stats()
    index_dir = Path(stats["working_dir"])
    graph_files = list(index_dir.glob("*.graphml")) + list(index_dir.glob("**/*.graphml"))
    graph_stat = None
    if graph_files:
        import xml.etree.ElementTree as ET
        try:
            root = ET.parse(graph_files[0]).getroot()
            ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
            nodes = len(root.findall(".//g:node", ns)) or len(root.findall(".//node"))
            edges = len(root.findall(".//g:edge", ns)) or len(root.findall(".//edge"))
            graph_stat = {"file": graph_files[0].name, "nodes": nodes, "edges": edges}
        except Exception as e:
            graph_stat = {"file": graph_files[0].name, "error": str(e)}

    print("\n[索引体检]")
    print(f"  bm25: {stats.get('bm25')}")
    print(f"  graph: {graph_stat}")
    print(f"  index_dir: {index_dir}")

    # ---------------- 管道 ----------------
    counter = {"calls": 0, "errors": 0, "llm_ms": 0, "chars_in": 0, "chars_out": 0}
    pipeline, retriever = build_pipeline(engine, settings, counter)
    print(f"\n[检索器] reranker={retriever.reranker.name}"
          f"（enabled={settings.rerank_enabled}）")

    # ---------------- 逐题 ----------------
    results = []
    print("\n" + "=" * 78)
    for i, case in enumerate(CASES, 1):
        print(f"\n[{i}/{len(CASES)}] {case['id']}  ({case['kind']})")
        print(f"  Q: {case['q']}")
        c_before = counter["calls"]
        t0 = time.perf_counter()
        try:
            out = pipeline.query(case["q"])
            err = None
        except Exception:
            out = {"answer": "", "chunks": [], "faithfulness": 0.0,
                   "status": "exception", "warning": traceback.format_exc()[-500:]}
            err = traceback.format_exc(limit=3)
        elapsed = int((time.perf_counter() - t0) * 1000)

        chunks = out.get("chunks") or []
        texts = [c.get("text", "") for c in chunks]
        cov = probe_coverage(case["probes"], texts)
        both = sum(1 for c in chunks if len(c.get("matched_by") or []) >= 2)

        rec = {
            "id": case["id"],
            "kind": case["kind"],
            "question": case["q"],
            "expect": case["expect"],
            "answer": out.get("answer", ""),
            "faithfulness": out.get("faithfulness"),
            "status": out.get("status"),
            "is_refusal": out.get("is_refusal"),
            "retries": out.get("retries"),
            "warning": out.get("warning"),
            "grounding_method": out.get("grounding_method"),
            "hallucinations": (out.get("hallucinations") or [])[:5],
            "query_ms": elapsed,
            "llm_calls": counter["calls"] - c_before,
            "probe_coverage": cov,
            "chunks_n": len(chunks),
            "dual_path_hits": both,
            "attempts": out.get("attempts", []),
            "top_chunks": [
                {
                    "source": c.get("source"),
                    "from": c.get("from"),
                    "score": round(float(c.get("score") or 0), 4),
                    "matched_by": c.get("matched_by"),
                    "rank": c.get("rank"),
                    "text": (c.get("text") or "")[:300],
                }
                for c in chunks[:6]
            ],
            "error": err,
        }
        results.append(rec)

        print(f"  A: {(out.get('answer') or '').strip()[:300]}")
        print(f"  → faithfulness={out.get('faithfulness')} status={out.get('status')} "
              f"retries={out.get('retries')} chunks={len(chunks)} dual={both} "
              f"probe={cov['hit']}/{cov['total']} {elapsed}ms llm={rec['llm_calls']}")

    # ---------------- 汇总 ----------------
    ok = [r for r in results if r["status"] == "ok"]
    low = [r for r in results if r["status"] == "low_confidence"]
    refu = [r for r in results if r["status"] in ("refusal_exhausted", "refusal")]
    exc = [r for r in results if r["status"] == "exception"]
    faiths = [r["faithfulness"] for r in results if isinstance(r["faithfulness"], (int, float))]
    covs = [r["probe_coverage"]["ratio"] for r in results
            if r["probe_coverage"]["ratio"] is not None]

    traps = [r for r in results if r["id"].startswith("trap_")]
    trap_ok = []
    trap_detail = []
    for r in traps:
        ans = r["answer"] or ""
        cov = r["probe_coverage"]["ratio"] or 0
        if r["id"] == "trap_year":
            # 正确行为有两种，都算对：
            #   ① 直接拒答；② 澄清"只有 2023/2024 数据"。
            # 唯一不能接受的是编造 2025 年的营收数字。
            admits = any(k in ans for k in ("未找到", "没有", "无法", "仅含", "不包含",
                                            "未提供", "未出现", "无从"))
            fabricated = bool(re.search(
                r"2025[^。；\n]{0,24}?(\d[\d,\.]*\s*(?:万元|亿元|元))", ans))
            ok = admits and not fabricated
            trap_detail.append({"id": r["id"], "ok": ok, "admits_unknown": admits,
                                "fabricated": fabricated, "status": r["status"]})
        else:
            ok = cov >= 0.5 and r["status"] == "ok"
            trap_detail.append({"id": r["id"], "ok": ok, "coverage": cov,
                                "status": r["status"]})
        trap_ok.append(ok)

    summary = {
        "run_at": datetime.now().isoformat(),
        "kb_id": kb_id,
        "docs": 3,
        "index_seconds": index_seconds,
        "settings": {
            "llm_model": settings.llm_model,
            "chunk_token_size": settings.chunk_token_size,
            "retrieve_top_k": settings.retrieve_top_k,
            "rerank_enabled": settings.rerank_enabled,
            "grounding_use_llm": settings.grounding_use_llm,
            "query_max_retries": settings.query_max_retries,
        },
        "index_health": {"bm25": stats.get("bm25"), "graph": graph_stat},
        "questions": len(results),
        "status_ok": len(ok),
        "status_low": len(low),
        "status_refusal": len(refu),
        "status_exception": len(exc),
        # avg_faithfulness 的分母是「真正打了分的题」：拒答/无断言是 None，不是 0（ADR-024）
        "faithfulness_scored_questions": len(faiths),
        "avg_faithfulness": round(sum(faiths) / len(faiths), 4) if faiths else None,
        "avg_probe_coverage": round(sum(covs) / len(covs), 4) if covs else None,
        "avg_query_ms": int(sum(r["query_ms"] for r in results) / len(results)),
        "total_llm_calls": counter["calls"],
        "llm_errors": counter["errors"],
        "avg_llm_calls_per_q": round(counter["calls"] / len(results), 2),
        "trap_correct": sum(trap_ok),
        "trap_total": len(traps),
        "trap_detail": trap_detail,
    }

    print("\n" + "=" * 78)
    print("[汇总]")
    for k, v in summary.items():
        if k in ("settings", "index_health"):
            continue
        print(f"  {k}: {v}")

    (run_dir / "report.json").write_text(
        json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # markdown
    lines = [
        "# 真实端到端评测报告", "",
        f"- 时间：{summary['run_at']}",
        f"- 知识库：`{kb_id}`（3 篇共约 7,000 字中文语料）",
        f"- 模型：`{settings.llm_model}` / embedding `{settings.embedding_model}`",
        f"- 切片 {settings.chunk_token_size} tok，top_k={settings.retrieve_top_k}，"
        f"重排={'开' if settings.rerank_enabled else '关'}，重试上限 {settings.query_max_retries}",
        "",
        "## 总览", "",
        "| 指标 | 值 |", "| --- | --- |",
        f"| 建库耗时 | {index_seconds if index_seconds else '复用'} s |",
        f"| PDF/文档入库 | {summary['docs']} 篇 |",
        f"| 通过（faithfulness≥阈值） | {summary['status_ok']}/{summary['questions']} |",
        f"| 低可信 | {summary['status_low']} |",
        f"| 拒答 | {summary['status_refusal']} |",
        f"| 异常 | {summary['status_exception']} |",
        f"| 平均 faithfulness | {summary['avg_faithfulness']}"
        f"（分母 {summary['faithfulness_scored_questions']} 题，拒答不计入） |",
        f"| 平均召回覆盖率 | {summary['avg_probe_coverage']} |",
        f"| 平均耗时 | {summary['avg_query_ms']} ms |",
        f"| LLM 调用（查询阶段） | {summary['total_llm_calls']} 次，均 {summary['avg_llm_calls_per_q']}/题 |",
        f"| 陷阱题判断正确 | {summary['trap_correct']}/{summary['trap_total']} |",
        "",
        "## 逐题明细", "",
    ]
    for r in results:
        ratio = r["probe_coverage"]["ratio"]
        lines += [
            f"### {r['id']} · {r['kind']}",
            "",
            f"**问**：{r['question']}",
            "",
            f"**答**：{r['answer'].strip() or '（空）'}",
            "",
            f"- faithfulness：`{r['faithfulness']}`　status：`{r['status']}`　"
            f"重试：{r['retries']}　耗时：{r['query_ms']} ms　LLM：{r['llm_calls']} 次",
            f"- 召回片段：{r['chunks_n']}　双路命中：{r['dual_path_hits']}　"
            f"关键词覆盖：{r['probe_coverage']['hit']}/{r['probe_coverage']['total']}"
            + (f"（{ratio:.0%}）" if ratio is not None else ""),
            f"- 期望：{r['expect']}",
        ]
        if r["hallucinations"]:
            lines.append("- 判为无依据的断言：" + "；".join(
                str(h.get("claim")) for h in r["hallucinations"]))
        if r["warning"]:
            lines.append(f"- 告警：{r['warning'][:200]}")
        lines.append("")
        if r["top_chunks"]:
            lines.append("<details><summary>召回片段（前 3）</summary>")
            for c in r["top_chunks"][:3]:
                lines.append(
                    f"\n- `{c['source']}` from={c['from']} score={c['score']} "
                    f"matched={c['matched_by']}\n\n  > {c['text'][:200]}")
            lines.append("\n</details>\n")

    (run_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[输出] {run_dir / 'report.md'}")
    print(f"[输出] {run_dir / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
