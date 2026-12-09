"""
验证引用角标联动 + Markdown 渲染（P0-3）。

守的底线：
  1. 答案正文走 Markdown 渲染（出现 p/strong/li 等结构标签），不是一坨纯文本
  2. 正文里的 [n] 变成可点击角标，且编号在片段数范围内的才可点
     （模型自己编的编号必须标成 is-dangling，不能假装能点）
  3. 点角标 → 引用面板自动展开 → 滚动到对应片段 → 该片段闪一下
  4. 引用条目默认 3 行截断，点「展开全文」后完整显示
  5. 全程无 console 错误

前置：后端在跑、Edge 开 9222、前端已构建（单端口形态）
用法：
  python scripts/verify_citations.py
  python scripts/verify_citations.py --base http://127.0.0.1:8099
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import urllib.request

import websockets

from gate_cache import try_clear_cache

CDP_HTTP = "http://127.0.0.1:9222"

SEL_INPUT = "textarea.xs-input"
SEL_SEND = "button.xs-send:not(.stop)"
SEL_ANSWER = ".xbubble.assistant .qa-answer"
SEL_CITE = ".cite-ref"
SEL_DANGLE = ".cite-ref.is-dangling"
SEL_SOURCE_ITEM = ".qa-source-item"
SEL_SOURCE_TEXT = ".qa-source-text"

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
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="demo1234")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    # 清答案缓存（与上面的浏览器缓存是两件事）：引用面板要验的是这次检索
    # 真召回了几条片段，命中缓存就验的是上一次的片段。
    print(f"[准备] {try_clear_cache(base, user=args.user, password=args.password)}")

    failures: list[str] = []
    notes: list[str] = []

    async with websockets.connect(_ws_url(), max_size=30 * 1024 * 1024) as ws:
        cdp = CDP(ws)
        await cdp.send("Page.enable")
        await cdp.send("Runtime.enable")
        await cdp.send("Network.enable")
        await cdp.send(
            "Emulation.setDeviceMetricsOverride",
            width=1440, height=900, deviceScaleFactor=1, mobile=False,
        )

        # 清缓存，确保拿到的是刚构建的产物
        await cdp.send("Network.clearBrowserCache")
        await login(cdp, base, args.user, args.password)
        await cdp.goto(f"{base}/qa", 3.0)

        if not await cdp.eval(f"Boolean(document.querySelector('{SEL_INPUT}'))"):
            print("页面没渲染出输入框，检查前端构建与路由")
            return 2

        await cdp.eval(f"document.querySelector('{SEL_INPUT}').focus(); 'f'")
        await cdp.send("Input.insertText", text=QUESTION)
        await asyncio.sleep(0.2)
        await cdp.eval(f"document.querySelector('{SEL_SEND}')?.click(); 'clicked'")

        # 等答案出现并打完字（可信度条出现 = 结论区已挂载）
        answer_html = ""
        for _ in range(90):
            await asyncio.sleep(1.0)
            answer_html = await cdp.eval(
                f"document.querySelector('{SEL_ANSWER}')?.innerHTML || ''"
            ) or ""
            if answer_html and await cdp.eval(
                "Boolean(document.querySelector('.xbubble.assistant .qa-score'))"
            ):
                break

        print(f"[0] 答案节点长度 = {len(answer_html)} 字符")
        if not answer_html:
            print("没拿到答案，后续检查无意义")
            return 2

        # ---- 1) Markdown 是否真渲染 ----
        tags = await cdp.eval(
            f"""(() => {{
              const el = document.querySelector('{SEL_ANSWER}');
              if (!el) return null;
              const q = (s) => el.querySelectorAll(s).length;
              return {{
                p: q('p'), strong: q('strong'), li: q('li'),
                h: q('h1,h2,h3,h4'), code: q('code'), table: q('table'),
                br: q('br'), text: el.innerText.slice(0, 80),
              }};
            }})()"""
        ) or {}
        print(
            f"[1] 结构标签：p={tags.get('p')} strong={tags.get('strong')} li={tags.get('li')} "
            f"h={tags.get('h')} code={tags.get('code')} table={tags.get('table')}"
        )
        print(f"    正文开头：{tags.get('text', '')!r}")
        structured = sum(
            int(tags.get(k) or 0) for k in ("p", "strong", "li", "h", "code", "table")
        )
        has_raw_marker = "**" in (tags.get("text") or "")
        if structured == 0:
            failures.append("答案没有任何 Markdown 结构标签——渲染没生效或模型没输出 Markdown")
        if has_raw_marker:
            failures.append("正文里能看到裸的 ** 标记——Markdown 没被解析")

        # ---- 2) 角标抽取与合法性 ----
        cites = await cdp.eval(
            f"""(() => {{
              const els = [...document.querySelectorAll('{SEL_ANSWER} {SEL_CITE}')];
              return {{
                total: els.length,
                refs: els.map(e => e.dataset.ref),
                dangling: els.filter(e => e.classList.contains('is-dangling')).length,
                clickable: els.filter(e => e.getAttribute('role') === 'button').length,
              }};
            }})()"""
        ) or {}
        n_src = await cdp.eval(f"document.querySelectorAll('{SEL_SOURCE_ITEM}').length") or 0
        print(
            f"[2] 角标 {cites.get('total')} 个（可点 {cites.get('clickable')} / "
            f"悬空 {cites.get('dangling')}），引用片段 {n_src} 条，编号 {cites.get('refs')}"
        )
        if not cites.get("total"):
            failures.append("正文里没有引用角标——联动的入口本身就不存在")
        if int(cites.get("dangling") or 0):
            notes.append(
                f"有 {cites['dangling']} 个角标编号超出片段数（模型编号越界），"
                "已按设计标为悬空不可点"
            )

        # 相邻角标间距：模型爱连写 [1][3][4]，边距不够会糊成 "134"
        gaps = await cdp.eval(
            f"""(() => {{
              const els = [...document.querySelectorAll('{SEL_ANSWER} {SEL_CITE}')];
              const gaps = [];
              for (let i = 1; i < els.length; i++) {{
                const a = els[i - 1].getBoundingClientRect();
                const b = els[i].getBoundingClientRect();
                if (Math.abs(a.top - b.top) > 4) continue;   // 跨行了不算相邻
                gaps.push(Math.round((b.left - a.right) * 10) / 10);
              }}
              return gaps;
            }})()"""
        ) or []
        if gaps:
            print(f"[2b] 相邻角标水平间距：{gaps} px")
            if min(gaps) < 4:
                failures.append(
                    f"相邻角标间距只有 {min(gaps)}px，会糊成一个数字（应 ≥4px）"
                )

        # 同组角标不能被拆到两行：inline 元素跨行时 getClientRects() 会返回多段
        groups = await cdp.eval(
            f"""(() => {{
              const gs = [...document.querySelectorAll('{SEL_ANSWER} .cite-group')];
              return gs.map(g => ({{
                text: g.innerText,
                rects: g.getClientRects().length,
              }}));
            }})()"""
        ) or []
        if groups:
            split = [g for g in groups if int(g.get("rects") or 0) > 1]
            print(
                f"[2d] 角标组 {len(groups)} 个："
                + ", ".join(f"{g['text']}（{g['rects']} 段）" for g in groups[:4])
            )
            if split:
                failures.append(
                    f"角标组 {split[0]['text']} 被拆成 {split[0]['rects']} 行——"
                    "角标和它标注的句子会被割开"
                )

        # 来源与分数文案：不能把通道名当文件名、不能把 RRF 当相似度
        texts = await cdp.eval(
            f"""(() => {{
              const items = [...document.querySelectorAll('{SEL_SOURCE_ITEM}')];
              return items.map(e => ({{
                file: e.querySelector('.qa-source-file')?.innerText || '',
                score: e.querySelector('.qa-source-score')?.innerText || '',
              }}));
            }})()"""
        ) or []
        print(f"[2c] 来源/分数：{[ (t['file'], t['score']) for t in texts ][:3]}")
        bad_file = [t for t in texts if t["file"] in ("graph", "bm25", "vector", "both")]
        if bad_file:
            failures.append(f"来源栏直接显示了通道名 {bad_file[0]['file']}——用户看不出出处")
        bad_score = [t for t in texts if "相似度" in t["score"]]
        if bad_score:
            failures.append("分数仍被标成「相似度」——后端给的是 RRF 相对分，不是余弦相似度")

        # ---- 3) 点角标 → 展开 + 滚动 + 高亮 ----
        if cites.get("clickable"):
            # 注意：Element Plus 把展开态挂在 .el-collapse-item 和 __header 上，
            # __wrap 只有 is-active 不会加（第一版判断错了，误报「没展开」）
            def _opened_expr() -> str:
                return (
                    "(() => {"
                    " const h = document.querySelector('.qa-sources .el-collapse-item__header');"
                    " return h ? h.getAttribute('aria-expanded') === 'true' : false;"
                    "})()"
                )

            before = await cdp.eval(_opened_expr())
            target = await cdp.eval(
                """(() => {
                  const el = [...document.querySelectorAll('.qa-answer .cite-ref')]
                    .find(e => e.getAttribute('role') === 'button');
                  if (!el) return null;
                  el.click();
                  return el.dataset.ref;
                })()"""
            )
            await asyncio.sleep(0.9)
            state = await cdp.eval(
                f"""(() => {{
                  const items = [...document.querySelectorAll('{SEL_SOURCE_ITEM}')];
                  const flashed = items.find(e => e.classList.contains('is-flash'));
                  const rect = flashed ? flashed.getBoundingClientRect() : null;
                  const panel = document.querySelector('.qa-sources .el-collapse-item');
                  return {{
                    opened: {_opened_expr()},
                    panelH: panel ? panel.offsetHeight : 0,
                    flashedId: flashed ? flashed.id : null,
                    inView: rect ? (rect.top < window.innerHeight && rect.bottom > 0) : false,
                  }};
                }})()"""
            ) or {}
            print(
                f"[3] 点角标 [{target}]：面板 展开前={before} 展开后={state.get('opened')} "
                f"高={state.get('panelH')}px 高亮片段={state.get('flashedId')} "
                f"在视口内={state.get('inView')}"
            )
            if not state.get("opened"):
                failures.append("点角标后引用面板没展开——联动第一步就断了")
            got = state.get("flashedId") or ""
            if not got.endswith(f"-{int(target) - 1}"):
                failures.append(
                    f"点角标 [{target}] 没高亮第 {int(target) - 1} 条片段（实际 {got or '无'}）"
                )
            if not state.get("inView"):
                failures.append("被高亮的片段不在视口内——滚动了但没滚到位")

        # ---- 4) 截断与展开 ----
        clamp = await cdp.eval(
            f"""(() => {{
              const t = [...document.querySelectorAll('{SEL_SOURCE_TEXT}')];
              const btn = document.querySelector('.qa-source-toggle');
              const clamped = t.filter(e => e.classList.contains('is-clamped'));
              const heights = clamped.map(e => e.offsetHeight);
              const raw = t.filter(e => !e.classList.contains('is-clamped')).map(e => e.offsetHeight);
              return {{
                all: t.length,
                clamped: clamped.length,
                hasBtn: Boolean(btn),
                maxClampedH: heights.length ? Math.max(...heights) : 0,
                maxRawH: raw.length ? Math.max(...raw) : 0,
              }};
            }})()"""
        ) or {}
        print(
            f"[4] 引用正文 {clamp.get('all')} 条，默认截断 {clamp.get('clamped')} 条"
            f"（最高 {clamp.get('maxClampedH')}px，未截断最高 {clamp.get('maxRawH')}px），"
            f"展开按钮={clamp.get('hasBtn')}"
        )
        if int(clamp.get("all") or 0) and not int(clamp.get("clamped") or 0):
            failures.append("引用正文全都没有截断——长片段会把面板撑爆")
        # 只看类名不够：第一版用 -webkit-line-clamp + pre-wrap，类名照样在但不生效
        if int(clamp.get("clamped") or 0) and int(clamp.get("maxClampedH") or 0) > 90:
            failures.append(
                f"截断类名在但没生效（实测高度 {clamp.get('maxClampedH')}px，应 ≤66px）"
            )
        if clamp.get("hasBtn") and int(clamp.get("clamped") or 0):
            await cdp.eval("document.querySelector('.qa-source-toggle').click(); 'ok'")
            await asyncio.sleep(0.4)
            after = await cdp.eval(
                f"document.querySelectorAll('{SEL_SOURCE_TEXT}.is-clamped').length"
            ) or 0
            h_after = await cdp.eval(
                f"""(() => {{
                  const t = [...document.querySelectorAll('{SEL_SOURCE_TEXT}')];
                  const open = t.find(e => !e.classList.contains('is-clamped'));
                  return open ? open.offsetHeight : 0;
                }})()"""
            ) or 0
            print(f"    点「展开全文」后仍截断 {after} 条（应少 1），展开条高度 {h_after}px")
            if int(after) >= int(clamp.get("clamped") or 0):
                failures.append("点展开全文没生效——截断状态没解除")
            if h_after and h_after <= int(clamp.get("maxClampedH") or 0):
                failures.append("展开后高度没变化——看起来解除了截断但实际没放开")

        await cdp.shot("docs/screenshots/qa-citations.png")

        # ---- 5) console 错误 ----
        real_errors = [e for e in cdp.errors if e and "favicon" not in e.lower()]
        print(f"[5] console 错误 {len(real_errors)} 条")
        for e in real_errors[:5]:
            print(f"    ! {e[:160]}")
        if real_errors:
            failures.append(f"出现 {len(real_errors)} 条 console 错误")

    print()
    for n in notes:
        print(f"[注] {n}")
    if failures:
        print("\n失败项：")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("全部通过 ✓")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
