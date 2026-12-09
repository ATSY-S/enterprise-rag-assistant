"""
用 CDP 驱动无头 Edge 验证问答页的展示语义是否对。

守的是这条底线（批次 B 定下、P0-1 重构后依然要成立）：
  拒答不能被渲染成红色「可信度 0%」；引用不能出现 NaN% 或已废弃的假分数。

真提两个问题（会真调 LLM，注意费用）：
  Q1 知识库里没有的 → 出现说明块 + 「知识库中没有可支撑」，且不出现独立 0%
  Q2 知识库里有的   → 出现可信度条，引用条目带命中通道标签

前置：后端在跑，Edge 开 9222。
用法：
  python scripts/verify_qa_states.py                    # 默认打 8000（单端口形态）
  python scripts/verify_qa_states.py --base http://127.0.0.1:5173
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import urllib.request

import websockets

from gate_cache import try_clear_cache

CDP_HTTP = "http://127.0.0.1:9222"

# 新版问答页的稳定选择器（P0-1 重构后的结构）
SEL_INPUT = "textarea.xs-input"
SEL_SEND = "button.xs-send:not(.stop)"
SEL_ANSWER = ".xbubble.assistant .qa-answer"
SEL_NOTE = ".xbubble.assistant .state-note"
SEL_SCORE = ".xbubble.assistant .qa-score"
SEL_SOURCE_ITEM = ".qa-source-item"
SEL_SOURCE_TAG = ".qa-source-item .el-tag"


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


async def login(cdp: CDP, base: str, username: str, password: str) -> None:
    await cdp.eval("localStorage.clear(); 'ok'")
    await cdp.goto(f"{base}/login", 2.5)
    await cdp.eval("document.querySelector('input[autocomplete=\"username\"]').focus(); 'f'")
    await cdp.send("Input.insertText", text=username)
    await cdp.eval("document.querySelector('input[autocomplete=\"current-password\"]').focus(); 'f'")
    await cdp.send("Input.insertText", text=password)
    await asyncio.sleep(0.3)
    await cdp.eval("document.querySelector('.submit-btn').click(); 'ok'")
    await asyncio.sleep(3.5)


async def ask(cdp: CDP, base: str, question: str) -> None:
    await cdp.goto(f"{base}/qa", 3.0)
    for _ in range(20):
        ok = await cdp.eval(f"Boolean(document.querySelector('{SEL_INPUT}'))")
        if ok:
            break
        await asyncio.sleep(0.5)
    await cdp.eval(f"document.querySelector('{SEL_INPUT}').focus(); 'f'")
    await cdp.send("Input.insertText", text=question)
    await asyncio.sleep(0.2)
    await cdp.eval(f"document.querySelector('{SEL_SEND}')?.click(); 'clicked'")


async def wait_answer(cdp: CDP, timeout: float = 120.0) -> bool:
    """等答案落定（可信度条或说明块出现任一）"""
    for _ in range(int(timeout * 2)):
        done = await cdp.eval(
            f"Boolean(document.querySelector('{SEL_NOTE}') || document.querySelector('{SEL_SCORE}'))"
        )
        if done:
            await asyncio.sleep(0.6)
            return True
        await asyncio.sleep(0.5)
    return False


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")  # 与 dev.bat 默认端口一致
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="demo1234")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    # 先清答案缓存：这里验的是四种答案状态的渲染，命中缓存会拿到同一份旧答案，
    # 状态分布不再由当前管道决定。
    print(f"[准备] {try_clear_cache(base, user=args.user, password=args.password)}")

    failures: list[str] = []

    async with websockets.connect(_ws_url(), max_size=30 * 1024 * 1024) as ws:
        cdp = CDP(ws)
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")
        await cdp.send("Emulation.setDeviceMetricsOverride",
                       width=1440, height=900, deviceScaleFactor=1, mobile=False)

        await login(cdp, base, args.user, args.password)
        print(f"已登录 {args.user} @ {base}")

        # ---- Q1：知识库不覆盖的问题 ----
        q1 = "公司2025年度的营业收入是多少？"
        await ask(cdp, base, q1)
        got = await wait_answer(cdp)
        if not got:
            failures.append("Q1 等待超时：答案区未出现状态元素")

        text1 = await cdp.eval("document.querySelector('.xbubble.assistant')?.innerText || ''") or ""
        state1 = await cdp.eval(
            f"document.querySelector('{SEL_NOTE}') ? 'note' : "
            f"(document.querySelector('{SEL_SCORE}') ? 'bar' : 'none')"
        )
        print(f"\n[Q1] {q1}")
        print(f"    状态块类型: {state1}")
        print(f"    页面节选: {text1[:200].replace(chr(10), ' | ')}")

        if "NaN" in text1:
            failures.append("Q1 页面出现 NaN")
        # "50%" 含子串 "0%"，必须要求 0% 独立出现
        if re.search(r"(?<![\d.])0\s*%", text1):
            failures.append("Q1 出现独立的「0%」——拒答被渲染成「可信度归零」")
        if state1 == "note" and "知识库中没有可支撑" not in text1:
            failures.append("Q1 显示了说明块但文案不对")
        if state1 == "bar" and not ("部分覆盖" in text1 or "知识库未覆盖" in text1):
            failures.append("Q1 状态标签既不是「部分覆盖」也不是「知识库未覆盖」")
        if state1 == "none":
            failures.append("Q1 既无可信度条也无说明块")

        shot1 = await cdp.send("Page.captureScreenshot", format="png")
        with open("docs/screenshots/qa-refusal.png", "wb") as f:
            f.write(base64.b64decode(shot1["data"]))

        # ---- Q2：知识库里有的问题 ----
        q2 = "公司2024年度的营业收入是多少？"
        await ask(cdp, base, q2)
        got2 = await wait_answer(cdp)
        if not got2:
            failures.append("Q2 等待超时")

        text2 = await cdp.eval("document.querySelector('.xbubble.assistant')?.innerText || ''") or ""
        # 折叠项未展开时 innerText 为空，必须用 textContent
        refs = await cdp.eval("document.querySelector('.xbubble.assistant')?.textContent || ''") or ""
        n_src = await cdp.eval(f"document.querySelectorAll('{SEL_SOURCE_ITEM}').length") or 0
        tags = await cdp.eval(
            f"[...document.querySelectorAll('{SEL_SOURCE_TAG}')].map(t=>t.innerText.trim())"
        ) or []
        print(f"\n[Q2] {q2}")
        print(f"    页面节选: {text2[:200].replace(chr(10), ' | ')}")
        print(f"    引用条目: {n_src} 个 | 通道标签: {tags}")

        if "NaN" in (text2 + refs):
            failures.append("Q2 引用区出现 NaN")
        if n_src < 1:
            failures.append("Q2 没有渲染任何引用条目")
        if not tags:
            failures.append("Q2 引用条目缺少命中通道标签")
        known = {"图谱", "关键词", "向量", "双路"}
        bad = [t for t in tags if t not in known and "+" not in t and t not in {""}]
        if bad:
            failures.append(f"Q2 出现未知的通道标签：{bad}")
        if "相关性:" in refs:
            failures.append("Q2 仍在用已废弃的「相关性」假分数")

        print(f"\n浏览器端 console 错误: {len(cdp.errors)}")
        for e in cdp.errors[:3]:
            print("  -", e[:160])
            failures.append("浏览器 console.error: " + e[:80])

        shot = await cdp.send("Page.captureScreenshot", format="png")
        with open("docs/screenshots/qa-new-states.png", "wb") as f:
            f.write(base64.b64decode(shot["data"]))
        print("已保存截图 docs/screenshots/qa-new-states.png")

    print()
    if failures:
        print("结论：未通过")
        for f in failures:
            print("  ×", f)
        return 1
    print("结论：问答展示语义与引用通道全部符合预期")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
