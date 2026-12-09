#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
缓存的前端门禁：命中时要「真的立刻出字」，而且要明说自己是缓存。

为什么后端门禁不够
------------------
verify_cache.py 能证明后端 3ms 就返回了，但证明不了用户看到的东西：

  1. 前端完全可能收到 draft 后仍然把正文塞进打字机演 700ms ——
     后端指标漂亮，体验没变（这正是「用动画冒充计算」）
  2. 前端可能不显示「缓存命中」——用户看到 3ms 会怀疑系统没跑，
     或者更糟：以为系统一直是这个速度

所以这里用 CDP 真开页面，量「点击发送 → 正文出现」的墙钟时间，
并对比同一条问题的冷/热两次：

    冷：~1.5~3s（真检索 + 生成 + 校验）
    热：< 1s（只剩网络与渲染），且页面上必须有「缓存命中」标记

判据用「热/冷 比例」而不是绝对毫秒：机器有快有慢，比例是稳定的。

用法
----
    # 服务在跑，且无头 Edge 的 9222 已开（dev.bat start -WithEdge）
    ./.venv/Scripts/python.exe scripts/verify_cache_ui.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.request

import websockets

from gate_cache import clear_cache

CDP_HTTP = "http://127.0.0.1:9222"
QUESTION = "公司2024年度营收是多少？同比增长多少？"

HOT_MAX_MS = 1200        # 命中后正文出现的墙钟上限（含 SSE 往返与一次渲染）
HOT_RATIO_MAX = 0.60     # 热门/冷 的时间比例上限


def _ws_url() -> str:
    # 不走代理：本机 9222 走 HTTP_PROXY 会 10061（老问题，见 README 排错）
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"{CDP_HTTP}/json", timeout=10) as r:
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
                self.errors.append(
                    "EXCEPTION " + json.dumps(msg["params"], ensure_ascii=False)[:200]
                )
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def eval(self, expr: str):
        r = await self.send(
            "Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True
        )
        return r.get("result", {}).get("value")

    async def goto(self, url: str, wait: float = 2.5):
        await self.send("Page.navigate", url=url)
        await asyncio.sleep(wait)


# 探针：点发送前把 t0 写进页面，之后每 40ms 记录「正文首次出现」的时刻。
# 用 40ms 而不是 MutationObserver：打字机是逐帧改 textContent 的，
# 观察器会在一次 tick 里收到几十条记录，反而不好算「首次可见」。
PROBE_JS = r"""
(() => {
  window.__probe = { t0: performance.now(), firstText: 0, firstScore: 0, text: '', tag: '' };
  if (window.__probeTimer) clearInterval(window.__probeTimer);
  window.__probeTimer = setInterval(() => {
    const p = window.__probe;
    if (!p) return;
    const root = document.querySelector('.xbubble.assistant');
    if (!root) return;
    const ans = root.querySelector('.qa-answer');
    const txt = ans ? (ans.innerText || '').trim() : '';
    if (!p.firstText && txt.length >= 10) p.firstText = performance.now() - p.t0;
    if (txt.length > p.text.length) p.text = txt;
    const score = root.querySelector('.qa-score');
    if (!p.firstScore && score && /\d+\s*%/.test(score.innerText || '')) {
      p.firstScore = performance.now() - p.t0;
    }
    const tag = root.querySelector('.qa-cache-tag');
    if (tag) p.tag = (tag.innerText || '') + '|' + (tag.getAttribute('title') || '');
  }, 40);
  return 'installed';
})()
"""


async def login(cdp: CDP, base: str, user: str, password: str) -> None:
    await cdp.eval("localStorage.clear(); sessionStorage.clear(); 'cleared'")
    await cdp.goto(f"{base}/login", 2.5)
    ok = await cdp.eval(
        "(()=>{const i=document.querySelector('input[autocomplete=\"username\"]');"
        "if(!i)return null;i.focus();return 'ok'})()"
    )
    if ok != "ok":
        raise RuntimeError("登录页没有渲染出用户名输入框")
    await cdp.send("Input.insertText", text=user)
    await cdp.eval(
        "(()=>{const i=document.querySelector('input[autocomplete=\"current-password\"]');"
        "if(!i)return null;i.focus();return 'ok'})()"
    )
    await cdp.send("Input.insertText", text=password)
    await asyncio.sleep(0.3)
    await cdp.eval("document.querySelector('.submit-btn').click(); 'clicked'")
    await asyncio.sleep(3.0)


