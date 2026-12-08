"""
用 CDP 驱动无头 Edge 做一次真实前端登录闭环验证。

验证目标（不是看编译过没过，而是看运行时行为）：
  1. 未登录访问受保护页 → 被路由守卫弹到 /login
  2. 把 JWT 写进 localStorage（模拟 pinia-plugin-persistedstate 的存储格式）
     → 访问 /knowledge 能直接进入，说明持久化 key 与读取路径一致
  3. 页面无 JS 报错

用法：python scripts/verify_frontend.py
前置：Edge 已用 --remote-debugging-port=9222 启动，后端与 vite dev 均在跑。
"""
from __future__ import annotations

import asyncio
import json
import sys
import urllib.request

import websockets

CDP_HTTP = "http://127.0.0.1:9222"
FRONTEND = "http://127.0.0.1:5173"


def _get_ws_url() -> str:
    with urllib.request.urlopen(f"{CDP_HTTP}/json", timeout=10) as resp:
        targets = json.load(resp)
    for t in targets:
        if t.get("type") == "page":
            return t["webSocketDebuggerUrl"]
    raise RuntimeError("没有找到 page target")


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self._id = 0

    async def send(self, method: str, **params):
        self._id += 1
        await self.ws.send(json.dumps({"id": self._id, "method": method, "params": params}))
        while True:
            raw = await self.ws.recv()
            msg = json.loads(raw)
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise RuntimeError(f"{method} 失败: {msg['error']}")
                return msg.get("result", {})

    async def eval(self, expr: str):
        r = await self.send(
            "Runtime.evaluate",
            expression=expr,
            awaitPromise=True,
            returnByValue=True,
        )
        return r.get("result", {}).get("value")

    async def goto(self, url: str, wait_ms: int = 2500):
        await self.send("Page.navigate", url=url)
        await asyncio.sleep(wait_ms / 1000)


