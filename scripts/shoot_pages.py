"""
逐页截图，用于人工检查前端视觉是否到位。

不判断"构建通过"，直接看画面：
  - 元素是否重叠/溢出/错位
  - 空态是否有解释
  - 有没有加载不出来的图片/图标

用法：
    python scripts/shoot_pages.py                  # 默认拍 8099
    python scripts/shoot_pages.py --base http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import pathlib
import urllib.request

import websockets

OUT = pathlib.Path("docs/screenshots")


def ws_url() -> str:
    with urllib.request.urlopen("http://127.0.0.1:9222/json", timeout=10) as r:
        tabs = json.load(r)
    page = next(t for t in tabs if t.get("type") == "page")
    return page["webSocketDebuggerUrl"]


class Cdp:
    def __init__(self, ws):
        self.ws = ws
        self.i = 0
        self.errors: list[str] = []
        self.failed_req: list[str] = []

    async def send(self, method: str, **params):
        self.i += 1
        mid = self.i
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            m = msg.get("method")
            if m == "Runtime.exceptionThrown":
                self.errors.append("EXC")
            elif m == "Network.loadingFailed":
                pass
            if msg.get("id") == mid:
                return msg.get("result", {})

    async def ev(self, expr: str):
        r = await self.send(
            "Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True
        )
        return r.get("result", {}).get("value")

    async def goto(self, url: str, wait: float = 2.5):
        await self.send("Page.navigate", url=url)
        await asyncio.sleep(wait)

    async def shot(self, name: str, width: int = 1440, height: int = 900):
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            width=width, height=height, deviceScaleFactor=1, mobile=False,
        )
        await asyncio.sleep(0.4)
        d = await self.send("Page.captureScreenshot", format="png")
        p = OUT / f"{name}.png"
        p.write_bytes(base64.b64decode(d["data"]))
        return p


async def login(c: Cdp, base: str):
    await c.ev("localStorage.clear(); 'ok'")
    await c.goto(f"{base}/login", 2.0)
    user = await c.ev(
        "(()=>{const i=[...document.querySelectorAll('input')];"
        "return i.length})()"
    )
    # 用户名
    await c.ev(
        "(()=>{const el=document.querySelector('input[autocomplete=\"username\"]')"
        "||document.querySelector('input');el&&el.focus();return 1})()"
    )
    await c.send("Input.insertText", text="admin")
    await c.ev(
        "(()=>{const el=document.querySelector('input[type=\"password\"]');"
        "el&&el.focus();return 1})()"
    )
    await c.send("Input.insertText", text="demo1234")
    await asyncio.sleep(0.3)
    await c.ev(
        "(()=>{const b=document.querySelector('.submit-btn')||"
        "[...document.querySelectorAll('button')].find(x=>/登\\s*录/.test(x.innerText));"
        "b&&b.click();return 1})()"
    )
    await asyncio.sleep(3.2)
    return user


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    OUT.mkdir(parents=True, exist_ok=True)

    async with websockets.connect(ws_url(), max_size=40 * 1024 * 1024) as ws:
        c = Cdp(ws)
        await c.send("Page.enable")
        await c.send("Runtime.enable")
        await c.send("Network.enable")

        # 1) 登录页（未登录态先拍）
        await c.ev("localStorage.clear(); 'ok'")
        await c.goto(f"{base}/login", 2.2)
        print("登录页:", await c.shot("check-login"))

        # 登录
        await login(c, base)
        print("登录后路径:", await c.ev("location.pathname"))

        pages = [
            ("/knowledge", "check-knowledge", 2.6),
            ("/qa", "check-qa", 2.2),
            ("/dashboard", "check-dashboard", 3.2),
            ("/eval", "check-eval", 3.2),
            ("/settings/users", "check-users", 2.4),
            ("/settings/tenants", "check-tenants", 2.4),
            ("/settings/logs", "check-logs", 2.4),
            ("/settings/prompts", "check-prompts", 2.4),
        ]
        for path, name, wait in pages:
            await c.goto(base + path, wait)
            real = await c.ev("location.pathname + location.search")
            await c.shot(name)
            # 快速体检：横向溢出、加载失败的图片
            overflow = await c.ev(
                "(()=>{const d=document.documentElement;"
                "return d.scrollWidth - d.clientWidth})()"
            )
            broken_img = await c.ev(
                "(()=>[...document.images].filter(i=>!i.complete||i.naturalWidth===0).length)()"
            )
            text_len = await c.ev("(()=>document.body.innerText.trim().length)()")
            print(
                f"{path:22} → {real:28} 溢出={overflow}px 破图={broken_img} 文字={text_len}"
            )

        print("\nconsole 异常:", len(c.errors))
        print("截图目录:", OUT)


asyncio.run(main())
