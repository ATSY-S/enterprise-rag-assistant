#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
答案缓存门禁：命中要真的快，而且不能把指标做假。

为什么单独一个脚本
------------------
缓存最容易出的不是「没命中」，而是「命中得太好看」：

  1. 命中后 query_time_ms 变成 3ms —— 评测页的耗时曲线立刻变漂亮，
     下次没人分得清「系统真的变快了」还是「都被缓存接住了」（ADR-050）
  2. 命中后不推 draft / verified 事件 —— REST 看着正常，前端一直转圈
  3. 换了 top_k / 开了重排还能命中 —— 说明 key 漏了维度，答案串了
  4. 知识库改了还能命中 —— 最严重的一条，用户会认为系统在骗他

所以这里量四类东西：命中真的快、内容完全一致、指标不掺水、维度不串。

用法
----
    # 服务在跑（dev.bat start）
    ./.venv/Scripts/python.exe scripts/verify_cache.py

    # 指定知识库 / 换问题
    ./.venv/Scripts/python.exe scripts/verify_cache.py --kb kb_xxxx --question "2024年度营收是多少？"

说明：会真调 LLM（第一次冷查询），**不进 CI**——CI 没有 Key。
不依赖 LLM 的那部分断言在 tests/test_answer_cache.py 里。

前置：需要 admin 权限（要用 /api/cache/clear 制造确定性起点）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

import httpx

DEFAULT_QUESTION = "公司2024年度营收是多少？同比增长多少？"

# 命中耗时的硬上限：管道内部实测 ~2ms，HTTP 往返 + 鉴权 + 日志留在 500ms 内
# 已经非常宽松，超过它就说明「命中」其实又跑了一遍链路。
HOT_MAX_MS = 500
# 命中相对冷查询的比例上限
HOT_RATIO_MAX = 0.20

OK = "[OK]"
BAD = "[X]"
WARN = "[!]"


class Report:
    def __init__(self) -> None:
        self.checks: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append((name, ok, detail))
        print(f" {OK if ok else BAD} {name:<34} {detail}")
        return ok

    @property
    def failed(self) -> list[str]:
        return [n for n, ok, _ in self.checks if not ok]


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
        if any(k.get("id") == wanted for k in items):
            return wanted
        raise RuntimeError(f"找不到知识库 {wanted}")
    # 优先挑有文档的，避免拿到空库
    items.sort(key=lambda k: k.get("doc_count", 0), reverse=True)
    return items[0]["id"]


def clear_cache(client: httpx.Client, base: str, headers: dict[str, str]) -> int:
    r = client.post(f"{base}/api/cache/clear", json={}, headers=headers, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"清缓存失败 HTTP {r.status_code}: {r.text[:160]}")
    return int(r.json()["data"]["cleared"])


def ask_rest(
    client: httpx.Client,
    base: str,
    kb_id: str,
    headers: dict[str, str],
    question: str,
    *,
    use_cache: bool = True,
    top_k: int = 5,
    high_precision: bool = False,
) -> tuple[dict[str, Any], int]:
    t0 = time.perf_counter()
    r = client.post(
        f"{base}/api/kb/{kb_id}/query",
        headers=headers,
        json={
            "question": question,
            "top_k": top_k,
            "high_precision": high_precision,
            "use_cache": use_cache,
        },
        timeout=180,
    )
    wall = int((time.perf_counter() - t0) * 1000)
    if r.status_code != 200:
        raise RuntimeError(f"查询失败 HTTP {r.status_code}: {r.text[:200]}")
    return r.json()["data"], wall