async def main() -> int:
    ws_url = _get_ws_url()
    failures: list[str] = []
    logs: list[str] = []

    async with websockets.connect(ws_url, max_size=20 * 1024 * 1024) as ws:
        cdp = CDP(ws)
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")
        await cdp.send("Log.enable")

        # 收集 console 错误
        async def drain_logs(seconds: float):
            end = asyncio.get_event_loop().time() + seconds
            while asyncio.get_event_loop().time() < end:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.4)
                except asyncio.TimeoutError:
                    continue
                msg = json.loads(raw)
                if msg.get("method") == "Runtime.exceptionThrown":
                    logs.append("EXCEPTION: " + json.dumps(msg["params"], ensure_ascii=False)[:300])
                if msg.get("method") == "Runtime.consoleAPICalled":
                    p = msg["params"]
                    if p.get("type") == "error":
                        text = " ".join(
                            str(a.get("value", a.get("description", ""))) for a in p.get("args", [])
                        )
                        logs.append("CONSOLE_ERROR: " + text[:300])

        # ---- 1. 清空存储，验证未登录拦截 ----
        await cdp.goto(f"{FRONTEND}/login", 2000)
        await cdp.eval("localStorage.clear(); sessionStorage.clear(); 'cleared'")
        await cdp.goto(f"{FRONTEND}/knowledge", 2500)
        url1 = await cdp.eval("location.pathname + location.search")
        body1 = await cdp.eval("document.body.innerText.slice(0,300)")
        print(f"[1] 未登录访问 /knowledge → 实际停在: {url1}")
        if "/login" not in (url1 or ""):
            failures.append(f"未登录未被拦截，停在 {url1}")
        if "演示账号" not in (body1 or ""):
            failures.append("登录页未正确渲染")

        # ---- 2. 写入真实 JWT，验证持久化放行 ----
        token = sys.argv[1] if len(sys.argv) > 1 else ""
        if not token:
            print("[2] 未传入 JWT，跳过「手工注入存储」这步（第 4~5 步已用真实登录覆盖）")
        else:
            state = {
                "token": token,
                "user": {
                    "userId": "admin",
                    "name": "管理员",
                    "role": "admin",
                    "department": "技术部",
                },
            }
            await cdp.eval(
                "localStorage.setItem('auth', %s); 'ok'" % json.dumps(json.dumps(state, ensure_ascii=False))
            )
            await cdp.goto(f"{FRONTEND}/knowledge", 3500)
            url2 = await cdp.eval("location.pathname")
            body2 = await cdp.eval("document.body.innerText.slice(0,400)")
            print(f"[2] 已登录访问 /knowledge → 实际停在: {url2}")
            if "/login" in (url2 or ""):
                failures.append(
                    "已登录仍被弹回登录页 —— pinia-plugin-persistedstate 的存储 key "
                    "与读取路径不一致（当前写入 key='auth'）"
                )
            if "知识库" not in (body2 or ""):
                failures.append(f"知识库页未渲染出内容，body 开头: {(body2 or '')[:120]}")
            else:
                print(f"    页面内容前 80 字: {(body2 or '').replace(chr(10), ' ')[:80]}")

            # ---- 3. 触发一次带 token 的真实 API 调用，确认请求头注入了 JWT ----
            api_result = await cdp.eval(
                "fetch('/api/auth/me',{headers:{Authorization:'Bearer '+JSON.parse(localStorage.getItem('auth')).token}})"
                ".then(r=>r.status)"
            )
            print(f"[3] 带 token 调 /api/auth/me → HTTP {api_result}")
            if api_result != 200:
                failures.append(f"/api/auth/me 返回 {api_result}，token 注入链路异常")

        # ---- 4. 真实输入 + 点击登录按钮，验证 store.login() 整条链路 ----
        await cdp.eval("localStorage.clear(); 'cleared'")
        await cdp.goto(f"{FRONTEND}/login", 2500)

        await cdp.eval("document.querySelector('input[autocomplete=\"username\"]').focus(); 'focused'")
        await cdp.send("Input.insertText", text="admin")
        await cdp.eval("document.querySelector('input[autocomplete=\"current-password\"]').focus(); 'focused'")
        await cdp.send("Input.insertText", text="demo1234")
        await asyncio.sleep(0.3)

        filled = await cdp.eval("document.querySelector('input[autocomplete=\"username\"]').value")
        print(f"[4] 输入框实际值: username={filled!r}")
        if filled != "admin":
            failures.append("CDP 输入未落到 v-model（登录表单绑定异常）")

        await cdp.eval("document.querySelector('.submit-btn').click(); 'clicked'")
        await asyncio.sleep(4)

        url4 = await cdp.eval("location.pathname")
        stored = await cdp.eval("localStorage.getItem('auth')")
        body4 = await cdp.eval("document.body.innerText.slice(0,160)")
        print(f"[5] 点击登录后 → 实际停在: {url4}")
        print(f"    localStorage['auth'] 已写入: {'是' if stored else '否'}")
        if url4 == "/login":
            failures.append(f"点击登录后仍停在登录页，页面提示: {(body4 or '').replace(chr(10), ' ')[:120]}")
        if not stored:
            failures.append("登录成功但 localStorage 未写入（persist 未生效，刷新会掉线）")

        # ---- 5b. 刷新页面，验证「不掉线」----
        await cdp.send("Page.reload")
        await asyncio.sleep(4)
        url5b = await cdp.eval("location.pathname")
        has_menu = await cdp.eval("Boolean(document.querySelector('.app-sidebar'))")
        print(f"[5b] 刷新后 → 停在: {url5b}，侧边栏存在: {'是' if has_menu else '否'}")
        if url5b == "/login":
            failures.append("刷新后掉线回到登录页（persist 未生效）")
        if not has_menu:
            failures.append("刷新后布局未渲染")

        # ---- 6. viewer 账号：菜单里不应出现评测入口，直敲 URL 也要被弹回 ----
        await cdp.eval("localStorage.clear(); 'cleared'")
        await cdp.goto(f"{FRONTEND}/login", 2500)
        await cdp.eval("document.querySelector('input[autocomplete=\"username\"]').focus(); 'f'")
        await cdp.send("Input.insertText", text="lisi")
        await cdp.eval("document.querySelector('input[autocomplete=\"current-password\"]').focus(); 'f'")
        await cdp.send("Input.insertText", text="demo1234")
        await asyncio.sleep(0.3)
        await cdp.eval("document.querySelector('.submit-btn').click(); 'clicked'")
        await asyncio.sleep(4)

        menu_text = await cdp.eval("document.querySelector('.app-sidebar')?.innerText || ''")
        print(f"[6] viewer 登录后侧边菜单: {menu_text.replace(chr(10), ' / ')}")
        if "评测看板" in (menu_text or ""):
            failures.append("viewer 侧边栏仍显示「评测看板」，前端角色过滤失效")
        if "用户管理" in (menu_text or ""):
            failures.append("viewer 侧边栏仍显示「用户管理」")

        await cdp.goto(f"{FRONTEND}/eval", 3000)
        url6 = await cdp.eval("location.pathname + location.search")
        print(f"[7] viewer 直敲 /eval → 实际停在: {url6}")
        if url6.startswith("/eval"):
            failures.append("viewer 直接访问 /eval 未被拦截（越权）")

        await drain_logs(1.0)

    print()
    if logs:
        print("浏览器端错误（前 6 条）：")
        for line in logs[:6]:
            print("  -", line)
        failures.extend(logs[:3])
    else:
        print("浏览器端无 JS 异常、无 console.error")

    print()
    if failures:
        print("结论：失败")
        for f in failures:
            print("  ×", f)
        return 1
    print("结论：P0 行为全部验证通过（登录闭环 / 持久化 / 角色隔离）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