async def ask_and_measure(cdp: CDP, base: str, question: str) -> dict:
    """新开一轮对话 → 提问 → 量「正文首次出现」与「可信度出现」的墙钟时刻。"""
    await cdp.goto(f"{base}/qa", 3.0)
    if not await cdp.eval("Boolean(document.querySelector('textarea.xs-input'))"):
        raise RuntimeError("问答页没有输入框")

    await cdp.eval(PROBE_JS)
    await cdp.eval("document.querySelector('textarea.xs-input').focus(); 'f'")
    await cdp.send("Input.insertText", text=question)
    await asyncio.sleep(0.3)
    # t0 在点击前一刻重置：包含 SSE 往返，才是用户真实等待
    await cdp.eval("window.__probe.t0 = performance.now(); 'reset'")
    await cdp.eval("document.querySelector('button.xs-send:not(.stop)')?.click(); 'sent'")

    for _ in range(90):  # 最多 45s
        await asyncio.sleep(0.5)
        probe = await cdp.eval(
            "window.__probe ? JSON.parse(JSON.stringify(window.__probe)) : null"
        ) or {}
        # 正文与可信度都出现就够了；拒答题不会出百分比，靠超时兜底
        if probe.get("firstText") and probe.get("firstScore"):
            break

    probe = await cdp.eval(
        "window.__probe ? JSON.parse(JSON.stringify(window.__probe)) : null"
    ) or {}
    # 标记要等打字机走完才渲染，多给一点时间再读一次
    await asyncio.sleep(0.6)
    tag = await cdp.eval(
        "document.querySelector('.qa-cache-tag')?.innerText || ''"
    ) or ""
    tip = await cdp.eval(
        "document.querySelector('.qa-cache-tag')?.getAttribute('title') || ''"
    ) or ""
    footer = await cdp.eval(
        "document.querySelector('.xbubble.assistant .xb-footer')?.innerText || ''"
    ) or ""
    return {
        "text_ms": round(probe.get("firstText") or 0),
        "score_ms": round(probe.get("firstScore") or 0),
        "text": (probe.get("text") or "").replace("\n", " ").strip(),
        "tag": tag.strip(),
        "tip": tip.strip(),
        "footer": footer.replace("\n", " ").strip(),
    }


async def main(base: str) -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append((name, ok, detail))
        print(f" {'[OK]' if ok else '[XX]'} {name:<32} {detail}")
        return ok

    try:
        cleared = clear_cache(base)
        print(f" 已清空答案缓存 {cleared} 条（制造确定性起点）\n")
    except Exception as e:  # noqa: BLE001
        print(f" [!] 清缓存失败，热查询可能不是第一次命中：{e}\n")

    async with websockets.connect(_ws_url(), max_size=40 * 1024 * 1024) as ws:
        cdp = CDP(ws)
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")
        await cdp.send(
            "Emulation.setDeviceMetricsOverride",
            width=1440, height=900, deviceScaleFactor=1, mobile=False,
        )
        await login(cdp, base, "admin", "demo1234")

        print(f" [冷] {QUESTION}")
        cold = await ask_and_measure(cdp, base, QUESTION)
        print(f"      正文 {cold['text_ms']}ms / 可信度 {cold['score_ms']}ms")
        check("冷查询正文出现", cold["text_ms"] > 0 and len(cold["text"]) >= 10,
              f"{cold['text_ms']}ms")
        check("冷查询没有缓存标记", not cold["tag"], f"tag={cold['tag'] or '（无）'}")

        print(f"\n [热] 同一问题再问一次")
        hot = await ask_and_measure(cdp, base, QUESTION)
        print(f"      正文 {hot['text_ms']}ms / 可信度 {hot['score_ms']}ms")
        print(f"      标记 {hot['tag'] or '（无）'}")
        print(f"      底栏 {hot['footer'] or '（无）'}")

        ratio = (hot["text_ms"] / cold["text_ms"]) if cold["text_ms"] else 1.0
        check("命中后正文立刻出现", 0 < hot["text_ms"] <= HOT_MAX_MS,
              f"{hot['text_ms']}ms（阈值 ≤{HOT_MAX_MS}ms）")
        check("命中明显快于冷查询", ratio <= HOT_RATIO_MAX,
              f"{cold['text_ms']}ms → {hot['text_ms']}ms（{ratio:.0%}，阈值 ≤{HOT_RATIO_MAX:.0%}）")
        check("页面标明「缓存命中」", "缓存命中" in hot["tag"], hot["tag"] or "未找到标记")
        check("tooltip 交代原始成本", "原始耗时" in hot["tip"], hot["tip"][:70] or "（无）")
        check("底栏耗时用本次实际值", "查询" in hot["footer"] and "ms" in hot["footer"],
              hot["footer"][:60])
        check("正文与冷查询一致", hot["text"][:40] == cold["text"][:40],
              f"{len(hot['text'])} 字")
        check("console 无错误", len(cdp.errors) == 0, f"{len(cdp.errors)} 条")
        for e in cdp.errors[:3]:
            print(f"      {e}")

    print("-" * 62)
    failed = [n for n, ok, _ in checks if not ok]
    if failed:
        print(f" 结论：失败 {len(failed)} 项 → {', '.join(failed)}")
        return 1
    print(" 结论：通过 ✓（缓存命中即时出字，且如实标注）")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    args = ap.parse_args()
    sys.exit(asyncio.run(main(args.base)))
