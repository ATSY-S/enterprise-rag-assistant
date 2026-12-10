#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
校验分流门禁：快校省下的时间，不能是用漏判换来的。

为什么单独一个脚本
------------------
分流的风险只有一个，但它很致命：**规则把一句错话判成了"有原文支撑"**。
覆盖率、方向词、数字这些触发器都是启发式，没有 LLM 兜底，
所以必须用「同一个问题、同一份答案、两次不同的校验策略」去对答案：

  关分流（全 LLM）  → 这道题该得多少分
  开分流（可能快校）→ 系统实际给了多少分

只要出现「关的时候不通过、开的时候通过」，就是分流放过了坏答案，直接红。

另外量三件工程上的事：
  1. 分流率——这套判据在当前语料上到底有没有用（低了就说明收益有限，要如实说）
  2. 省下的时间——快校相对全 LLM 的墙钟差
  3. 契约——`verification_route` 与 `grounding_method` 必须一致，
     显式指定分流的请求不能进缓存（否则 A/B 两组互相命中对方结果）

用法
----
    ./.venv/Scripts/python.exe scripts/verify_routing.py
    ./.venv/Scripts/python.exe scripts/verify_routing.py --question "年假有几天？" --question "报销标准是什么？"
    ./.venv/Scripts/python.exe scripts/verify_routing.py --json eval_runs/routing.json

说明：每题 2 次 LLM 调用，**不进 CI**（CI 没有 Key）。
纯函数层面的断言在 tests/test_claim_router.py 里，不依赖网络。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from typing import Any

import httpx

# 问题按「答案会不会是原文重述」来配：
#   前 4 题是制度/组织的定性描述，最可能生成"重述式"答案 → 分流的目标场景
#   后 2 题一定带数字或否定 → 必须走 LLM，用来验「该拦的都拦住了」
# 换语料时要一起换，否则会拿一堆拒答题空跑（拒答不会触发分流）
DEFAULT_QUESTIONS = [
    "公司的产品体系包含哪几条产品线？",
    "客户案例主要覆盖哪些行业？",
    "研发部和运维部的汇报关系分别是怎样的？",
    "成都研发分中心的定位是什么？",
    "公司2024年度营收是多少？同比增长多少？",
    "西安和杭州设有办公场所吗？",
]

OK = "[OK]"
BAD = "[X]"
INFO = "[--]"


class Report:
    def __init__(self) -> None:
        self.checks: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append((name, ok, detail))
        print(f" {OK if ok else BAD} {name:<36} {detail}")
        return ok

    def note(self, text: str) -> None:
        print(f" {INFO} {text}")

    @property
    def failed(self) -> list[str]:
        return [n for n, ok, _ in self.checks if not ok]