def ask_stream(
    client: httpx.Client,
    base: str,
    kb_id: str,
    headers: dict[str, str],
    question: str,
    *,
    use_cache: bool = True,
    top_k: int = 5,
) -> tuple[dict[str, Any], list[str], dict[str, Any], int]:
    """
    跑一次 SSE，返回 (draft 事件, 事件顺序, final data, 端到端耗时)。

    前端走的就是这条链路：只测 REST 会漏掉「命中时事件没发」这类问题。
    """
    t0 = time.perf_counter()
    order: list[str] = []
    draft: dict[str, Any] = {}
    final: dict[str, Any] = {}

    with client.stream(
        "POST",
        f"{base}/api/kb/{kb_id}/query/stream",
        headers={**headers, "Accept": "text/event-stream"},
        json={
            "question": question,
            "top_k": top_k,
            "high_precision": False,
            "use_cache": use_cache,
        },
        timeout=180,
    ) as resp:
        if resp.status_code != 200:
            body = resp.read().decode("utf-8", "ignore")[:200]
            raise RuntimeError(f"流式查询失败 HTTP {resp.status_code}: {body}")

        event = ""
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
                continue
            if line.startswith(":") or not line.startswith("data:"):
                continue
            raw = line[len("data:"):].strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue

            if event == "step":
                order.append(f"step:{payload.get('key')}")
            elif event == "answer":
                kind = str(payload.get("kind") or "")
                order.append(f"answer:{kind}")
                if kind == "draft" and not draft:
                    draft = payload
            elif event == "final":
                order.append("final")
                final = payload.get("data") or {}
            elif event == "error":
                raise RuntimeError(str(payload.get("message") or "服务端错误事件"))

    wall = int((time.perf_counter() - t0) * 1000)
    if not final:
        raise RuntimeError("流结束但没有 final（连接被中断？）")
    return draft, order, final, wall


