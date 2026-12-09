#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
前端渐进式答案门禁：正文必须早于可信度出现。

为什么单独写这个
----------------
后端日志能证明 draft 事件在 638ms 发出，但证明不了**用户真的看到了字**：
前端完全可能把 draft 缓存住、等 verified 再一起渲染，日志一样漂亮。
所以这里用 CDP 打开真实页面，用 40ms 粒度的 DOM 轮询记录两个时刻：

    firstText  —— .qa-answer 里出现 >=10 个字符（打字机开始）
    firstScore —— .qa-score 里出现百分比（校验完成且打字机走完）

断言 firstScore - firstText >= 300ms：这个差值是「正文先到、结论后到」的
直接证据。差值接近 0 就说明又退回「等校验完再显示」了。

前置：服务在跑（dev.bat start），无头 Edge 的 9222 已开（dev.bat start -WithEdge）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.request

import websockets

from gate_cache import try_clear_cache

CDP_HTTP = "http://127.0.0.1:9222"
QUESTION = "公司2024年度营收是多少？同比增长多少？"

# 正文与可信度之间至少要差这么多，才说明两者是分两批到达的
MIN_GAP_MS = 300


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


PROBE_JS = r"""
(() => {
  const p = { t0: performance.now(), firstText: 0, firstHint: 0, firstScore: 0, text: '' };
  window.__probe = p;
  if (window.__probeTimer) clearInterval(window.__probeTimer);
  window.__probeTimer = setInterval(() => {
    const root = document.querySelector('.xbubble.assistant');
    if (!root) return;
    const ans = root.querySelector('.qa-answer');
    const txt = ans ? (ans.innerText || '').trim() : '';
    if (!p.firstText && txt.length >= 10) p.firstText = performance.now();
    if (txt.length > p.text.length) p.text = txt;
    const score = root.querySelector('.qa-score');
    if (score) {
      const st = score.innerText || '';
      if (!p.firstHint && st.indexOf('校验中') >= 0) p.firstHint = performance.now();
      if (!p.firstScore && /\d+\s*%/.test(st)) p.firstScore = performance.now();
    }
  }, 40);
  return 'installed';
})()
"""


async def main(base: str) -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))
        print(f" {'[OK]' if ok else '[XX]'} {name:<34} {detail}")

    async with websockets.connect(_ws_url(), max_size=40 * 1024 * 1024) as ws:
        c = CDP(ws)
        await c.send("Page.enable")
        await c.send("Runtime.enable")
        await c.send(
            "Emulation.setDeviceMetricsOverride",
            width=1440, height=900, deviceScaleFactor=1, mobile=False,
        )

        # ---- 先清答案缓存，确保跑的是完整链路 ----
        # 命中缓存时正文与可信度同时到达，gap≈0，本脚本的「正文早于可信度」
        # 断言必然失败——那不是回归，是量错了对象。
        print(f" [准备] {try_clear_cache(base)}")

        # ---- 登录（走真实表单，不写 localStorage）----
        await c.eval("localStorage.clear(); sessionStorage.clear(); 'cleared'")
        await c.goto(f"{base}/login", 2.5)
        ok_user = await c.eval(
            "(()=>{const i=document.querySelector('input[autocomplete=\"username\"]');"
            "if(!i)return null;i.focus();return 'ok'})()"
        )
        if ok_user != "ok":
            print(f" [XX] 登录页没渲染，无法继续")
            return 1
        await c.send("Input.insertText", text="admin")
        await c.eval(
            "(()=>{const i=document.querySelector('input[autocomplete=\"current-password\"]');"
            "if(!i)return null;i.focus();return 'ok'})()"
        )
        await c.send("Input.insertText", text="demo1234")
        await asyncio.sleep(0.3)
        await c.eval("document.querySelector('.submit-btn').click(); 'clicked'")
        await asyncio.sleep(3.0)

        # ---- 问答页 ----
        await c.goto(f"{base}/qa", 3.0)
        has_box = await c.eval(
            "(()=>{const t=document.querySelector('textarea.xs-input');return t?'ok':'no'})()"
        )
        if has_box != "ok":
            print(" [XX] 问答页输入框不存在")
            return 1

        # ---- 装探测器（必须在发送前）----
        await c.eval(PROBE_JS)
        await c.eval("document.querySelector('textarea.xs-input').focus(); 'f'")
        await c.send("Input.insertText", text=QUESTION)
        await asyncio.sleep(0.3)
        await c.eval("document.querySelector('button.xs-send:not(.stop)')?.click(); 'sent'")

        # ---- 等可信度数字出现（或超时）----
        probe = None
        for _ in range(40):  # 最多 20s
            await asyncio.sleep(0.5)
            probe = await c.eval("window.__probe ? JSON.parse(JSON.stringify(window.__probe)) : null")
            if probe and probe.get("firstScore"):
                break

        if not probe:
            print(" [XX] 探测器没装上")
            return 1

        t0 = probe["t0"]
        first_text = probe["firstText"]
        first_hint = probe["firstHint"]
        first_score = probe["firstScore"]
        text = (probe.get("text") or "").replace("\n", " ")

        text_ms = (first_text - t0) if first_text else 0
        hint_ms = (first_hint - t0) if first_hint else 0
        score_ms = (first_score - t0) if first_score else 0
        gap = score_ms - text_ms if (first_text and first_score) else 0

        check("正文出现（打字机开始）", bool(first_text), f"{text_ms:.0f}ms")
        check("可信度出现（校验完成）", bool(first_score), f"{score_ms:.0f}ms")
        check(
            "正文早于可信度",
            gap >= MIN_GAP_MS,
            f"相差 {gap:.0f}ms（阈值 ≥{MIN_GAP_MS}ms）",
        )
        check(
            "出现过「校验中」中间态",
            bool(first_hint),
            f"{hint_ms:.0f}ms" if first_hint else "未捕获（可能校验太快，打字机还没跑完就出分）",
        )
        check("答案内容非空", len(text) >= 10, text[:52])
        check("console 无错误", len(c.errors) == 0, f"{len(c.errors)} 条")
        if c.errors:
            for e in c.errors[:3]:
                print(f"      {e}")

    print("-" * 60)
    failed = [n for n, ok, _ in checks if not ok]
    # 「校验中」只作为观察项：校验极快时它可能闪过去，不是缺陷
    hard_failed = [n for n in failed if n != "出现过「校验中」中间态"]
    if hard_failed:
        print(f" 结论：失败 {len(hard_failed)} 项 → {', '.join(hard_failed)}")
        return 1
    print(" 结论：通过 ✓（正文先到、结论后到）")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    args = ap.parse_args()
    sys.exit(asyncio.run(main(args.base)))
