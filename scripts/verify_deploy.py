"""
============================================================================
部署验收：单服务模式端到端检查
============================================================================

验证的不是"代码能编译"，而是"部署出来的东西真的能用"：

  [1] 首页         /            200 text/html
  [2] 前端路由     /knowledge   200 text/html（SPA fallback 生效）
  [3] 接口 404     /api/not-exist  404 application/json（不能吐 HTML）
  [4] liveness    /api/health  200 且不含外部依赖
  [5] readiness   /api/ready   逐项自检结果
  [6] 静态缓存     /assets/*.js 带 immutable 缓存头
  [7] 种子数据     登录后能列出知识库且文档数 > 0
  [8] 真实问答     （--with-query）能返回答案

用法：
    python scripts/verify_deploy.py                    # 检查本机 8099
    python scripts/verify_deploy.py --base http://...  # 检查线上
    python scripts/verify_deploy.py --with-query       # 额外跑一次真实问答
"""
from __future__ import annotations

import argparse
import sys
import time

import httpx

PASS, FAIL, WARN = "[OK]", "[XX]", "[!!]"
results: list[tuple[str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((PASS if ok else FAIL, f"{name:<22} {detail}"))
    print(f" {PASS if ok else FAIL} {name:<22} {detail}")
    return ok


def warn(name: str, detail: str = "") -> None:
    results.append((WARN, f"{name:<22} {detail}"))
    print(f" {WARN} {name:<22} {detail}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="demo1234")
    ap.add_argument("--with-query", action="store_true")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    print(f"\n目标：{base}\n" + "=" * 66)

    with httpx.Client(base_url=base, timeout=60.0, follow_redirects=False) as c:
        # [1] 首页
        r = c.get("/")
        ok = r.status_code == 200 and "text/html" in r.headers.get("content-type", "")
        check("首页 /", ok, f"{r.status_code} {r.headers.get('content-type', '')}")
        has_app = 'id="app"' in r.text if ok else False
        check("首页含挂载点", has_app, '<div id="app">' if has_app else "未找到 #app")

        # [2] SPA 路由
        r = c.get("/knowledge")
        check(
            "前端路由 /knowledge",
            r.status_code == 200 and "text/html" in r.headers.get("content-type", ""),
            f"{r.status_code} {r.headers.get('content-type', '')}",
        )

        # [3] 不存在的接口必须是 JSON 404，不能是首页
        r = c.get("/api/this-does-not-exist")
        is_json = "application/json" in r.headers.get("content-type", "")
        check(
            "未知接口 404", r.status_code == 404 and is_json,
            f"{r.status_code} {r.headers.get('content-type', '')}",
        )

        # [4] liveness
        r = c.get("/api/health")
        body = r.json() if r.status_code == 200 else {}
        check("liveness /api/health", r.status_code == 200, f"{r.status_code} {body}")
        if "uptime_s" in body:
            check("uptime 可观测", True, f"{body['uptime_s']}s（进程已运行）")

        # [5] readiness
        r = c.get("/api/ready")
        ready = r.json()
        state = ready.get("state")
        check("readiness /api/ready", r.status_code in (200, 503), f"{r.status_code} state={state}")
        for item in ready.get("checks", []):
            icon = {"pass": PASS, "warn": WARN, "fail": FAIL}[item["status"]]
            print(f"      {icon} {item['name']}：{item['detail']}")
            if item["hint"] and item["status"] != "pass":
                print(f"          -> {item['hint']}")
        if state == "not_ready":
            check("就绪状态可接流量", False, "not_ready：存在硬故障")

        # [6] 静态资源缓存
        r = c.get("/")
        asset = ""
        if r.status_code == 200:
            import re
            m = re.search(r'/assets/[^"\']+\.js', r.text)
            if m:
                asset = m.group(0)
        if asset:
            r = c.get(asset)
            cc = r.headers.get("cache-control", "")
            check(
                "静态资源缓存", "immutable" in cc, f"{asset} → {cc or '(无缓存头)'}"
            )
        else:
            warn("静态资源缓存", "首页里没找到 /assets/*.js")

        # [7] 登录 + 种子数据
        r = c.post(
            "/api/auth/login",
            data={"username": args.user, "password": args.password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if r.status_code != 200:
            check("登录", False, f"{r.status_code} {r.text[:120]}")
            return summarize()

        token = r.json()["access_token"]
        check("登录", True, f"user={args.user} token_len={len(token)}")
        c.headers["Authorization"] = f"Bearer {token}"

        r = c.get("/api/kb")
        kbs = r.json().get("data", []) if r.status_code == 200 else []
        check("知识库列表", r.status_code == 200, f"{len(kbs)} 个")
        if kbs:
            kb = kbs[0]
            check(
                "种子数据可用",
                (kb.get("doc_count") or 0) > 0,
                f"{kb.get('name')} docs={kb.get('doc_count')} chunks={kb.get('chunk_count')}",
            )
        else:
            check("种子数据可用", False, "知识库为空：BOOTSTRAP_DEMO 可能被关闭，或种子缺失")

        # [8] 真实问答
        if args.with_query and kbs:
            kb_id = kbs[0]["id"]
            # 用题库里确实有答案的那道；别拿语料没有的问题来验收——
            # 那样测出来的是"拒答正确"，会被误读成"部署坏了"（本轮就踩了一次）
            t0 = time.perf_counter()
            r = c.post(
                f"/api/kb/{kb_id}/query",
                json={"question": "公司2024年度营收是多少？同比增长多少？", "top_k": 4},
            )
            cost = int((time.perf_counter() - t0) * 1000)
            if r.status_code == 200:
                d = r.json()["data"]
                ans = (d.get("answer") or "").replace("\n", " ")[:70]
                check(
                    "真实问答（有答案）", bool(ans) and not d.get("is_refusal"),
                    f"{cost}ms 状态={d.get('status')} 可信度={d.get('faithfulness')}",
                )
                print(f"      答案：{ans}")

                # 反向验证：库里没有的问题必须拒答而不是编造
                r2 = c.post(
                    f"/api/kb/{kb_id}/query",
                    json={"question": "星辰科技在火星有几个分公司？", "top_k": 4},
                )
                if r2.status_code == 200:
                    d2 = r2.json()["data"]
                    check(
                        "拒答（无答案不编造）", bool(d2.get("is_refusal")),
                        f"is_refusal={d2.get('is_refusal')} 可信度={d2.get('faithfulness')}",
                    )
                else:
                    check("拒答（无答案不编造）", False, f"{r2.status_code}")
            else:
                check("真实问答（有答案）", False, f"{r.status_code} {r.text[:150]}")

    return summarize()


def summarize() -> int:
    fails = sum(1 for icon, _ in results if icon == FAIL)
    warns = sum(1 for icon, _ in results if icon == WARN)
    ok = len(results) - fails - warns
    print("-" * 66)
    print(f" 结论：{ok} 通过 / {warns} 警告 / {fails} 失败")
    print("=" * 66)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
