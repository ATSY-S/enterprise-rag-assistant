"""
真实端到端评测（真调用 LLM，不是 mock）

与 tests/ 下的单测不同：这里走完整生产路径
    建库 → 上传真实文档 → MiniRAG 建图（真调 LLM 抽实体）→ BM25 落盘
    → 混合检索（图 + BM25 → RRF）→ 生成（固定上下文）→ NLI 校验 → 不通过则重检索

用法：
    python scripts/run_real_eval.py           # 默认新建知识库，每题跑 3 次
    python scripts/run_real_eval.py --keep    # 复用已有知识库（kb_real_eval）
    python scripts/run_real_eval.py --rerank  # 打开重排做对比
    python scripts/run_real_eval.py --repeat 1 --verify-repeat 1   # 快跑（分数不可复现）

为什么默认重复 3 次：faithfulness = 得分和 / claim 数，生成 temperature=0.2 让分母在
2~6 之间摆；NLI 在固定输入下也会翻（ADR-053 实测 33%）。跑一次出的分不可复现，
报告里必须同时给「中位数」和「极差」，以及校验器自己的翻转率（ADR-055）。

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
from src.eval_stability import summarize_scores, verdict_stability  # noqa: E402
from src.knowledge_base import KnowledgeBaseManager, build_pipeline  # noqa: E402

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


def build_counting_llm(engine, counter: dict):
    """把 LLM 包一层计数；装配交给 build_pipeline，评测与线上走同一套开关。"""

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

    return counting_llm


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="复用同名知识库")
    ap.add_argument("--rerank", action="store_true", help="打开重排")
    ap.add_argument("--kb-id", default=None)
    ap.add_argument("--repeat", type=int, default=3,
                    help="每题重复跑几次完整链路（默认 3，取中位数；1 = 快跑，分数不可复现）")
    ap.add_argument("--verify-repeat", type=int, default=3,
                    help="固定 (answer, chunks) 再校验几次（默认 3，用来量校验器自身的翻转率）")
    args = ap.parse_args()
    args.repeat = max(1, args.repeat)
    args.verify_repeat = max(1, args.verify_repeat)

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
    print(f"  稳定性口径：每题跑 {args.repeat} 次（取中位数），"
          f"固定输入再校验 {args.verify_repeat} 次（量翻转率）")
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
    # 装配走 knowledge_base.build_pipeline：评测和线上必须共用同一套校验开关，
    # 否则「报告写当前系统、量的是三版前的策略」。这里不传 cache——评测要吃真实成本。
    counter = {"calls": 0, "errors": 0, "llm_ms": 0, "chars_in": 0, "chars_out": 0}
    counting_llm = build_counting_llm(engine, counter)
    pipeline = build_pipeline(engine, settings, llm_call=counting_llm)
    print(f"\n[检索器] reranker={pipeline.retriever.reranker.name}"
          f"（enabled={settings.rerank_enabled}）")
    print(f"[校验] 分流={settings.verify_routing_enabled} "
          f"引用对齐={settings.verify_cite_align_enabled} "
          f"实体比对={settings.verify_entity_align_enabled} "
          f"（与线上同一套开关）")

    # ---------------- 逐题 ----------------
    results = []
    print("\n" + "=" * 78)

    def run_once(case: dict) -> dict:
        """跑一次完整链路，返回一条记录。"""
        c_before = counter["calls"]
        t0 = time.perf_counter()
        try:
            out = pipeline.query(case["q"], use_cache=False)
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

        return {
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
            # 分母：这题被切成几条断言。报告里的分数必须和它一起看（ADR-053）
            "claims": (out.get("details") or {}).get("total_claims"),
            # 全文片段（top_chunks 的 text 截到 300 字，重跑校验不能用它）
            "chunk_texts": [c.get("text") or "" for c in chunks],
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

    def measure_verifier(pipeline, answer: str, chunks: list, times: int) -> dict:
        """
        固定 (answer, chunks) 再校验 times 次，量校验器自己翻不翻。

        这一层与生成无关：输入一模一样，判定变了就只能是校验器的不确定性
        （NLI 在 temperature=0.0 下仍会翻，ADR-053 实测 33%）。
        走的是 checker 的**线上配置**——引用对齐开着时，判定是纯函数，翻转率应当是 0。
        """
        if times < 2 or not answer.strip() or not chunks:
            return {"runs": 0, "positions": 0, "unstable": [], "flip_rate": None,
                    "distribution": {}}
        verdict_runs = []
        for _ in range(times):
            check = asyncio.run(pipeline.checker.acheck(answer, chunks))
            verdict_runs.append([v["verdict"] for v in (check.get("verdicts") or [])])
        return verdict_stability(verdict_runs)

    for i, case in enumerate(CASES, 1):
        print(f"\n[{i}/{len(CASES)}] {case['id']}  ({case['kind']})")
        print(f"  Q: {case['q']}")
        runs = [run_once(case) for _ in range(args.repeat)]
        rec = runs[0]  # 首轮进报告主体，保持旧字段语义（不破坏历史对比）
        faiths = [r["faithfulness"] for r in runs]
        stability = summarize_scores(faiths)
        stability["answers_distinct"] = len({(r["answer"] or "").strip() for r in runs})
        # 分母变化是分数不可比的另一半原因，单独记下来
        stability["claim_counts"] = [r.get("claims") for r in runs]
        stability["statuses"] = [r["status"] for r in runs]

        full_chunks = [{"text": t} for t in (rec.get("chunk_texts") or [])]
        vstab = measure_verifier(pipeline, rec["answer"], full_chunks, args.verify_repeat)
        rec["stability"] = stability
        rec["verifier_stability"] = vstab
        results.append(rec)

        print(f"  A: {(rec['answer'] or '').strip()[:300]}")
        print(f"  → faithfulness={rec['faithfulness']} status={rec['status']} "
              f"retries={rec['retries']} chunks={rec['chunks_n']} dual={rec['dual_path_hits']} "
              f"probe={rec['probe_coverage']['hit']}/{rec['probe_coverage']['total']} "
              f"{rec['query_ms']}ms llm={rec['llm_calls']}")
        if args.repeat > 1:
            print(f"  ↺ {args.repeat} 次：分数 {[r['faithfulness'] for r in runs]} "
                  f"claim 数 {stability['claim_counts']} 中位数={stability['median']} "
                  f"极差={stability['spread']} 答案 {stability['answers_distinct']} 种")
        if vstab["runs"]:
            print(f"  ↺ 固定输入再校验 {vstab['runs']} 次：翻转位置 {vstab['unstable']} "
                  f"翻转率={vstab['flip_rate']}")

    # ---------------- 汇总 ----------------
    passed = [r for r in results if r["status"] == "ok"]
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
            trap_pass = admits and not fabricated
            trap_detail.append({"id": r["id"], "ok": trap_pass, "admits_unknown": admits,
                                "fabricated": fabricated, "status": r["status"]})
        else:
            trap_pass = cov >= 0.5 and r["status"] == "ok"
            trap_detail.append({"id": r["id"], "ok": trap_pass, "coverage": cov,
                                "status": r["status"]})
        trap_ok.append(trap_pass)

    # 稳定性聚合：中位数口径 + 校验器自身的翻转
    medians = [r["stability"]["median"] for r in results
               if r["stability"]["median"] is not None]
    spreads = [r["stability"]["spread"] for r in results
               if r["stability"]["spread"] is not None]
    vchecks = [r["verifier_stability"] for r in results
               if (r["verifier_stability"] or {}).get("positions")]
    flip_questions = [v for v in vchecks if (v.get("flip_rate") or 0) > 0]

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
            # 校验开关也进报告：不写清走的是哪条校验路径，跨报告比较没有意义
            "verify_routing": settings.verify_routing_enabled,
            "verify_cite_align": settings.verify_cite_align_enabled,
            "verify_entity_align": settings.verify_entity_align_enabled,
        },
        "index_health": {"bm25": stats.get("bm25"), "graph": graph_stat},
        "questions": len(results),
        "status_ok": len(passed),
        "status_low": len(low),
        "status_refusal": len(refu),
        "status_exception": len(exc),
        # avg_faithfulness 的分母是「真正打了分的题」：拒答/无断言是 None，不是 0（ADR-024）
        "faithfulness_scored_questions": len(faiths),
        "avg_faithfulness": round(sum(faiths) / len(faiths), 4) if faiths else None,
        # 重复 N 次后的口径：每题取中位数再平均，比单次均值抗分母抖动（ADR-055）
        "repeat": args.repeat,
        "verify_repeat": args.verify_repeat,
        "avg_faithfulness_median": round(sum(medians) / len(medians), 4) if medians else None,
        "unstable_questions": sum(1 for s in spreads if s > 0),
        "max_score_spread": round(max(spreads), 4) if spreads else None,
        # 校验器自身：固定输入重复校验，同一位置出现两种 verdict 就算翻
        "verifier_checked_questions": len(vchecks),
        "verifier_flip_questions": len(flip_questions),
        "avg_verifier_flip_rate": (
            round(sum(v["flip_rate"] for v in vchecks) / len(vchecks), 4) if vchecks else None
        ),
        "avg_probe_coverage": round(sum(covs) / len(covs), 4) if covs else None,
        "avg_query_ms": int(sum(r["query_ms"] for r in results) / max(1, len(results))),
        "total_llm_calls": counter["calls"],
        "llm_errors": counter["errors"],
        "avg_llm_calls_per_q": round(counter["calls"] / max(1, len(results) * args.repeat), 2),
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
        f"- 校验：分流={'开' if settings.verify_routing_enabled else '关'}，"
        f"引用对齐={'开' if settings.verify_cite_align_enabled else '关'}，"
        f"实体比对={'开' if settings.verify_entity_align_enabled else '关'}"
        f"（与线上同一套开关，装配走 build_pipeline）",
        f"- 稳定性：每题重复 {args.repeat} 次取中位数，固定输入再校验 {args.verify_repeat} 次量翻转率",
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
        f"| 平均 faithfulness（中位数口径） | {summary['avg_faithfulness_median']}"
        f"（每题重复 {summary['repeat']} 次取中位数） |",
        ("| 分数不可复现的题 | 未测（--repeat 1，单次运行不可复现） |"
         if summary["repeat"] < 2 else
         f"| 分数不可复现的题 | {summary['unstable_questions']}/{summary['questions']}"
         f"（最大极差 {summary['max_score_spread']}） |"),
        ("| 校验器翻转 | 未测（--verify-repeat 1） |"
         if summary["verify_repeat"] < 2 else
         f"| 校验器翻转 | {summary['verifier_flip_questions']}"
         f"/{summary['verifier_checked_questions']} 题"
         f"（固定输入重复校验 {summary['verify_repeat']} 次） |"),
        f"| 平均召回覆盖率 | {summary['avg_probe_coverage']} |",
        f"| 平均耗时 | {summary['avg_query_ms']} ms |",
        f"| LLM 调用（查询阶段） | {summary['total_llm_calls']} 次，均 {summary['avg_llm_calls_per_q']}/题 |",
        f"| 陷阱题判断正确 | {summary['trap_correct']}/{summary['trap_total']} |",
        "",
        "## 逐题明细", "",
    ]
    for r in results:
        ratio = r["probe_coverage"]["ratio"]
        st = r.get("stability") or {}
        vs = r.get("verifier_stability") or {}
        lines += [
            f"### {r['id']} · {r['kind']}",
            "",
            f"**问**：{r['question']}",
            "",
            f"**答**：{r['answer'].strip() or '（空）'}",
            "",
            f"- faithfulness：`{r['faithfulness']}`　status：`{r['status']}`　"
            f"重试：{r['retries']}　耗时：{r['query_ms']} ms　LLM：{r['llm_calls']} 次",
            f"- 稳定性：{st.get('n', 0)} 次分数 {st.get('distinct') or '—'}"
            f"　中位数 {st.get('median')}　极差 {st.get('spread')}"
            f"　claim 数 {st.get('claim_counts')}　答案 {st.get('answers_distinct')} 种",
            f"- 校验器：固定输入重复 {vs.get('runs', 0)} 次"
            f"　翻转位置 {vs.get('unstable') if vs.get('unstable') is not None else '—'}"
            f"　翻转率 {vs.get('flip_rate')}",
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
