"""
验证流式查询（SSE）协议：真的流、顺序对、字段与 REST 一致、断连不卡死。

守的底线（P0-2）：
  1. 首字节必须是「很快」到的，最后事件必须在检索/生成之后到——
     如果全部事件在同一刻到达，说明被反代或框架缓冲了，"流式"是假的
  2. final 的字段集合必须与 /query 完全一致，否则前端会在某条路径上缺数据
  3. 中途断开（= 用户点停止）之后，服务仍然正常，且不会把整条链路跑完

前置：后端在跑（默认 8000）
用法：
    python scripts/verify_stream.py
    python scripts/verify_stream.py --base http://127.0.0.1:8099
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import httpx

QUESTION = "2024 年度营业收入是多少？同比增长多少？"


def login(client: httpx.Client, base: str, user: str, password: str) -> str:
    r = client.post(
        f"{base}/api/auth/login",
        data={"username": user, "password": password},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    r.raise_for_status()
    return r.json()["access_token"]


def pick_kb(client: httpx.Client, base: str, token: str) -> str:
    r = client.get(f"{base}/api/kb", headers={"Authorization": f"Bearer {token}"})
    r.raise_for_status()
    kbs = r.json().get("data") or []
    if not kbs:
        raise SystemExit("没有可用知识库，先上传文档")
    return kbs[0]["id"]


def read_stream(client: httpx.Client, url: str, token: str, question: str):
    """返回 [(相对秒数, event, payload)]"""
    events = []
    t0 = time.perf_counter()
    with client.stream(
        "POST",
        url,
        json={"question": question, "top_k": 5, "high_precision": False,
              "use_cache": False},
        headers={"Authorization": f"Bearer {token}"},
        timeout=120.0,
    ) as r:
        if r.status_code != 200:
            r.read()
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")

        ctype = r.headers.get("content-type", "")
        parts: list[str] = []
        for line in r.iter_lines():
            if line == "":
                if parts:
                    ev, data = "message", ""
                    for p in parts:
                        if p.startswith(":"):
                            continue
                        if p.startswith("event:"):
                            ev = p[6:].strip()
                        elif p.startswith("data:"):
                            data += p[5:].strip()
                    if data:
                        events.append((time.perf_counter() - t0, ev, json.loads(data)))
                    parts = []
                continue
            parts.append(line)
            if parts[0].startswith(":"):
                # 心跳 / 连接确认：单独记一条，便于观察首字节延迟
                events.append((time.perf_counter() - t0, "comment", parts[0]))
                parts = []
        return events, ctype


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="demo1234")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    failures: list[str] = []
    with httpx.Client(timeout=30.0) as client:
        token = login(client, base, args.user, args.password)
        kb = pick_kb(client, base, token)
        auth = {"Authorization": f"Bearer {token}"}

        # ---- 0) 无 token 必须 401，而不是静默放行 ----
        r = client.post(f"{base}/api/kb/{kb}/query/stream", json={"question": "x"})
        print(f"[0] 无 token → HTTP {r.status_code}")
        if r.status_code != 401:
            failures.append(f"未鉴权访问流式接口返回 {r.status_code}，应为 401")

        # ---- 1) 正常流 ----
        t_all = time.perf_counter()
        events, ctype = read_stream(client, f"{base}/api/kb/{kb}/query/stream", token, QUESTION)
        wall = time.perf_counter() - t_all
        print(f"\n[1] content-type: {ctype}")
        print(f"    事件序列（{len(events)} 条，总耗时 {wall:.1f}s）：")
        for t, ev, payload in events:
            if ev == "comment":
                print(f"    +{t:5.2f}s  {payload}")
                continue
            if ev == "step":
                print(f"    +{t:5.2f}s  step  {payload['status']:<8} {payload['title']}"
                      f"  {payload.get('detail', '')[:46]}")
            elif ev == "final":
                d = payload["data"]
                print(f"    +{t:5.2f}s  final answer={len(d['answer'])}字 chunks={len(d['chunks'])}"
                      f" faith={d['faithfulness']} status={d['status']}")
            else:
                print(f"    +{t:5.2f}s  {ev}  {str(payload)[:80]}")

        if "text/event-stream" not in ctype:
            failures.append(f"content-type 不是 text/event-stream：{ctype}")

        steps = [(t, p) for t, ev, p in events if ev == "step"]
        finals = [(t, p) for t, ev, p in events if ev == "final"]
        if not steps:
            failures.append("没有任何 step 事件")
        if len(finals) != 1:
            failures.append(f"final 事件数量为 {len(finals)}，应为 1")
        if steps and finals and finals[0][0] < steps[-1][0]:
            failures.append("final 早于最后一个 step，协议顺序错")

        # 首字节：必须远早于结束
        first_t = steps[0][0] if steps else None
        final_t = finals[0][0] if finals else None
        if first_t is not None and first_t > 3.0:
            failures.append(f"首个 step 用了 {first_t:.1f}s 才到，流式等于没生效")
        # 缓冲的症状是「所有事件挤在同一刻」，不是「总共很快」。
        # 原来这里写的是 < 1.0s，引用对齐（ADR-052）把校验从 900ms 压到 6ms 之后，
        # 正常链路本身就只有 ~1s，阈值会误报成「被缓冲」。改成看事件的时间分布：
        #   - 首事件与 final 的时间差必须够大（真被缓冲时差 ≈ 0）
        #   - 到达时刻必须分成多个批次，而不是一批到齐
        if first_t is not None and final_t is not None and final_t - first_t < 0.3:
            failures.append(
                f"首个 step 与 final 只差 {final_t - first_t:.2f}s——所有事件挤在同一刻，大概率被整体缓冲"
            )
        # 相对时长的判据：真被缓冲时首事件会跟着 final 一起到（first_t ≈ final_t）。
        # 「把事件按 0.1s 分桶要求 ≥3 桶」这种绝对判据不行——引用对齐之后
        # 一次问答只有 0.6s，检索 0.03s、生成 0.58s、校验 0.006s，
        # 桶数天然只有 2 个，那是真的快，不是假的流。
        if first_t is not None and final_t is not None and first_t > max(0.5, final_t * 0.5):
            failures.append(
                f"首个 step 在 {first_t:.2f}s 才到（总时长 {final_t:.2f}s）"
                f"——像是一起缓冲后才发的"
            )

        # 阶段完整性：检索 / 生成 / 校验 三类必须都出现，检索必须有 success
        titles = [p["title"] for _, p in steps]
        for need in ("混合检索", "生成回答", "逐句校验"):
            if need not in titles:
                failures.append(f"缺少阶段「{need}」，实际：{titles}")
        if not any(p["title"] == "混合检索" and p["status"] == "success" for _, p in steps):
            failures.append("混合检索没有 success 事件（一直在 running）")

        # ---- 2) 与 REST 的字段一致性 ----
        rest = client.post(
            f"{base}/api/kb/{kb}/query",
            json={"question": QUESTION, "top_k": 5, "high_precision": False,
              "use_cache": False},
            headers=auth,
            timeout=120.0,
        )
        rest.raise_for_status()
        rest_data = rest.json()["data"]
        final_data = finals[0][1]["data"] if finals else {}

        only_rest = set(rest_data) - set(final_data)
        only_stream = set(final_data) - set(rest_data)
        print(f"\n[2] 字段对齐：REST {len(rest_data)} 个 / SSE {len(final_data)} 个")
        if only_rest:
            failures.append(f"SSE 缺少字段：{sorted(only_rest)}")
        if only_stream:
            failures.append(f"SSE 多出字段：{sorted(only_stream)}")
        if not final_data.get("answer"):
            failures.append("SSE final 的 answer 为空")

        # ---- 3) 中途断开：模拟用户点「停止」----
        print("\n[3] 中途断开（模拟停止按钮）…")
        try:
            with client.stream(
                "POST",
                f"{base}/api/kb/{kb}/query/stream",
                json={"question": QUESTION, "top_k": 5, "high_precision": False,
              "use_cache": False},
                headers=auth,
                timeout=30.0,
            ) as r:
                for line in r.iter_lines():
                    if line.startswith("data:"):
                        break  # 收到第一个事件就掐断
        except Exception as e:  # noqa: BLE001
            print(f"    断开时异常（可接受）：{type(e).__name__}")

        time.sleep(1.0)
        health = client.get(f"{base}/api/ready")
        print(f"    断开后 /api/ready → {health.status_code}")
        if health.status_code >= 500:
            failures.append(f"断开后服务异常：/api/ready {health.status_code}")

        quick = client.post(
            f"{base}/api/kb/{kb}/query",
            json={"question": "公司在全国设有哪几个分支机构？", "top_k": 3,
              "use_cache": False},
            headers=auth,
            timeout=120.0,
        )
        print(f"    断开后再查一次 → HTTP {quick.status_code}")
        if quick.status_code != 200:
            failures.append(f"断开后再次查询失败：HTTP {quick.status_code}")

    print()
    if failures:
        print("结论：未通过")
        for f in failures:
            print("  ×", f)
        return 1
    print("结论：SSE 协议、阶段顺序、字段一致性与断连处理全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
