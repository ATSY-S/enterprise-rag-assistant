#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
耗时回归门禁：验证「答案先推、校验后补」真的生效，且没有拿质量换速度。

为什么需要这个脚本
------------------
改造后 SSE 的事件顺序变成：

    step(retrieve) → step(generate) → answer:draft → step(ground)
    → answer:verified → final

「感觉快了」不是证据。这里量三个东西：
  1. 顺序：draft 必须早于 verified、早于 final，否则前端拿不到早期答案
  2. 收益：首答可见时刻（draft）必须显著早于最终完成（final）
  3. 代价：faithfulness 与 status 不能因为提前推送而变差

统计口径
--------
同一问题跑 N 次取 P50 / P95，而不是单次。LLM 服务端抖动会让单次差 500ms 以上，
拿单次对比等于在噪声里找信号（这正是评测页那条「+150ms 变差」的成因）。

用法
----
    # 起服务后（dev.bat start）
    ./.venv/Scripts/python.exe scripts/verify_latency.py

    # 存基线，之后比对
    ./.venv/Scripts/python.exe scripts/verify_latency.py --save eval_runs/latency_baseline.json
    ./.venv/Scripts/python.exe scripts/verify_latency.py --compare eval_runs/latency_baseline.json

    # 换知识库 / 改轮次 / 自定义问题
    ./venv/Scripts/python.exe scripts/verify_latency.py --kb kb_xxxx --runs 3 --question "2024年度营业收入是多少？"

说明：这个脚本会真调 LLM，**不进 CI**。CI 里只放不依赖模型与 Key 的检查，
否则一次失败分不清是代码坏了还是上游网络抖了（同样的理由见 ci.yml 的注释）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_QUESTIONS = [
    "公司2024年度营收是多少？同比增长多少？",
    "公司软件服务收入占比多少？",
    "公司目前有多少员工？技术人员占比多少？",
]

# 阈值：首答必须比最终完成早出这么多（相对比例）
FIRST_ANSWER_RATIO_MAX = 0.70

OK = "[OK]"
BAD = "[X]"
WARN = "[!]"


# ----------------------------------------------------------------------
# 统计
# ----------------------------------------------------------------------
def pctl(vals: list[float], p: float) -> float:
    """nearest-rank 百分位。样本少时 P95 就是最大值，解读时要说明。"""
    if not vals:
        return 0.0
    s = sorted(vals)
    k = int(round((p / 100.0) * (len(s) - 1)))
    return s[max(0, min(len(s) - 1, k))]


def fmt_ms(v: float) -> str:
    return f"{v / 1000:.2f}s" if v >= 1000 else f"{v:.0f}ms"


