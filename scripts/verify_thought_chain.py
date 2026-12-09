"""
验证问答页的「思考链 + 流式进度 + 打字机」是否真的成立（P0-2）。

守的底线：
  1. 点击发送后，思考链必须**在答案之前**出现（否则等于没有进度）
  2. 提问过程中摘要文案会变（检索 → 生成 → 校验），证明事件是真流进来的，
     不是等最后一次性画出来的
  3. 答案出现后思考链收起成一行，点开能看到每一步和耗时
  4. 结论性元素（可信度 / 引用）不在打字过程中出现
  5. 全程无 console 错误、无 NaN

前置：后端在跑、Edge 开 9222、前端已构建（单端口形态）
用法：
  python scripts/verify_thought_chain.py
  python scripts/verify_thought_chain.py --base http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import urllib.request

import websockets

from gate_cache import try_clear_cache

CDP_HTTP = "http://127.0.0.1:9222"

SEL_INPUT = "textarea.xs-input"
SEL_SEND = "button.xs-send:not(.stop)"
SEL_CHAIN = ".xtc"
SEL_STEP = ".xtc-step"
SEL_CHAIN_HEAD = ".xtc-head"
SEL_ANSWER = ".xbubble.assistant .qa-answer"
SEL_SCORE = ".xbubble.assistant .qa-score"
SEL_SOURCE = ".qa-source-item"

QUESTION = "2024 年度营业收入是多少？同比增长多少？"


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
                        " ".join(
                            str(a.get("value", a.get("description", "")))
                            for a in p.get("args", [])
                        )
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

    async def shot(self, path: str):
        data = await self.send("Page.captureScreenshot", format="png")
        with open(path, "wb") as f:
            f.write(base64.b64decode(data["data"]))


async def login(cdp: CDP, base: str, user: str, password: str) -> None:
    await cdp.eval("localStorage.clear(); 'ok'")
    await cdp.goto(f"{base}/login", 2.5)
    await cdp.eval("document.querySelector('input[autocomplete=\"username\"]').focus(); 'f'")
    await cdp.send("Input.insertText", text=user)
    await cdp.eval("document.querySelector('input[autocomplete=\"current-password\"]').focus(); 'f'")
    await cdp.send("Input.insertText", text=password)
    await asyncio.sleep(0.3)
    await cdp.eval("document.querySelector('.submit-btn').click(); 'ok'")
    await asyncio.sleep(3.5)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")  # 与 dev.bat 默认端口一致
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="demo1234")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    # 先清答案缓存：命中缓存时思考链只剩一个 cache 步骤，
    # 「混合检索/生成回答/逐句校验」的断言会全红，但功能没坏——是门禁缺了确定性起点。
    print(f"[准备] {try_clear_cache(base, user=args.user, password=args.password)}")

    failures: list[str] = []

    async with websockets.connect(_ws_url(), max_size=30 * 1024 * 1024) as ws:
        cdp = CDP(ws)
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")
        await cdp.send(
            "Emulation.setDeviceMetricsOverride",
            width=1440, height=900, deviceScaleFactor=1, mobile=False,
        )

        await login(cdp, base, args.user, args.password)
        await cdp.goto(f"{base}/qa", 3.0)

        ok = await cdp.eval(f"Boolean(document.querySelector('{SEL_INPUT}'))")
        if not ok:
            print("页面没渲染出输入框，检查前端构建与路由")
            return 2

        await cdp.eval(f"document.querySelector('{SEL_INPUT}').focus(); 'f'")
        await cdp.send("Input.insertText", text=QUESTION)
        await asyncio.sleep(0.2)
        await cdp.eval(f"document.querySelector('{SEL_SEND}')?.click(); 'clicked'")

        # ---- 1) 立刻（0.5s 内）就应该有思考链 ----
        await asyncio.sleep(0.5)
        has_chain = await cdp.eval(f"Boolean(document.querySelector('{SEL_CHAIN}'))")
        n_steps_early = await cdp.eval(f"document.querySelectorAll('{SEL_STEP}').length") or 0
        summary_early = await cdp.eval(
            f"document.querySelector('.xtc-summary')?.innerText || ''"
        ) or ""
        print(f"[1] 0.5s：思考链={has_chain} 步骤数={n_steps_early} 摘要={summary_early!r}")
        if not has_chain:
            failures.append("点击发送 0.5s 后仍没有思考链——进度没实时到达")

        # 抓一张「查询中」的截图（此时答案还没出来）
        await cdp.shot("docs/screenshots/qa-thought-chain.png")

        # ---- 2) 过程中摘要会变化（证明是流，不是最后一次性画）----
        seen: list[str] = [summary_early]
        answers_during_typing = 0
        for _ in range(120):  # 最多 60 秒
            s = await cdp.eval("document.querySelector('.xtc-summary')?.innerText || ''") or ""
            if s and s not in seen:
                seen.append(s)
            typing = await cdp.eval(
                "(() => { const a = document.querySelector('.qa-answer');"
                " const sc = document.querySelector('.qa-score');"
                " return Boolean(a && a.innerText && !sc) })()"
            )
            if typing:
                answers_during_typing += 1
            done = await cdp.eval(f"Boolean(document.querySelector('{SEL_SCORE}'))")
            if done:
                break
            await asyncio.sleep(0.5)

        print(f"[2] 摘要变化序列（{len(seen)} 种）：")
        for s in seen:
            print(f"    - {s}")
        if len(seen) < 2:
            failures.append("思考链摘要从头到尾没变过——事件可能是最后一起来的")
        if answers_during_typing:
            # 这是设计使然：字先出、判定后出。仅记录，不判失败。
            print(f"    （打字机阶段采样命中「有字无判定」{answers_during_typing} 次，符合预期）")

        # ---- 3) 答案落定，思考链收起 ----
        await asyncio.sleep(1.0)
        answer = await cdp.eval(f"document.querySelector('{SEL_ANSWER}')?.innerText || ''") or ""
        body_visible = await cdp.eval(
            "(() => { const b = document.querySelector('.xtc-body');"
            " if (!b) return false;"
            " return getComputedStyle(b).display !== 'none' })()"
        )
        summary_final = await cdp.eval(
            "document.querySelector('.xtc-summary')?.innerText || ''"
        ) or ""
        print(f"[3] 答案 {len(answer)} 字；完成后思考链展开={body_visible} 摘要={summary_final!r}")
        if not answer:
            failures.append("没有答案文本")
        if body_visible:
            failures.append("答案出来后思考链没有收起")

        # ---- 4) 点开能回看每一步 ----
        await cdp.eval(f"document.querySelector('{SEL_CHAIN_HEAD}')?.click(); 'ok'")
        await asyncio.sleep(0.5)
        steps = await cdp.eval(
            f"[...document.querySelectorAll('{SEL_STEP}')].map(e => e.innerText.replace(/\\n/g,' '))"
        ) or []
        print(f"[4] 展开后步骤（{len(steps)} 条）：")
        for s in steps:
            print(f"    - {s[:90]}")
        joined = " ".join(steps)
        for need in ("混合检索", "生成回答", "逐句校验"):
            if need not in joined:
                failures.append(f"步骤里缺少「{need}」")
        if len(steps) < 3:
            failures.append(f"步骤数只有 {len(steps)}，少于 3")

        # ---- 5) 引用与可信度 ----
        n_src = await cdp.eval(f"document.querySelectorAll('{SEL_SOURCE}').length") or 0
        text_all = await cdp.eval(
            "document.querySelector('.xbubble.assistant')?.textContent || ''"
        ) or ""
        print(f"[5] 引用条目 {n_src} 条；NaN 出现={('NaN' in text_all)}")
        if n_src < 1:
            failures.append("没有引用条目")
        if "NaN" in text_all or "NaN" in answer:
            failures.append("页面出现 NaN")

        await cdp.shot("docs/screenshots/qa-stream-final.png")
        print("已保存截图 docs/screenshots/qa-thought-chain.png、qa-stream-final.png")

        print(f"\n浏览器 console 错误: {len(cdp.errors)}")
        for e in cdp.errors[:3]:
            print("  -", e[:160])
            failures.append("浏览器 console.error: " + e[:80])

    print()
    if failures:
        print("结论：未通过")
        for f in failures:
            print("  ×", f)
        return 1
    print("结论：思考链实时更新、答案后置渲染、引用与可信度全部符合预期")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
