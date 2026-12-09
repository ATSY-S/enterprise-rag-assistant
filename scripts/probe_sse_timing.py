"""逐字节读取 SSE，测「事件到达浏览器端」的真实时刻。

为什么不用 verify_stream.py：那个脚本用 iter_lines() 按行读，行缓冲会掩盖
细粒度时序。这里用 iter_content(chunk_size=1) 拿到「字节真正到达」的时刻，
用来对照后端日志里的 [step] elapsedMs —— 前端看到的步骤耗时和后端自己量的
是否一致，只有把到达时刻和后端计时并排才能判断。

用途：验收「思考链上的耗时不是编的」这条要求。
"""
from __future__ import annotations

import json
import os
import sys
import time

import requests

BASE = os.environ.get("RAG_BASE", "http://127.0.0.1:8000")
QUESTION = "2024 年度营业收入是多少？同比增长多少？"


def login() -> tuple[str, str]:
    for pwd in ("demo1234", "Demo@123456", "demo123456"):
        r = requests.post(f"{BASE}/api/auth/login", data={"username": "admin", "password": pwd}, timeout=10)
        if r.status_code == 200:
            token = r.json()["access_token"]
            kb = requests.get(f"{BASE}/api/kb", headers={"Authorization": f"Bearer {token}"}, timeout=10)
            return token, (kb.json().get("data") or [])[0]["id"]
    raise SystemExit("登录失败：请确认演示账号密码")


def main() -> None:
    token, kb_id = login()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    # 绕过缓存：这个脚本量的是链路各段的真实耗时，
    # 命中缓存会把整条链压成 3ms，「第一段就结束」的图没有意义。
    body = {"question": QUESTION, "top_k": 5, "high_precision": False,
            "use_cache": False}

    print(f"POST {BASE}/api/kb/{kb_id}/query/stream")
    t0 = time.perf_counter()
    resp = requests.post(f"{BASE}/api/kb/{kb_id}/query/stream", headers=headers, json=body, stream=True, timeout=120)
    print(f"响应头到达 {(time.perf_counter() - t0) * 1000:.0f}ms  status={resp.status_code}  "
          f"content-type={resp.headers.get('content-type')}\n")

    buf = b""
    rows: list[tuple[float, str, dict]] = []
    for chunk in resp.iter_content(chunk_size=1):
        buf += chunk
        while b"\n\n" in buf:
            raw, buf = buf.split(b"\n\n", 1)
            arrive = (time.perf_counter() - t0) * 1000
            event, data = "message", ""
            for line in raw.decode("utf-8", "replace").splitlines():
                if line.startswith("event: "):
                    event = line[7:].strip()
                elif line.startswith("data: "):
                    data = line[6:].strip()
            if not data:
                print(f"+{arrive:7.0f}ms  {event}（注释/心跳）")
                continue
            payload = json.loads(data)
            rows.append((arrive, event, payload))
            if event == "step":
                print(f"+{arrive:7.0f}ms  step  {payload['status']:<7} {payload['key']:<12} "
                      f"前端应显示 {payload.get('elapsedMs', '-'):>5}ms  {payload.get('title', '')}")
            else:
                print(f"+{arrive:7.0f}ms  {event}")

    # 到达间隔 vs 后端自报耗时
    print("\n步骤实测（到达时刻差）对后端自报 elapsedMs：")
    prev = 0.0
    ok = True
    for arrive, event, payload in rows:
        if event != "step" or payload["status"] != "success":
            continue
        gap = arrive - prev
        back = payload.get("elapsedMs") or 0
        delta = gap - back
        flag = "OK " if abs(delta) < 400 else "!! "
        ok = ok and abs(delta) < 400
        print(f"  {flag}{payload['key']:<12} 到达间隔 {gap:6.0f}ms  后端自报 {back:5}ms  差 {delta:+6.0f}ms")
        prev = arrive
    print(f"\n结论：{'步骤耗时与实测到达间隔一致' if ok else '存在 >400ms 偏差，需排查阻塞或缓冲'}")

    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