def login(client: httpx.Client, base: str, user: str, pwd: str) -> str:
    r = client.post(
        f"{base}/api/auth/login", data={"username": user, "password": pwd}, timeout=30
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
    items.sort(key=lambda k: k.get("doc_count", 0), reverse=True)
    return items[0]["id"]


def clear_cache(client: httpx.Client, base: str, headers: dict[str, str]) -> int:
    r = client.post(f"{base}/api/cache/clear", json={}, headers=headers, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"清缓存失败 HTTP {r.status_code}: {r.text[:160]}")
    return int(r.json()["data"]["cleared"])


def ask(
    client: httpx.Client,
    base: str,
    kb_id: str,
    headers: dict[str, str],
    question: str,
    *,
    routing: bool | None,
    use_cache: bool = False,
    top_k: int = 5,
) -> tuple[dict[str, Any], int]:
    body: dict[str, Any] = {
        "question": question,
        "top_k": top_k,
        "high_precision": False,
        "use_cache": use_cache,
    }
    if routing is not None:
        body["verify_routing"] = routing
    t0 = time.perf_counter()
    r = client.post(
        f"{base}/api/kb/{kb_id}/query", headers=headers, json=body, timeout=180
    )
    wall = int((time.perf_counter() - t0) * 1000)
    if r.status_code != 200:
        raise RuntimeError(f"查询失败 HTTP {r.status_code}: {r.text[:200]}")
    return r.json()["data"], wall


def mechanism_selfcheck(rep: Report) -> None:
    """
    先证明「开关没坏」，再看「在本语料上触发几次」。

    没有这一步，跑出 0% 时分不清是语料没有定性答案，还是触发器/接线写坏了。
    合成样本不碰知识库、也不碰网络——它测的是机制本身。
    """
    # 脚本从 scripts/ 下跑时，项目根不在 sys.path 里
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from src.grounding import GroundingChecker

    calls = {"n": 0}

    async def fake_llm(messages, **kwargs):  # noqa: ARG001
        calls["n"] += 1
        return '{"verdicts":[{"i":1,"v":"supported","cite":1,"why":"原文一致"}]}'

    chunk = [
        {
            "text": "员工可申请远程办公，需部门负责人在系统中审批通过后执行。",
            "source": "demo.md",
        }
    ]
    checker = GroundingChecker(llm_call=fake_llm, use_llm=True, routing_enabled=True)

    plain = asyncio.run(
        checker.acheck("员工可申请远程办公，需部门负责人在系统中审批通过后执行。", chunk)
    )
    rep.check("机制自检：逐字重述触发规则快校", plain["method"] == "rule_fast", plain["method"])
    rep.check("机制自检：快校一次 LLM 都没调", calls["n"] == 0, f"llm_calls={calls['n']}")

    calls["n"] = 0
    swapped = asyncio.run(
        checker.acheck("员工可申请远程办公，需陈志远审批通过后方可执行。", chunk)
    )
    rep.check(
        "机制自检：换成人名后必须走 LLM",
        swapped["method"] == "llm_nli" and calls["n"] == 1,
        f"{swapped['method']} llm_calls={calls['n']} "
        f"reasons={swapped['details'].get('route_reasons')}",
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.getenv("RAG_BASE", "http://127.0.0.1:8099"))
    ap.add_argument("--kb", default=None)
    ap.add_argument("--user", default=os.getenv("DEMO_USER", "admin"))
    ap.add_argument("--password", default=os.getenv("DEMO_PASSWORD", "demo1234"))
    ap.add_argument("--question", action="append", dest="questions")
    ap.add_argument("--json", default=None, help="把逐题结果写到这个路径")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    questions = args.questions or DEFAULT_QUESTIONS
    rep = Report()
    rows: list[dict[str, Any]] = []

    mechanism_selfcheck(rep)

    with httpx.Client() as client:
        token = login(client, base, args.user, args.password)
        headers = {"Authorization": f"Bearer {token}"}
        kb_id = pick_kb(client, base, token, args.kb)
        rep.note(f"知识库 {kb_id}，{len(questions)} 个问题，每题跑 2 次（全 LLM / 允许分流）")
        cleared = clear_cache(client, base, headers)
        rep.note(f"清空答案缓存 {cleared} 条（保证两次都是冷启动）")

        fast_cases = 0
        slow_total = 0
        fast_total = 0
        comparable = 0

        for q in questions:
            off, t_off = ask(client, base, kb_id, headers, q, routing=False)
            on, t_on = ask(client, base, kb_id, headers, q, routing=True)

            route = (on.get("verification_route") or "").lower()
            method = (on.get("grounding_method") or "").lower()
            off_method = (off.get("grounding_method") or "").lower()

            row = {
                "question": q,
                "route": route,
                "method": method,
                "off_method": off_method,
                "faithfulness_on": on.get("faithfulness"),
                "faithfulness_off": off.get("faithfulness"),
                "status_on": on.get("status"),
                "status_off": off.get("status"),
                "wall_on_ms": t_on,
                "wall_off_ms": t_off,
                "cached": on.get("cached"),
            }
            rows.append(row)

            print(f"\n  · {q}")
            rep.note(
                f"关分流 {off_method or '-'} {off.get('faithfulness')} ({t_off}ms) | "
                f"开分流 {method or '-'} route={route or '-'} "
                f"{on.get('faithfulness')} ({t_on}ms)"
            )

            # ---- 契约：method 与 route 必须自洽 ----
            if route == "fast":
                fast_cases += 1
                rep.check(
                    f"「{q[:10]}…」快校的 method 是 rule_fast",
                    method == "rule_fast",
                    f"method={method}",
                )
            else:
                rep.check(
                    f"「{q[:10]}…」未快校时不出现 rule_fast",
                    method != "rule_fast",
                    f"method={method} route={route}",
                )

            # ---- 显式指定分流不进缓存 ----
            rep.check(
                f"「{q[:10]}…」显式分流的请求不命中缓存",
                on.get("cached") is False,
                f"cached={on.get('cached')}",
            )

            if off_method not in ("llm_nli", "rule_fast"):
                # LLM 挂了 / 校验被关，这题没有可比基准，跳过一致性断言
                rep.note(f"    上游校验不可用（{off_method}），跳过一致性对比")
                continue

            comparable += 1
            slow_total += t_off
            fast_total += t_on

            # ---- 核心断言：快校不能放过 LLM 会拒的答案 ----
            if route == "fast":
                rep.check(
                    f"「{q[:10]}…」快校与全 LLM 结论一致",
                    on.get("status") == off.get("status") == "ok",
                    f"on={on.get('status')} off={off.get('status')} "
                    f"off_faith={off.get('faithfulness')}",
                )
                if off.get("status") == "ok":
                    saved = t_off - t_on
                    rep.note(f"    快校省下 {saved}ms（{t_off} → {t_on}）")
            elif (off.get("faithfulness") is None) != (on.get("faithfulness") is None):
                rep.check(
                    f"「{q[:10]}…」两路都判出了分数",
                    False,
                    f"on={on.get('faithfulness')} off={off.get('faithfulness')}",
                )

    print("\n" + "=" * 62)
    if comparable:
        ratio = fast_cases / comparable
        print(f" 分流率：{fast_cases}/{comparable} = {ratio:.0%}")
        if fast_cases:
            print(f" 墙钟合计：全 LLM {slow_total}ms → 允许分流 {fast_total}ms")
        else:
            # 要如实报：分流判据保守，在本语料上没有触发就是没有收益，
            # 不能拿「机制已上线」当成果
            print(" 未触发分流：本批答案都含数字/标识符/方向词，或字面覆盖率不达标")
        if ratio < 0.2:
            # 0% 不是失败：本项目的语料（年报/组织架构/产品）答案几乎都带数字，
            # 判据保守的必然结果就是一次都不触发。ADR-051 记录了这次实测。
            print(" 提示：分流率偏低是预期结果（数字密集语料）。所以这个功能默认关闭，")
            print("       要提速不能靠放宽 VERIFY_ROUTER_MIN_COVERAGE（会放过人名替换），")
            print("       该走 ⑤ 引用 span 对齐。见 ADR-051")
    else:
        print(" 没有可比样本（上游 LLM 全程不可用）")

    failed = rep.failed
    print(f"\n {len(rep.checks) - len(failed)}/{len(rep.checks)} 通过")
    if failed:
        print(" 失败项：")
        for name in failed:
            print(f"   - {name}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "kb_id": kb_id,
                    "fast_cases": fast_cases,
                    "comparable": comparable,
                    "wall_off_ms": slow_total,
                    "wall_on_ms": fast_total,
                    "rows": rows,
                    "failed": failed,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        print(f" 明细已写入 {args.json}")

    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
