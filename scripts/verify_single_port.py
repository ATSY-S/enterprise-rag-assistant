"""
============================================================================
单端口部署验收（浏览器级）
============================================================================

为什么还要多这一步
------------------
接口全绿 ≠ 页面能用。前后端同域之后，最容易出事的是"前端请求打错地方"：
改了 baseURL、改了代理、改了构建产物，接口检查都发现不了，页面一点就白屏。
所以必须真的用浏览器打开线上形态的地址，登录、提问、看渲染。

与 verify_frontend.py 的区别：
  verify_frontend.py 跑在 5173（vite dev），验的是开发形态；
  本脚本跑在 8099（后端托管 dist），验的是**部署形态**——一个端口、无 vite、
  API 与页面同源。后者才是线上真正跑的东西。

用法：
    python scripts/verify_single_port.py [--base http://127.0.0.1:8099]
前置：该端口服务在跑，Edge 开 --remote-debugging-port=9222
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import urllib.request

import websockets

CDP_HTTP = "http://127.0.0.1:9222"
SHOT = "docs/screenshots/deploy-single-port.png"


def _ws_url() -> str:
    with urllib.request.urlopen(f"{CDP_HTTP}/json", timeout=10) as r:
        targets = json.load(r)
    return next(t["webSocketDebuggerUrl"] for t in targets if t.get("type") == "page")


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self._id = 0
        self.errors: list[str] = []

    async def send(self, method: str, **params):
        self._id += 1
        mid = self._id
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("method") == "Runtime.consoleAPICalled":
                p = msg["params"]
                if p.get("type") == "error":
                    self.errors.append(
                        " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))
                    )
            if msg.get("method") == "Runtime.exceptionThrown":
                self.errors.append("EXCEPTION " + json.dumps(msg["params"], ensure_ascii=False)[:200])
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def eval(self, expr: str):
        r = await self.send("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        return r.get("result", {}).get("value")

    async def goto(self, url: str, wait: float = 2.5):
        await self.send("Page.navigate", url=url)
        await asyncio.sleep(wait)


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f" {'[OK]' if ok else '[XX]'} {name:<30} {detail}")
    return ok


async def main(base: str) -> int:
    ok_count = 0
    total = 0

    async with websockets.connect(_ws_url(), max_size=40 * 1024 * 1024) as ws:
        c = CDP(ws)
        await c.send("Page.enable")
        await c.send("Runtime.enable")
        await c.send(
            "Emulation.setDeviceMetricsOverride",
            width=1440, height=900, deviceScaleFactor=1, mobile=False,
        )

        # 1) 未登录访问首页 → 应被路由拦到 /login
        await c.eval("localStorage.clear(); sessionStorage.clear(); 'cleared'")
        await c.goto(f"{base}/knowledge", 3.0)
        path = await c.eval("location.pathname + location.search")
        total += 1
        ok_count += check("未登录被重定向", str(path).startswith("/login"), f"→ {path}")

        # 2) 用真实表单登录（不写 localStorage，避免掩盖登录接口问题）
        await c.goto(f"{base}/login", 2.0)
        user_input = await c.eval(
            "(()=>{const i=document.querySelector('input[autocomplete=\"username\"]');"
            "if(!i)return null;i.focus();return 'ok'})()"
        )
        total += 1
        ok_count += check("登录页渲染（同源静态资源）", user_input == "ok", "找到用户名输入框")

        if user_input == "ok":
            await c.send("Input.insertText", text="admin")
            await c.eval(
                "(()=>{const i=document.querySelector('input[autocomplete=\"current-password\"]');"
                "if(!i)return null;i.focus();return 'ok'})()"
            )
            await c.send("Input.insertText", text="demo1234")
            await asyncio.sleep(0.3)
            await c.eval("document.querySelector('.submit-btn').click(); 'clicked'")
            await asyncio.sleep(3.2)

        after = await c.eval("location.pathname")
        total += 1
        ok_count += check("登录后进入应用", after not in ("/login", ""), f"→ {after}")

        # 3) 知识库列表能拉到数据（证明同源 API 调用没打错域名）
        await c.goto(f"{base}/knowledge", 3.0)
        rows = await c.eval("document.querySelectorAll('.el-table__row').length")
        total += 1
        ok_count += check("知识库列表有数据", (rows or 0) > 0, f"{rows} 行")

        # 4) 问答页：发一问，看答案区
        # 选择器必须与 P0-1/P0-2 之后的 DOM 对齐：composer 是 textarea.xs-input，
        # 发送是 button.xs-send，答案在 .xbubble.assistant .qa-answer，
        # 判定在 .qa-score（可信度条）或 .state-note（拒答说明）。
        # 老选择器 `.el-input__inner` / `#answer-area` 已经不存在——留着就是门禁假过。
        await c.goto(f"{base}/qa", 3.0)
        has_box = await c.eval(
            "(()=>{const t=document.querySelector('textarea.xs-input');"
            "return t?'ok':'no'})()"
        )
        total += 1
        ok_count += check("问答页渲染", has_box == "ok", "输入框存在（textarea.xs-input）")

        if has_box == "ok":
            await c.eval("document.querySelector('textarea.xs-input').focus(); 'f'")
            await c.send("Input.insertText", text="公司2024年度营收是多少？同比增长多少？")
            await asyncio.sleep(0.4)
            await c.eval("document.querySelector('button.xs-send:not(.stop)')?.click(); 'sent'")
            # 等答案落定（思考链先出，答案与可信度条后出）
            answer = ""
            for _ in range(60):
                await asyncio.sleep(1.0)
                answer = await c.eval(
                    "(()=>{const el=document.querySelector('.xbubble.assistant .qa-answer');"
                    "return el?el.innerText.slice(0,120):''})()"
                ) or ""
                settled = await c.eval(
                    "Boolean(document.querySelector('.xbubble.assistant .qa-score')"
                    "|| document.querySelector('.xbubble.assistant .state-note'))"
                )
                if settled and answer:
                    break
            total += 1
            ok_count += check(
                "问答返回答案", bool(answer), (answer or "").replace("\n", " ")[:60]
            )

        # 5) console 无错误
        total += 1
        ok_count += check("console 无错误", len(c.errors) == 0, f"{len(c.errors)} 条")
        for e in c.errors[:3]:
            print(f"       ! {e[:160]}")

        # 截图存档
        data = await c.send("Page.captureScreenshot", format="png")
        open(SHOT, "wb").write(base64.b64decode(data["data"]))
        print(f"\n截图：{SHOT}")

    print("-" * 60)
    print(f" 结论：{ok_count}/{total} 通过")
    return 0 if ok_count == total else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    args = ap.parse_args()
    sys.exit(asyncio.run(main(args.base.rstrip("/"))))
