"""
诊断：同一条答案连跑两次，faithfulness 出现 1.0 与 0.333。

口径很重要：**必须用「产生这条答案的那一次检索结果」去重跑校验**。
第一次写这个脚本时，我用的是 `retriever.retrieve(question, top_k=5)` 重新检索，
拿到的是另一批片段——答案引的是 [1][3]，而新上下文里没有那两条证据，
于是「隔离 NLI」这一组测出来的其实不是抖动，是「证据换了」。

所以现在：先跑一次管道（进程内），把 answer 与**它自己用过的 chunks** 一起拿住，
再固定这两个输入反复跑校验。

三段：
  A. 固定答案 + 固定完整上下文，连跑 N 次 NLI
     → verdict 是否翻转（上游模型在 temperature=0 下的真实稳定性）
  B. 同一答案，上下文换成 REST 返回的 200 字预览（api.py:706 的截断）
     → 证明「证据被截断」会系统性改变判定（线上不走这条路，但读了 REST chunks
        再去复核答案的人会踩到）
  C. 整条链路连跑 M 次（绕过缓存）
     → 生成 temperature=0.2，答案每次可能不同，claim 数也不同；
       faithfulness 的分母是 claim 数，分母一动，分数就不可比

用法：
  python scripts/diag_nli_jitter.py --question "公司在全国设有哪几个分支机构？" --runs 8 --pipe-runs 4
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from openai import AsyncOpenAI  # noqa: E402

from src.config import get_settings  # noqa: E402
from src.grounding import GroundingChecker  # noqa: E402


def sig(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:8]


class Recorder:
    """包一层真实 LLM，把每次原始返回留下来——只看分数永远查不出原因。"""

    def __init__(self, client: AsyncOpenAI, model: str):
        self.client = client
        self.model = model
        self.raw: list[str] = []

    async def __call__(self, messages, temperature=0.0, max_tokens=1500, **kw):
        resp = await self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        self.raw.append(resp.choices[0].message.content or "")
        return self.raw[-1]


def parse_raw(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except Exception:
        return {"ok": False, "indexes": [], "verdicts": []}
    items = data.get("verdicts") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {"ok": False, "indexes": [], "verdicts": []}
    return {
        "ok": True,
        "n": len(items),
        "indexes": [it.get("i") for it in items if isinstance(it, dict)],
        "verdicts": [str(it.get("v", "")).lower() for it in items if isinstance(it, dict)],
    }


async def repeat_nli(label: str, answer: str, chunks: list[dict], runs: int) -> dict:
    settings = get_settings()
    client = AsyncOpenAI(
        api_key=settings.openai_api_key, base_url=settings.openai_api_base, timeout=60.0
    )
    rec = Recorder(client, settings.llm_model)
    checker = GroundingChecker(llm_call=rec, use_llm=True, routing_enabled=False)

    claims = checker.extract_claims(answer)
    ctx_text = "\n".join(c.get("text") or "" for c in chunks)

    print("=" * 78)
    print(label)
    print("=" * 78)
    print(f"答案 {len(answer)} 字（{sig(answer)}）  claim {len(claims)} 条（{sig('|'.join(claims))}）")
    print(f"上下文 {len(chunks)} 条 / {len(ctx_text)} 字（{sig(ctx_text)}）")
    for i, c in enumerate(claims, 1):
        print(f"  claim{i}: {c[:76]}")

    if not claims or checker._detect_refusal(answer)[0]:
        print("！拒答或无断言 → 不会调 LLM，无抖动可测。换个问题。\n")
        return {"skipped": True, "combos": set(), "faiths": [], "raw_sigs": set()}
    print()

    rows = []
    for k in range(1, runs + 1):
        rep = await checker.acheck(answer, chunks)
        if not rec.raw:
            print("！本次未发起 LLM 调用（分流），跳过\n")
            return {"skipped": True, "combos": set(), "faiths": [], "raw_sigs": set()}
        rows.append(
            {
                "run": k,
                "faith": rep["faithfulness"],
                "verdicts": [v["verdict"] for v in rep["verdicts"]],
                "raw_sig": sig(rec.raw[-1]),
                "parsed": parse_raw(rec.raw[-1]),
            }
        )

    print(f"{'run':>3} {'faith':>6} {'raw':>9}  verdict")
    for r in rows:
        print(f"{r['run']:>3} {str(r['faith']):>6} {r['raw_sig']:>9}  {','.join(r['verdicts'])}")

    combos = {tuple(r["verdicts"]) for r in rows}
    print()
    print(f"faithfulness 取值 : {sorted({r['faith'] for r in rows})}")
    print(f"verdict 组合种类  : {len(combos)}/{len(rows)}")
    print(f"原始返回种类      : {len({r['raw_sig'] for r in rows})}/{len(rows)}")
    print()

    if len(combos) > 1:
        print("同一输入下判定翻转，原始返回对照：")
        base = rows[0]
        diff = next(r for r in rows[1:] if r["verdicts"] != base["verdicts"])
        for tag, r in (("A", base), ("B", diff)):
            print(f"  {tag} run{r['run']}: {r['parsed']['verdicts']} indexes={r['parsed']['indexes']}")
            print(f"     {rec.raw[r['run'] - 1][:280].replace(chr(10), ' ')}")
        print()
    return {
        "skipped": False,
        "combos": combos,
        "faiths": [r["faith"] for r in rows],
        "raw_sigs": {r["raw_sig"] for r in rows},
    }


async def one_query(pipeline, question: str) -> dict:
    return await pipeline.aquery(question, use_cache=False, verify_routing=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.getenv("RAG_BASE", "http://127.0.0.1:8099"))
    ap.add_argument("--user", default=os.getenv("DEMO_USER", "admin"))
    ap.add_argument("--password", default=os.getenv("DEMO_PASSWORD", "demo1234"))
    ap.add_argument("--kb", default=os.getenv("DEMO_KB", ""))
    ap.add_argument("--question", default="公司在全国设有哪几个分支机构？")
    ap.add_argument("--runs", type=int, default=8)
    ap.add_argument("--pipe-runs", type=int, default=4)
    ap.add_argument("--no-preview-phase", action="store_true")
    args = ap.parse_args()

    settings = get_settings()
    from src.knowledge_base import KnowledgeBaseManager

    mgr = KnowledgeBaseManager(settings.working_dir)

    kb = args.kb
    if not kb:
        with httpx.Client() as http:
            tok = http.post(
                f"{args.base}/api/auth/login",
                data={"username": args.user, "password": args.password},
                timeout=30.0,
            ).json()["access_token"]
            res = http.get(f"{args.base}/api/kb", headers={"Authorization": f"Bearer {tok}"}).json()
            items = res if isinstance(res, list) else res.get("data") or []
            kb = items[0]["id"]
            print(f"[准备] 知识库 {kb}（{items[0].get('name')}）")

    pipeline = mgr.get_query_pipeline(kb)
    if pipeline is None:
        print("拿不到管道，检查 kb_id")
        return 2

    first = asyncio.run(one_query(pipeline, args.question))
    answer = first.get("answer") or ""
    chunks = first.get("chunks") or []
    print(f"[准备] 管道自身判定 faithfulness={first.get('faithfulness')} "
          f"method={first.get('grounding_method')} verdicts="
          f"{[v['verdict'] for v in (first.get('details') or {}).get('verdicts', [])]}")

    a = asyncio.run(repeat_nli("A. 固定答案 + 固定完整上下文（隔离 NLI）", answer, chunks, args.runs))

    b = {"skipped": True, "combos": set(), "faiths": [], "raw_sigs": set()}
    if not args.no_preview_phase:
        preview = [dict(c, text=(c.get("text") or "")[:200]) for c in chunks]
        b = asyncio.run(
            repeat_nli("B. 同一答案，上下文只给 200 字预览（REST 截断口径）",
                       answer, preview, args.runs)
        )

    print("=" * 78)
    print("C. 同一问题连跑整条链路（生成 temperature=0.2，绕过缓存）")
    print("=" * 78)
    rows = []
    for k in range(1, args.pipe_runs + 1):
        d = asyncio.run(one_query(pipeline, args.question))
        ans = d.get("answer") or ""
        claims = d.get("claims") or []  # 顶层字段；details 里只有统计值
        verdicts = [v["verdict"] for v in (d.get("verdicts") or [])]
        rows.append({"ans": ans, "claims": claims, "faith": d.get("faithfulness")})
        print(f"run{k}  faith={d.get('faithfulness')}  claim 数={len(claims)}  "
              f"答案={sig(ans)}  {','.join(verdicts)}")
        print(f"      {ans[:150].replace(chr(10), ' / ')}")

    print()
    print("---- 结论 ----")
    if a["skipped"]:
        print("A 段被跳过（拒答/无断言），换一个问题再跑。")
    else:
        print(f"A 固定输入重跑：verdict 组合 {len(a['combos'])}/{args.runs} 种，"
              f"faithfulness {sorted(set(a['faiths']))}，原始返回 {len(a['raw_sigs'])} 种")
        if len(a["combos"]) == 1 and len(a["raw_sigs"]) > 1:
            print("   → 措辞在变，判定没变：这一层是稳定的。")
        elif len(a["combos"]) > 1:
            print("   → 同一输入下判定会翻：上游 temperature=0 不代表确定性。")

    if not b["skipped"]:
        print(f"B 只给预览    ：verdict 组合 {len(b['combos'])}/{args.runs} 种，"
              f"faithfulness {sorted(set(b['faiths']))}")
        if a["faiths"] and b["faiths"] and set(a["faiths"]) != set(b["faiths"]):
            print("   → 证据被截断后整段判定偏移：拿 REST 的 chunks.text 去复核答案会得出不同结论。")

    n_ans = len({sig(r["ans"]) for r in rows})
    n_claims = len({tuple(r["claims"]) for r in rows})
    print(f"C 整条链路    ：答案 {n_ans}/{args.pipe_runs} 种，claim 集合 {n_claims}/{args.pipe_runs} 种，"
          f"claim 数 {[len(r['claims']) for r in rows]}，"
          f"faithfulness {[r['faith'] for r in rows]}")
    if n_claims > 1:
        print("   → 分母（claim 数）在变：faithfulness = 得分和 / claim 数，")
        print("     同一份报告里两次运行的分数不可比，这不是校验器抖动。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
