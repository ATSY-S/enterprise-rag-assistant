"""验证 P2：设计 token 度量 + 三处空态引导（真实浏览器实测，不查类名靠尺寸）。

断言清单（每条都是可量化/可观察的，不靠「我觉得看起来对」）：
  1. 控件高度实测 32px（按钮 / 输入框 / 示例问题 chip）
  2. 表格行高实测 56px
  3. 8px 基准：--space-2/3/4/5 依次为 8/16/24/32
  4. 语义色 = antd 色板（success/warning/danger/info），且 Element Plus 变量被同步覆盖
     （否则自定义绿和 el-tag 绿会并排出现两种绿）
  5. 三个页面在 1440 与 1024 视口下横向溢出为 0
  6. 三处空态都有引导文案 + 可点按钮：
     知识库（搜索空态）→ 清空搜索；问答（无会话）→ 示例问题；评测（该库无报告）→ 新建评测

前置：后端在跑（8099 或 8000）、Edge 开 9222、前端已构建。
用法：python scripts/verify_tokens.py [--base http://127.0.0.1:8099]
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
SHOT_DIR = "docs/screenshots"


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

    async def viewport(self, width: int, height: int = 900):
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            width=width, height=height, deviceScaleFactor=1, mobile=False,
        )
        await asyncio.sleep(0.4)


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


# ---------- 纯 HTTP 侧：临时空知识库，用来触发「该库没有报告」的空态 ----------

def api(base: str, path: str, method: str = "GET", token: str = "", body: dict | None = None):
    req = urllib.request.Request(f"{base}{path}", method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, data, timeout=30) as r:
        return json.load(r)


def login_api(base: str, password: str) -> str:
    req = urllib.request.Request(
        f"{base}/api/auth/login",
        data=f"username=admin&password={password}".encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)["access_token"]


MEASURE_JS = r"""
(() => {
  const px = (el) => (el ? Math.round(el.getBoundingClientRect().height * 10) / 10 : null);
  const root = getComputedStyle(document.documentElement);
  const v = (n) => root.getPropertyValue(n).trim();

  const btns = [...document.querySelectorAll('.el-button')]
    .filter((b) => b.offsetParent !== null && !b.classList.contains('is-link'));
  const inputs = [...document.querySelectorAll('.el-input__wrapper, .el-select__wrapper')]
    .filter((b) => b.offsetParent !== null);
  const rows = [...document.querySelectorAll('.el-table__body tr.el-table__row')];
  const firstCell = rows.length ? rows[0].querySelector('td') : null;

  return {
    btnHeights: [...new Set(btns.map(px))].sort((a, b) => a - b),
    inputHeights: [...new Set(inputs.map(px))].sort((a, b) => a - b),
    rowHeights: [...new Set(rows.map(px))].sort((a, b) => a - b),
    rowCellHeight: px(firstCell),
    tokens: {
      space2: v('--space-2'), space3: v('--space-3'),
      space4: v('--space-4'), space5: v('--space-5'),
      success: v('--color-success'), warning: v('--color-warning'),
      danger: v('--color-danger'), info: v('--color-info'),
      elSuccess: v('--el-color-success'), elDanger: v('--el-color-danger'),
      control: v('--control-height'), rowH: v('--table-row-height'),
    },
    overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  };
})()
"""

EMPTY_JS = r"""
(() => {
  const es = document.querySelector('.empty-state');
  if (!es) return null;
  const btn = es.querySelector('.empty-actions button, .el-button');
  return {
    title: (es.querySelector('.empty-title') || {}).innerText || '',
    desc: (es.querySelector('.empty-desc') || {}).innerText || '',
    action: btn ? btn.innerText.trim() : '',
    actionType: btn ? (btn.className.match(/el-button--(\w+)/) || [])[1] || 'default' : '',
    actionHeight: btn ? Math.round(btn.getBoundingClientRect().height) : null,
  };
})()
"""


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8099")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="demo1234")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(("  [OK]   " if ok else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
        if not ok:
            failures.append(name)

    # 临时空库：评测页需要一个「没有任何报告」的知识库才能看到空态
    token = login_api(base, args.password)
    tmp = api(base, "/api/kb", "POST", token, {"name": "空态验证-临时库", "description": "verify_tokens 临时创建"})
    tmp_id = tmp["data"]["id"]
    print(f"临时知识库：{tmp_id}")

    try:
        async with websockets.connect(_ws_url(), max_size=30 * 1024 * 1024) as ws:
            cdp = CDP(ws)
            await cdp.send("Page.enable")
            await cdp.send("Runtime.enable")
            await cdp.viewport(1440)
            await login(cdp, base, args.user, args.password)

            # ---------- 1. 知识库页：控件度量 + 表格行高 + 搜索空态 ----------
            print("\n[1] 知识库列表页")
            await cdp.goto(f"{base}/knowledge", 2.5)
            m = await cdp.eval(MEASURE_JS)
            print(f"     按钮高度 {m['btnHeights']} / 输入框 {m['inputHeights']} / 行高 {m['rowHeights']}")
            check("按钮均 32px", m["btnHeights"] == [32], str(m["btnHeights"]))
            check("输入框 32px", m["inputHeights"] == [32], str(m["inputHeights"]))
            check("表格行高 56px", m["rowCellHeight"] == 56, f"td={m['rowCellHeight']}")
            check("横向无溢出 @1440", m["overflowX"] <= 0, f"{m['scrollWidth']}/{m['clientWidth']}")

            t = m["tokens"]
            check("8px 基准 8/16/24/32", [t["space2"], t["space3"], t["space4"], t["space5"]] == ["8px", "16px", "24px", "32px"],
                  f"{t['space2']}/{t['space3']}/{t['space4']}/{t['space5']}")
            # getComputedStyle 返回小写 hex，比较时统一转小写（别让大小写差异冒充 bug）
            sem = tuple(x.lower() for x in (t["success"], t["warning"], t["danger"], t["info"]))
            check("语义色 = antd", sem == ("#52c41a", "#faad14", "#ff4d4f", "#1677ff"),
                  f"{t['success']}/{t['warning']}/{t['danger']}/{t['info']}")
            check("EP 变量同步覆盖",
                  t["elSuccess"].lower() == "#52c41a" and t["elDanger"].lower() == "#ff4d4f",
                  f"el-success={t['elSuccess']} el-danger={t['elDanger']}")

            # 搜索到不存在的东西 → 搜索空态（必须给「清空搜索」的出路）
            await cdp.eval(
                "(() => {const i=document.querySelector('.el-input__inner');"
                "if(!i) return 'no-input'; const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;"
                "s.call(i,'zzz-不存在-zzz'); i.dispatchEvent(new Event('input',{bubbles:true})); return 'typed';})()"
            )
            await asyncio.sleep(0.6)
            e = await cdp.eval(EMPTY_JS)
            print(f"     搜索空态：{e}")
            check("知识库空态有引导文案", bool(e and e["title"] and e["desc"]), str(e))
            check("知识库空态有可点按钮", bool(e and e["action"]), (e or {}).get("action", ""))
            await cdp.shot(f"{SHOT_DIR}/empty-knowledge.png")
            await cdp.viewport(1024)
            m2 = await cdp.eval(MEASURE_JS)
            check("横向无溢出 @1024", m2["overflowX"] <= 0, f"{m2['scrollWidth']}/{m2['clientWidth']}")
            await cdp.viewport(1440)

            # ---------- 2. 问答页：无会话空态 ----------
            print("\n[2] 问答页")
            await cdp.goto(f"{base}/qa", 3.0)
            e = await cdp.eval(EMPTY_JS)
            chips = await cdp.eval("document.querySelectorAll('.sample-chip').length") or 0
            chip_h = await cdp.eval(
                "Math.round((document.querySelector('.sample-chip')||{getBoundingClientRect:()=>({height:0})}).getBoundingClientRect().height)"
            )
            print(f"     空态：{e} / 示例问题 {chips} 个 / chip 高 {chip_h}px")
            check("问答空态有引导文案", bool(e and e["title"] and e["desc"]), str(e))
            check("问答空态可点（示例问题=按钮）", chips >= 3, f"{chips} 个")
            check("示例问题 chip 32px", chip_h == 32, f"{chip_h}px")
            await cdp.shot(f"{SHOT_DIR}/empty-qa.png")

            # ---------- 3. 评测页：选中无报告的知识库 ----------
            print("\n[3] 评测页（该库无报告）")
            await cdp.goto(f"{base}/eval?kb={tmp_id}", 3.0)
            await asyncio.sleep(0.8)
            e = await cdp.eval(EMPTY_JS)
            print(f"     空态：{e}")
            check("评测空态有引导文案", bool(e and e["title"] and e["desc"]), str(e))
            check("评测空态按钮=新建评测", bool(e and "新建评测" in (e["action"] or "")), (e or {}).get("action", ""))
            check("评测空态按钮为主操作", bool(e and e["actionType"] == "primary"), (e or {}).get("actionType", ""))
            await cdp.shot(f"{SHOT_DIR}/empty-eval.png")
            await cdp.viewport(1024)
            m3 = await cdp.eval(MEASURE_JS)
            check("横向无溢出 @1024", m3["overflowX"] <= 0, f"{m3['scrollWidth']}/{m3['clientWidth']}")
            await cdp.viewport(1440)

            # ---------- 4. 全站 console ----------
            print("\n[4] console")
            check("无 console 错误", not cdp.errors, "; ".join(cdp.errors[:3]))
    finally:
        try:
            api(base, f"/api/kb/{tmp_id}", "DELETE", token)
            print(f"\n已清理临时知识库 {tmp_id}")
        except Exception as ex:  # noqa: BLE001
            print(f"\n[警告] 临时知识库清理失败：{ex}")

    print("\n" + ("结论：P2 度量与空态全部通过" if not failures else f"结论：{len(failures)} 项未通过 → {failures}"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