def main() -> int:
    ap = argparse.ArgumentParser(description="答案缓存门禁")
    ap.add_argument("--base", default=os.getenv("RAG_BASE", "http://127.0.0.1:8099"))
    ap.add_argument("--kb", default=None)
    ap.add_argument("--user", default=os.getenv("DEMO_USER", "admin"))
    ap.add_argument("--password", default=os.getenv("DEMO_PASSWORD", "demo1234"))
    ap.add_argument("--question", default=DEFAULT_QUESTION)
    args = ap.parse_args()

    rep = Report()
    print("=" * 70)
    print(" 答案缓存门禁：命中要快、内容要一致、指标不许掺水")
    print("=" * 70)
    print(f" 服务    {args.base}")

    with httpx.Client(timeout=180) as client:
        try:
            token = login(client, args.base, args.user, args.password)
            headers = {"Authorization": f"Bearer {token}"}
            kb_id = pick_kb(client, args.base, token, args.kb)
            cleared = clear_cache(client, args.base, headers)
        except Exception as e:  # noqa: BLE001
            print(f"{BAD} 前置失败：{e}")
            return 2

        print(f" 知识库  {kb_id}（已清空 {cleared} 条旧缓存）")
        print(f" 问题    {args.question}\n")

        q = args.question

        # ---------------- 1. 冷 → 热 ----------------
        try:
            cold, cold_ms = ask_rest(client, args.base, kb_id, headers, q)
        except Exception as e:  # noqa: BLE001
            print(f"{BAD} 冷查询失败：{e}")
            return 2

        rep.check("首次提问未命中缓存", cold.get("cached") is False,
                  f"cached={cold.get('cached')} 耗时 {cold_ms}ms")
        rep.check("首次提问是可缓存状态", cold.get("status") == "ok",
                  f"status={cold.get('status')}（非 ok 不缓存是预期行为）")

        try:
            hot, hot_ms = ask_rest(client, args.base, kb_id, headers, q)
        except Exception as e:  # noqa: BLE001
            print(f"{BAD} 重复提问失败：{e}")
            return 2

        rep.check("重复提问命中缓存", hot.get("cached") is True,
                  f"cached={hot.get('cached')} 耗时 {hot_ms}ms")

        ratio = hot_ms / cold_ms if cold_ms else 1.0
        rep.check(
            "命中确实快",
            hot_ms <= HOT_MAX_MS and ratio <= HOT_RATIO_MAX,
            f"{cold_ms}ms → {hot_ms}ms（{ratio:.1%}，阈值 ≤{HOT_RATIO_MAX:.0%} 且 ≤{HOT_MAX_MS}ms）",
        )
        rep.check("命中耗时字段合理", isinstance(hot.get("cache_served_ms"), int),
                  f"cache_served_ms={hot.get('cache_served_ms')}")

        # 内容一致：缓存绝不能改变答案
        rep.check("答案正文完全一致", (cold.get("answer") or "").strip() == (hot.get("answer") or "").strip(),
                  f"{len(cold.get('answer') or '')} 字")
        rep.check("可信度一致", cold.get("faithfulness") == hot.get("faithfulness"),
                  f"{cold.get('faithfulness')} → {hot.get('faithfulness')}")
        rep.check("引用片段数一致", len(cold.get("chunks") or []) == len(hot.get("chunks") or []),
                  f"{len(cold.get('chunks') or [])} 条")
        rep.check("逐句判定一致",
                  (cold.get("claim_verdicts") or []) == (hot.get("claim_verdicts") or []),
                  f"{len(cold.get('claim_verdicts') or [])} 条判定")

        # 关键：指标不许掺水
        rep.check(
            "query_time_ms 保持原始成本",
            hot.get("query_time_ms") == cold.get("query_time_ms"),
            f"{cold.get('query_time_ms')}ms → {hot.get('query_time_ms')}ms（缓存不该让耗时指标变漂亮）",
        )
        rep.check(
            "原始成本单独透出",
            hot.get("cache_original_query_time_ms") == cold.get("query_time_ms"),
            f"cache_original_query_time_ms={hot.get('cache_original_query_time_ms')}",
        )
        rep.check("缓存年龄可解释", isinstance(hot.get("cache_age_ms"), int) and hot["cache_age_ms"] >= 0,
                  f"age={hot.get('cache_age_ms')}ms / TTL={hot.get('cache_ttl_s')}s")

        # ---------------- 2. 维度隔离 ----------------
        bypass, bypass_ms = ask_rest(client, args.base, kb_id, headers, q, use_cache=False)
        rep.check("use_cache=false 真绕过", bypass.get("cached") is False,
                  f"cached={bypass.get('cached')} 耗时 {bypass_ms}ms")

        other_k, _ = ask_rest(client, args.base, kb_id, headers, q, top_k=3)
        rep.check("换 top_k 不共用缓存", other_k.get("cached") is False,
                  f"top_k=3 cached={other_k.get('cached')}")
        other_k2, _ = ask_rest(client, args.base, kb_id, headers, q, top_k=3)
        rep.check("换 top_k 后再次命中", other_k2.get("cached") is True,
                  f"top_k=3 第二次 cached={other_k2.get('cached')}")

        # ---------------- 3. SSE 路径（前端真正走的）----------------
        draft0, order0, final0, _ = ask_stream(client, args.base, kb_id, headers, q,
                                              use_cache=False)
        rep.check("流式冷查询无 cache 步骤",
                  not any(s == "step:cache" for s in order0),
                  " → ".join(order0[-4:]))

        draft1, order1, final1, stream_hot_ms = ask_stream(client, args.base, kb_id, headers, q)
        rep.check("流式命中带 cache 步骤", "step:cache" in order1, " → ".join(order1))
        rep.check("命中时仍推 draft 事件", "answer:draft" in order1 and draft1.get("cached") is True,
                  f"draft.cached={draft1.get('cached')}")
        rep.check("命中时仍推 verified 事件", "answer:verified" in order1,
                  f"final.cached={final1.get('cached')}")
        rep.check("命中不重复推检索/校验步骤",
                  sum(1 for s in order1 if s.startswith("step:")) == 1,
                  f"{sum(1 for s in order1 if s.startswith('step:'))} 个步骤")
        rep.check("流式命中耗时可接受", stream_hot_ms <= HOT_MAX_MS, f"{stream_hot_ms}ms")

        # ---------------- 4. 观测与清空 ----------------
        stats = client.get(f"{args.base}/api/cache/stats", headers=headers, timeout=30)
        ok_stats = stats.status_code == 200
        sdata = stats.json().get("data", {}) if ok_stats else {}
        rep.check("缓存统计可观测", ok_stats and sdata.get("hits", 0) >= 2,
                  f"hits={sdata.get('hits')} misses={sdata.get('misses')} "
                  f"entries={sdata.get('entries')} hit_rate={sdata.get('hit_rate')}")

        cleared2 = clear_cache(client, args.base, headers)
        after, _ = ask_rest(client, args.base, kb_id, headers, q)
        rep.check("清空后不再命中", after.get("cached") is False,
                  f"清掉 {cleared2} 条后 cached={after.get('cached')}")

    print("-" * 70)
    if rep.failed:
        print(f" 结论：失败 {len(rep.failed)} 项")
        for n in rep.failed:
            print(f"   {BAD} {n}")
        return 1
    print(" 结论：全部通过 ✓（命中快、内容一致、指标未掺水、维度未串）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
