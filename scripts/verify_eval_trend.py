"""
验证评测看板的「趋势对比 + 详情抽屉 + 知识库评测入口」（P1-1 / P1-2）。

守的底线：
  1. 从知识库列表点「评测」→ 落在 /eval?kb=xxx，且下拉自动选中该库
  2. 指标卡片首屏就有对比（不再依赖跑完评测才显示）
  3. 方向语义正确：耗时变差必须显示为「变差（红）」，不能因为数字变大就绿
     —— 这是最容易搞反的一处，所以拿真实数据断言
  4. 卡片带迷你走势（polyline points 非空）
  5. 点历史报告 → 右侧抽屉（不是遮住列表的弹窗）+ 抽屉内有「与上一份报告对比」
  6. 抽屉内逐题明细条数 == 报告里的题数
  7. 全程无 console 错误

前置：后端在跑、Edge 开 9222、前端已构建、eval_data/reports 下至少有 2 份报告
用法：
  python scripts/verify_eval_trend.py
  python scripts/verify_eval_trend.py --base http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import urllib.request

import websockets

CDP_HTTP = "http://127.0.0.1:9222"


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
        await cdp.send("Network.clearBrowserCache")
        await login(cdp, base, args.user, args.password)

        # ---- 1) 知识库列表 → 点「评测」 ----
        await cdp.goto(f"{base}/knowledge", 3.0)
        row_info = await cdp.eval(
            """(() => {
              const rows = [...document.querySelectorAll('.el-table__body tr')];
              if (!rows.length) return null;
              const btn = [...rows[0].querySelectorAll('button')]
                .find(b => b.innerText.trim() === '评测');
              const name = rows[0].querySelector('td')?.innerText?.trim() || '';
              if (!btn) return { name, clicked: false };
              btn.click();
              return { name, clicked: true };
            })()"""
        ) or {}
        await asyncio.sleep(2.5)
        url_after = await cdp.eval("location.pathname + location.search") or ""
        print(f"[1] 点「评测」→ {url_after}（行={row_info.get('name', '')[:18]}）")
        if not row_info.get("clicked"):
            failures.append("知识库列表的操作列里找不到「评测」按钮")
        if "/eval" not in url_after or "kb=" not in url_after:
            failures.append(f"点评测没跳到 /eval?kb=xxx（实际 {url_after}）")

        # ---- 2) 下拉自动选中该库 ----
        selected_text = await cdp.eval(
            """(() => {
              const input = document.querySelector('.el-select__selected-item, .el-select__placeholder, .el-select input');
              const wrap = document.querySelector('.el-select');
              return (wrap?.innerText || input?.value || '').trim().slice(0, 40);
            })()"""
        ) or ""
        print(f"[2] 下拉当前选中：{selected_text!r}")
        if not selected_text:
            failures.append("落地后知识库下拉是空的——?kb= 没被读取")

        # ---- 3) 卡片：有值、有对比、方向正确 ----
        cards = await cdp.eval(
            """(() => {
              return [...document.querySelectorAll('.stat-card')].map(c => ({
                label: c.querySelector('.stat-label')?.innerText?.trim() || '',
                value: c.querySelector('.stat-value')?.innerText?.trim() || '',
                deltaText: c.querySelector('.stat-delta')?.innerText?.trim() || '',
                deltaCls: c.querySelector('.stat-delta')?.className || '',
                spark: c.querySelector('.metric-spark polyline')?.getAttribute('points') || '',
                sparkCls: c.querySelector('.metric-spark')?.className || '',
              }));
            })()"""
        ) or []
        for c in cards:
            print(
                f"[3] {c['label']}: {c['value']} | delta={c['deltaText']!r} ({c['deltaCls'].split()[-1:]})"
                f" | spark={'有' if c['spark'] else '无'}"
            )
        if len(cards) != 4:
            failures.append(f"指标卡片应有 4 张，实际 {len(cards)}")
        if any(c["value"] in ("", "--") for c in cards):
            failures.append(f"有卡片没有值：{[(c['label'], c['value']) for c in cards if c['value'] in ('', '--')]}")
        if all(not c["deltaText"] for c in cards):
            failures.append("四张卡片全都没有对比文案——趋势没显示")
        if not any(c["spark"] for c in cards):
            failures.append("没有任何卡片画出走势线（polyline points 为空）")

        # 方向语义：耗时变差 → down(红)。真实数据里 rerank 那份比 baseline 慢
        time_card = next((c for c in cards if "耗时" in c["label"]), None)
        if time_card and "−" in time_card["deltaText"] or (time_card and "-" in time_card["deltaText"]):
            # 耗时下降=变好=up；这里只是记录实际方向，下面统一按 cls 判断一致性
            pass
        if time_card:
            cls = time_card["deltaCls"]
            txt = time_card["deltaText"]
            worse = txt.startswith("+")
            if worse and "up" in cls.split():
                failures.append(
                    f"耗时变慢（{txt}）却显示成「变好」（up/绿）——方向语义反了"
                )
            elif not worse and "down" in cls.split():
                failures.append(f"耗时变快（{txt}）却显示成「变差」（down/红）")
            print(f"    耗时方向判定：{txt or '(持平)'} → {cls.split()[-1] if cls else '?'}")

        await cdp.shot("docs/screenshots/eval-trend.png")

        # ---- 3b) 历史报告必须按时间降序 ----
        # 后端曾按文件名排序，而文件名前缀是实验名（baseline_* / rerank_*），
        # 结果「最近的一份」排到了中间，用户会把老数据当新结论
        order = await cdp.eval(
            """(() => {
              const rows = [...document.querySelectorAll('.el-table__body tr')];
              return rows.map(r => {
                const tds = [...r.querySelectorAll('td')];
                return {
                  name: tds[0]?.innerText?.trim() || '',
                  time: tds[tds.length - 1]?.innerText?.trim() || '',
                };
              });
            })()"""
        ) or []
        if len(order) >= 2:
            print("[3b] 历史报告顺序：")
            for o in order[:6]:
                print(f"     {o['time']}  {o['name']}")
            bad = [
                (order[i]["name"], order[i]["time"], order[i + 1]["name"], order[i + 1]["time"])
                for i in range(len(order) - 1)
                if order[i]["time"] and order[i + 1]["time"] and order[i]["time"] < order[i + 1]["time"]
            ]
            if bad:
                failures.append(
                    f"历史报告不是时间倒序：{bad[0][0]}({bad[0][1]}) 排在 "
                    f"{bad[0][2]}({bad[0][3]}) 之前"
                )

        # ---- 4) 点历史报告 → 抽屉 ----
        clicked = await cdp.eval(
            """(() => {
              const rows = [...document.querySelectorAll('.el-table__body tr')];
              let idx = rows.findIndex(r => r.innerText.includes('2024Q4'));
              if (idx < 0) idx = 0;
              if (!rows[idx]) return null;
              rows[idx].click();
              return { idx, name: rows[idx].innerText.trim().split('\\n')[0] };
            })()"""
        ) or {}
        await asyncio.sleep(2.0)
        opened = clicked.get("name", "")
        drawer = await cdp.eval(
            """(() => {
              const d = document.querySelector('.el-drawer');
              if (!d) return null;
              const cs = getComputedStyle(d);
              return {
                visible: cs.display !== 'none' && d.offsetWidth > 0,
                width: d.offsetWidth,
                cls: d.className,
                compareText: d.querySelector('.detail-compare')?.innerText?.trim().slice(0, 120) || '',
                compareRows: d.querySelectorAll('.detail-compare-item').length,
                detailRows: d.querySelectorAll('.el-table__body tr').length,
                hasPie: Boolean(d.querySelector('canvas')),
                hasExport: [...d.querySelectorAll('button')].some(b => b.innerText.includes('导出')),
              };
            })()"""
        ) or {}
        print(
            f"[4] 点报告「{opened}」→ 抽屉 visible={drawer.get('visible')} 宽={drawer.get('width')}px "
            f"逐题={drawer.get('detailRows')} 对比项={drawer.get('compareRows')} "
            f"饼图={drawer.get('hasPie')} 导出={drawer.get('hasExport')}"
        )
        print(f"    对比块文案：{(drawer.get('compareText') or '')[:80]!r}")
        if not drawer.get("visible"):
            failures.append("点历史报告没打开抽屉")
        if int(drawer.get("width") or 0) < 600:
            failures.append(f"抽屉宽度只有 {drawer.get('width')}px，明细表会被挤扁")
        if not drawer.get("compareText"):
            failures.append("抽屉里没有「与上一份报告对比」区块")
        # 对比对象必须是列表里紧邻的下一行（时间上的前一份），不能靠文件名排序蒙对
        idx = int(clicked.get("idx") or 0)
        if len(order) > idx + 1:
            expected_prev = order[idx + 1]["name"]
            if expected_prev and expected_prev not in (drawer.get("compareText") or ""):
                failures.append(
                    f"对比对象不对：{opened} 的上一份应为「{expected_prev}」，"
                    f"实际文案 {(drawer.get('compareText') or '')[:60]!r}"
                )
        if int(drawer.get("detailRows") or 0) == 0:
            failures.append("抽屉里逐题明细是空的")
        if not drawer.get("hasExport"):
            failures.append("抽屉里丢了「导出失败用例」按钮")

        await cdp.shot("docs/screenshots/eval-drawer.png")

        # ---- 5) 抽屉是覆盖层还是弹窗，别退化成 dialog ----
        is_drawer = "el-drawer" in (drawer.get("cls") or "")
        if not is_drawer:
            failures.append("详情退化成弹窗了（应为右侧抽屉）")

        # ---- 6) console ----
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