# ----------------------------------------------------------------------
# SSE 单次采集
# ----------------------------------------------------------------------
def run_once(
    client: httpx.Client,
    base: str,
    kb_id: str,
    token: str,
    question: str,
    high_precision: bool,
    timeout: float,
) -> dict[str, Any]:
    """
    跑一次流式查询，记录各事件的到达时刻（相对请求开始）。

    返回：
      marks   —— step / draft / verified / final 的毫秒时刻（未出现为 None）
      order   —— 事件序列，用于断言顺序
      draft   —— draft 里的答案文本
      final   —— final 的完整 data
    """
    t0 = time.perf_counter()
    marks: dict[str, float | None] = {
        "step": None,
        "draft": None,
        "verified": None,
        "final": None,
    }
    order: list[str] = []
    draft_answer: str | None = None
    final_data: dict[str, Any] | None = None

    # 必须绕过答案缓存：同一问题连跑 5 次，第 2 次开始会命中缓存，
    # 首答与完成同时到达，比例断言必然失败——量到的是字典查询，不是链路。
    payload = {
        "question": question,
        "top_k": 5,
        "high_precision": high_precision,
        "use_cache": False,
        # 必须同时关掉引用对齐：命中时校验只要 6ms，draft 与 verified 几乎同刻到达，
        # 「首答早于完成」这个比例就没东西可量了。这个门禁量的是「校验后置」的效果，
        # 所以要让它走完整的 NLI 路径（对齐本身的收益由 verify_cite_align 负责）
        "verify_cite_align": False,
    }

    with client.stream(
        "POST",
        f"{base}/api/kb/{kb_id}/query/stream",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "text/event-stream",
        },
        json=payload,
        timeout=timeout,
    ) as resp:
        if resp.status_code != 200:
            body = resp.read().decode("utf-8", "ignore")[:200]
            raise RuntimeError(f"HTTP {resp.status_code}: {body}")

        event = ""
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
                continue
            if line.startswith(":"):
                continue  # 心跳
            if not line.startswith("data:"):
                continue

            raw = line[len("data:"):].strip()
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue

            elapsed = (time.perf_counter() - t0) * 1000

            if event == "step":
                order.append("step")
                if marks["step"] is None:
                    marks["step"] = elapsed
            elif event == "answer":
                kind = str(data.get("kind") or "")
                order.append(f"answer:{kind}")
                if kind == "draft":
                    if marks["draft"] is None:
                        marks["draft"] = elapsed
                        draft_answer = str(data.get("answer") or "")
                elif kind == "verified":
                    if marks["verified"] is None:
                        marks["verified"] = elapsed
            elif event == "final":
                order.append("final")
                marks["final"] = elapsed
                final_data = data.get("data") or {}
            elif event == "error":
                raise RuntimeError(str(data.get("message") or "服务端错误事件"))

    if final_data is None:
        raise RuntimeError("流结束但没有收到 final（连接被中断？）")

    return {
        "marks": marks,
        "order": order,
        "draft": draft_answer,
        "final": final_data,
    }


# ----------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------
def login(client: httpx.Client, base: str, user: str, pwd: str) -> str:
    r = client.post(
        f"{base}/api/auth/login",
        data={"username": user, "password": pwd},
        timeout=30,
    )
    if r.status_code != 200:
        raise RuntimeError(f"登录失败 HTTP {r.status_code}: {r.text[:160]}")
    token = r.json().get("access_token")
    if not token:
        raise RuntimeError("登录响应里没有 access_token")
    return token


