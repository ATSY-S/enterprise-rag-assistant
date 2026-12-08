"""
用 CDP 驱动无头 Edge 验证「高精度重排」开关的界面行为。

要验证的四个界面事实（只看接口返回不算数）：
  1. 开关真的存在，且状态跨刷新保留（用户不想每次重开）；
  2. 打开开关 → 触发预热，页面出现「正在加载 / 已就绪」说明；
  3. 开着提问 → 答案区出现「已重排 +Nms」，而不是「已退回融合排序」；
  4. 关掉再问 → 不再显示重排字样（避免「勾了就当生效」的假象）。

前置：新版后端(8000) + 新版前端(5173) 在跑，Edge 开 9222。
用法：python scripts/verify_precision_ui.py
"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import urllib.request

import websockets

CDP_HTTP = "http://127.0.0.1:9222"
FRONTEND = "http://127.0.0.1:5173"
QUESTION = "星辰科技 2024 年的营业收入是多少？"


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


async def login(cdp: CDP, username: str, password: str) -> None:
    await cdp.eval("localStorage.clear(); 'ok'")
    await cdp.goto(f"{FRONTEND}/login", 2.5)
    await cdp.eval("document.querySelector('input[autocomplete=\"username\"]').focus(); 'f'")
    await cdp.send("Input.insertText", text=username)
    await cdp.eval("document.querySelector('input[autocomplete=\"current-password\"]').focus(); 'f'")
    await cdp.send("Input.insertText", text=password)
    await asyncio.sleep(0.3)
    await cdp.eval("document.querySelector('.submit-btn').click(); 'ok'")
    await asyncio.sleep(3.5)


async def open_qa(cdp: CDP) -> None:
    await cdp.goto(f"{FRONTEND}/qa", 3.0)
    for _ in range(20):
        if await cdp.eval("Boolean(document.querySelector('input[placeholder*=\"Ctrl+K\"]'))"):
            return
        await asyncio.sleep(0.5)


async def ask(cdp: CDP, question: str) -> None:
    await cdp.eval("document.querySelector('input[placeholder*=\"Ctrl+K\"]').focus(); 'f'")
    await cdp.send("Input.insertText", text=question)
    await asyncio.sleep(0.2)
    await cdp.eval(
        "[...document.querySelectorAll('button')].find(b=>b.innerText.includes('发送'))?.click(); 'clicked'"
    )


async def wait_answer(cdp: CDP, timeout: float = 180.0) -> bool:
    for _ in range(int(timeout * 2)):
        if await cdp.eval("Boolean(document.querySelector('#answer-area'))"):
            await asyncio.sleep(0.8)
            return True
        await asyncio.sleep(0.5)
    return False


async def switch_on(cdp: CDP) -> bool:
    """点开关，并确认 DOM 状态变成 checked"""
    await cdp.eval("document.querySelector('.precision-toggle .el-switch')?.click(); 'ok'")
    await asyncio.sleep(0.4)
    return bool(await cdp.eval(
        "document.querySelector('.precision-toggle .el-switch')?.classList.contains('is-checked')"
    ))


async def switch_off(cdp: CDP) -> bool:
    await cdp.eval("document.querySelector('.precision-toggle .el-switch')?.click(); 'ok'")
    await asyncio.sleep(0.4)
    return not bool(await cdp.eval(
        "document.querySelector('.precision-toggle .el-switch')?.classList.contains('is-checked')"
    ))


async def shot(cdp: CDP, path: str) -> None:
    await cdp.send("Emulation.setDeviceMetricsOverride",
                   width=1440, height=900, deviceScaleFactor=1, mobile=False)
    data = await cdp.send("Page.captureScreenshot", format="png")
    with open(path, "wb") as f:
        f.write(base64.b64decode(data["data"]))


async def main() -> int:
    failures: list[str] = []

    async with websockets.connect(_ws_url(), max_size=30 * 1024 * 1024) as ws:
        cdp = CDP(ws)
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")

        await login(cdp, "admin", "demo1234")
        print("已登录 admin")
        await open_qa(cdp)

        print("\n[1] 开关存在性与默认态")
        exists = await cdp.eval("Boolean(document.querySelector('.precision-toggle .el-switch'))")
        print(f"    开关存在: {exists}")
        if not exists:
            failures.append("问答页找不到高精度重排开关")
        else:
            checked = await cdp.eval(
                "document.querySelector('.precision-toggle .el-switch')?.classList.contains('is-checked')"
            )
            print(f"    默认: {'开' if checked else '关'}（期望：关）")
            if checked:
                await switch_off(cdp)

        print("\n[2] 打开开关 → 预热提示")
        if exists:
            await switch_on(cdp)
            warm = ""
            for _ in range(40):
                warm = await cdp.eval("document.querySelector('.warm-note')?.innerText || ''") or ""
                if warm and "正在加载" not in warm:
                    break
                await asyncio.sleep(0.5)
            print(f"    预热文案: {warm or '（无）'}")
            if not warm:
                failures.append("打开开关后没有任何预热提示")
            elif "就绪" not in warm and "退回" not in warm and "未启用" not in warm:
                failures.append(f"预热提示文案异常: {warm}")
            if "已就绪" in warm:
                print("    模型加载成功")

        print(f"\n[3] 高精度下提问：{QUESTION}")
        if exists:
            await ask(cdp, QUESTION)
            if not await wait_answer(cdp):
                failures.append("高精度提问等待超时")
            text = await cdp.eval("document.querySelector('#answer-area')?.innerText || ''") or ""
            print(f"    页面节选: {text[:200].replace(chr(10), ' | ')}")
            if "已重排" not in text:
                failures.append("答案区没有「已重排 +Nms」——重排未生效或没有展示")
            if "已退回融合排序" in text:
                failures.append("重排被降级但页面仍声称高精度生效")
            await shot(cdp, "docs/screenshots/qa-high-precision.png")
            print("    已保存截图 docs/screenshots/qa-high-precision.png")

        print("\n[4] 刷新后开关状态是否保留")
        await cdp.goto(f"{FRONTEND}/qa", 3.0)
        kept = await cdp.eval(
            "document.querySelector('.precision-toggle .el-switch')?.classList.contains('is-checked')"
        )
        print(f"    刷新后: {'仍为开' if kept else '变成关'}")
        if not kept:
            failures.append("刷新后高精度开关状态丢失（localStorage 未生效）")

        print("\n[5] 关掉再问 → 不应出现重排字样")
        await switch_off(cdp)
        await ask(cdp, QUESTION)
        if not await wait_answer(cdp):
            failures.append("关闭后提问等待超时")
        text2 = await cdp.eval("document.querySelector('#answer-area')?.innerText || ''") or ""
        if "已重排" in text2:
            failures.append("已关闭高精度，页面仍显示「已重排」")
        print(f"    出现「已重排」: {'是（异常）' if '已重排' in text2 else '否'}")

        print(f"\n浏览器端 console 错误: {len(cdp.errors)}")
        for e in cdp.errors[:3]:
            print("  -", e[:160])
            failures.append("浏览器 console.error: " + e[:80])

    print()
    if failures:
        print("结论：未通过")
        for f in failures:
            print("  ×", f)
        return 1
    print("结论：高精度开关（预热 / 生效 / 持久化 / 关闭回退）全部符合预期")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
