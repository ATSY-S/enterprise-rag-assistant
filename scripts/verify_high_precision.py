"""
验证「高精度重排」开关确实端到端生效。

要验证的不是「接口返回 200」，而是三件容易被糊弄过去的事：
  1. 同一题开/关高精度，**排序结果真的变了**（而不是只多打了个 flag）；
  2. 关着的时候没有偷偷加载模型（耗时数量级能看出来）；
  3. 模型不可用时**降级要说出来**（rerank_degrade 非空），不能假装成功。

用法：
    python scripts/verify_high_precision.py
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

BASE = os.getenv("RAG_BASE", "http://127.0.0.1:8000")
USER = os.getenv("RAG_USER", "admin")
PWD = os.getenv("RAG_PWD", "demo1234")

QUESTION = "星辰科技 2024 年的营业收入是多少？"

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


def post(path: str, body: dict, token: str | None = None) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE}{path}", data=data, method="POST",
        headers={"Content-Type": "application/json"},
    )
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode("utf-8"))


def login() -> str:
    body = f"username={USER}&password={PWD}".encode()
    req = urllib.request.Request(
        f"{BASE}/api/auth/login", data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))["access_token"]


def get(path: str, token: str) -> dict:
    req = urllib.request.Request(f"{BASE}{path}", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    print("=" * 66)
    print("高精度重排开关验收")
    print("=" * 66)

    token = login()
    kbs = get("/api/kb", token)["data"]
    kb = next((k for k in kbs if (k.get("doc_count") or 0) > 0), None)
    if not kb:
        print("没有可用的知识库，先跑 scripts/run_real_eval.py 准备数据")
        return 1
    print(f"[知识库] {kb['name']}（{kb['id']}，{kb.get('doc_count')} 文档）\n")

    print("[1] 关闭高精度（默认路径）")
    t0 = time.perf_counter()
    off = post(f"/api/kb/{kb['id']}/query", {"question": QUESTION, "top_k": 5, "use_cache": False}, token)["data"]
    off_ms = int((time.perf_counter() - t0) * 1000)
    off_order = [c["source"] + "|" + c["text"][:20] for c in off["chunks"]]
    check("未开启时不做重排", off.get("reranked") is False, f"reranked={off.get('reranked')}")
    check("未开启时无降级噪音", not off.get("rerank_degrade"), f"{off.get('rerank_degrade')}")
    print(f"       总耗时 {off['query_time_ms']}ms（含生成与校验）/ 墙钟 {off_ms}ms")

    print("\n[2] 打开高精度（本次请求强制重排）")
    t0 = time.perf_counter()
    on = post(
        f"/api/kb/{kb['id']}/query",
        {"question": QUESTION, "top_k": 5, "high_precision": True, "use_cache": False},
        token,
    )["data"]
    on_ms = int((time.perf_counter() - t0) * 1000)
    on_order = [c["source"] + "|" + c["text"][:20] for c in on["chunks"]]
    check("请求被识别为高精度", on.get("high_precision") is True)
    check("实际走了重排", on.get("reranked") is True,
          f"reranked={on.get('reranked')} degrade={on.get('rerank_degrade')}")
    check("重排耗时被记录", (on.get("rerank_ms") or 0) > 0, f"rerank_ms={on.get('rerank_ms')}")
    check("重排器名字可追溯", str(on.get("reranker", "")).startswith("cross-encoder"),
          str(on.get("reranker")))
    print(f"       总耗时 {on['query_time_ms']}ms / 墙钟 {on_ms}ms，其中重排 {on.get('rerank_ms')}ms")
    print("       （首次含模型加载，下面再测一次热态）")

    warm = post(
        f"/api/kb/{kb['id']}/query",
        {"question": QUESTION, "top_k": 5, "high_precision": True, "use_cache": False},
        token,
    )["data"]
    check("模型只加载一次（热态重排更快）",
          (warm.get("rerank_ms") or 0) < (on.get("rerank_ms") or 1),
          f"冷 {on.get('rerank_ms')}ms → 热 {warm.get('rerank_ms')}ms")
    print(f"       热态总耗时 {warm['query_time_ms']}ms，其中重排 {warm.get('rerank_ms')}ms")

    print("\n[3] 排序真的变了吗")
    changed = off_order != on_order
    check("两次排序结果不同（不是只加了个标记）", changed,
          f"第1条：{'变' if changed else '未变'}")
    if changed:
        print(f"       关闭：{off_order[0][:46]}")
        print(f"       开启：{on_order[0][:46]}")

    print("\n[4] 答案质量是否跟着变")
    print(f"       关闭 faithfulness={off.get('faithfulness')} status={off.get('status')}")
    print(f"       开启 faithfulness={on.get('faithfulness')} status={on.get('status')}")

    print("\n" + "=" * 66)
    print(f"通过 {passed} / 失败 {failed}")
    print("=" * 66)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