def pick_kb(client: httpx.Client, base: str, token: str, wanted: str | None) -> str:
    r = client.get(f"{base}/api/kb", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    data = r.json()
    items = data if isinstance(data, list) else data.get("data") or []
    if not items:
        raise RuntimeError("没有知识库可用：先上传文档或确认 seed_kb_data 已加载")
    if wanted:
        for kb in items:
            if kb.get("id") == wanted:
                return wanted
        raise RuntimeError(f"找不到知识库 {wanted}，现有：{[k.get('id') for k in items]}")
    return items[0]["id"]


def main() -> int:
    ap = argparse.ArgumentParser(description="耗时回归门禁（答案先推 vs 校验后补）")
    ap.add_argument("--base", default=os.getenv("RAG_BASE", "http://127.0.0.1:8099"))
    ap.add_argument("--kb", default=None, help="知识库 id，默认取列表第一个")
    ap.add_argument("--user", default=os.getenv("DEMO_USER", "admin"))
    ap.add_argument("--password", default=os.getenv("DEMO_PASSWORD", "demo1234"))
    ap.add_argument("--runs", type=int, default=5, help="每个问题跑几次（默认 5）")
    ap.add_argument("--question", action="append", default=None, help="可重复，覆盖默认问题集")
    ap.add_argument("--high-precision", action="store_true", help="开重排（会慢很多，仅用于对比）")
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--save", default=None, help="把结果写成 JSON 基线")
    ap.add_argument("--compare", default=None, help="与基线 JSON 比对耗时与质量")
    ap.add_argument("--min-gain", type=float, default=None,
                    help="首答相对总耗时的上限比例，默认 0.70")
    args = ap.parse_args()

    ratio_max = args.min_gain if args.min_gain is not None else FIRST_ANSWER_RATIO_MAX
    questions = args.question or DEFAULT_QUESTIONS

    print("=" * 68)
    print(" 耗时回归门禁：答案先推（draft） vs 校验后补（verified）")
    print("=" * 68)
    print(f" 服务    {args.base}")
    print(f" 轮次    {args.runs} 次/题，共 {len(questions)} 题")
    print(f" 阈值    首答 P50 < 总耗时 P50 × {ratio_max:.2f}")
    print()

    failures: list[str] = []
    warnings: list[str] = []
    report: dict[str, Any] = {"base": args.base, "runs": args.runs, "questions": {}}

    with httpx.Client(timeout=args.timeout) as client:
        try:
            token = login(client, args.base, args.user, args.password)
            kb_id = pick_kb(client, args.base, token, args.kb)
        except Exception as e:  # noqa: BLE001
            print(f"{BAD} 前置失败：{e}")
            return 2

        print(f" 知识库  {kb_id}")
        print()

        all_first: list[float] = []
        all_total: list[float] = []
        all_faith: list[float] = []

        for q in questions:
            print(f"[题] {q}")
            firsts: list[float] = []
            totals: list[float] = []
            refusal_samples = 0
            order_ok = True

            for i in range(args.runs):
                try:
                    res = run_once(
                        client, args.base, kb_id, token, q,
                        args.high_precision, args.timeout,
                    )
                except Exception as e:  # noqa: BLE001
                    print(f"      {BAD} 第 {i + 1} 次失败：{e}")
                    failures.append(f"{q} 第 {i + 1} 次：{e}")
                    order_ok = False
                    continue

                m = res["marks"]
                order = res["order"]
                final = res["final"]

                # ---- 顺序断言（每次都查，因为重试会让事件变多）----
                if "answer:draft" not in order:
                    print(f"      {BAD} 第 {i + 1} 次没有 draft 事件——改造没生效")
                    failures.append(f"{q}：缺少 answer:draft 事件")
                    order_ok = False
                else:
                    if order and order[0] != "step":
                        warnings.append(f"{q}：首个事件不是 step（{order[0]}）")
                    if "final" in order and order.index("answer:draft") > order.index("final"):
                        print(f"      {BAD} 第 {i + 1} 次 draft 晚于 final")
                        failures.append(f"{q}：draft 晚于 final，前端拿不到早期答案")
                        order_ok = False
                    if "answer:verified" in order and order.index("answer:draft") > order.index("answer:verified"):
                        print(f"      {BAD} 第 {i + 1} 次 draft 晚于 verified")
                        failures.append(f"{q}：draft 晚于 verified")
                        order_ok = False

                # ---- draft 与 final 正文必须一致，否则前端会闪 ----
                if res["draft"] is not None and final.get("answer") is not None:
                    if res["draft"].strip() != str(final["answer"]).strip():
                        warnings.append(
                            f"{q}：draft 与 final 正文不同（说明触发了重检索修订）"
                        )

                if m["draft"] is None or m["final"] is None:
                    continue

                status = final.get("status")
                if status not in ("ok", "low_confidence", "refusal_exhausted"):
                    failures.append(f"{q}：异常状态 {status}")
                # 拒答题的校验走规则判定（不调 LLM），本来就没有可省的耗时，
                # 拿它算「首答/完成」比例必然接近 1.0 —— 那是指标误用，不是缺陷。
                # 所以只让真正跑了 LLM 校验的样本参与比例断言。
                if status not in ("ok", "low_confidence"):
                    refusal_samples += 1
                    continue

                firsts.append(m["draft"])
                totals.append(m["final"])
                faith = final.get("faithfulness")
                if isinstance(faith, (int, float)):
                    all_faith.append(float(faith))


            if not firsts:
                if refusal_samples:
                    print(f"      {WARN} 本题 {refusal_samples} 次均为拒答，跳过比例断言")
                else:
                    print(f"      {BAD} 本题没有成功样本")
                    failures.append(f"{q}：没有可用样本")
                print()
                continue

            f_p50, f_p95 = pctl(firsts, 50), pctl(firsts, 95)
            t_p50, t_p95 = pctl(totals, 50), pctl(totals, 95)
            saved = t_p50 - f_p50
            ratio = f_p50 / t_p50 if t_p50 else 1.0

            verdict = "OK" if ratio <= ratio_max else "BAD"
            color = OK if ratio <= ratio_max else BAD
            print()
            print(f"      首答  P50 {fmt_ms(f_p50)}  P95 {fmt_ms(f_p95)}")
            print(f"      完成  P50 {fmt_ms(t_p50)}  P95 {fmt_ms(t_p95)}")
            print(f"      提前  {fmt_ms(saved)}（首答/完成 = {ratio:.0%}，阈值 <{ratio_max:.0%}）  {color} {verdict}")
            print()

            if ratio > ratio_max:
                failures.append(
                    f"{q}：首答/完成 = {ratio:.0%}，未达到 <{ratio_max:.0%}（后置没生效或校验太快）"
                )

            all_first.extend(firsts)
            all_total.extend(totals)
            report["questions"][q] = {
                "first_p50_ms": round(f_p50),
                "first_p95_ms": round(f_p95),
                "total_p50_ms": round(t_p50),
                "total_p95_ms": round(t_p95),
                "ratio": round(ratio, 3),
                "samples": len(firsts),
                "order_ok": order_ok,
            }

    # ---------------- 汇总 ----------------
    print("-" * 68)
    if all_first and all_total:
        f_all, t_all = pctl(all_first, 50), pctl(all_total, 50)
        print(f" 总体  首答 P50 {fmt_ms(f_all)}   完成 P50 {fmt_ms(t_all)}   "
              f"首答/完成 {f_all / t_all:.0%}")
        if all_faith:
            print(f" 质量  平均可信度 {sum(all_faith) / len(all_faith):.3f}（{len(all_faith)} 个样本）")
        report["overall"] = {
            "first_p50_ms": round(f_all),
            "total_p50_ms": round(t_all),
            "ratio": round(f_all / t_all, 3) if t_all else None,
            "avg_faithfulness": round(sum(all_faith) / len(all_faith), 3) if all_faith else None,
        }

    # ---------------- 与基线比对 ----------------
    if args.compare:
        p = Path(args.compare)
        if not p.exists():
            print(f"{WARN} 基线不存在：{p}（跳过比对）")
        else:
            base = json.loads(p.read_text(encoding="utf-8"))
            bo = base.get("overall") or {}
            cur = report.get("overall") or {}
            if bo.get("first_p50_ms") and cur.get("first_p50_ms"):
                delta = cur["first_p50_ms"] - bo["first_p50_ms"]
                print(f"\n 对比基线  首答 P50 {bo['first_p50_ms']}ms → {cur['first_p50_ms']}ms "
                      f"（{delta:+d}ms，{delta / bo['first_p50_ms']:+.1%}）")
                # 300ms 噪声门限，与前端评测页口径一致
                if delta > 300:
                    failures.append(f"首答比基线慢 {delta}ms（超过 300ms 噪声门限）")
            bq = bo.get("avg_faithfulness")
            cq = cur.get("avg_faithfulness")
            if isinstance(bq, (int, float)) and isinstance(cq, (int, float)):
                if cq + 0.02 < bq:
                    failures.append(f"可信度从 {bq:.3f} 降到 {cq:.3f}——提速不能靠降质")
                else:
                    print(f" 对比基线  可信度 {bq:.3f} → {cq:.3f}（未下降）")

    if args.save:
        out = Path(args.save)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n 已保存基线：{out}")

    for w in warnings:
        print(f" {WARN} {w}")

    print("-" * 68)
    if failures:
        print(f" 结论：失败 {len(failures)} 项")
        for f in failures:
            print(f"   {BAD} {f}")
        return 1
    print(" 结论：全部通过 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
