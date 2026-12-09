#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
引用对齐门禁（ADR-052）：省掉的这次 LLM 调用，不能是用漏判换来的。

这个门禁只回答一个问题
----------------------
**「按引用片段逐字对齐」判成 supported 的断言，NLI 会不会判它不合格？**

只要出现一次「对齐说 supported、NLI 说 unsupported/contradicted」，
就是对齐在放过坏答案，直接红。这条比「触发率高低」重要得多。

为什么必须固定答案
------------------
答案由 LLM 生成（temperature=0.2），每次都不一样；claim 切分随之变化，
faithfulness 的分母也在变。拿两次「各自重新生成」的结果去比校验策略，
比出来的是答案差异，不是校验差异（`scripts/diag_nli_jitter.py` 里有实测）。

所以真正的对照在**进程内**做：一次检索拿住 (answer, chunks)，然后对同一份输入
跑两遍校验（关对齐 / 开对齐）。REST 那一路只验接线：
`verification_route` 与 `grounding_method` 自洽、显式开关不进缓存、字段收得下。

用法
----
    ./.venv/Scripts/python.exe scripts/verify_cite_align.py
    ./.venv/Scripts/python.exe scripts/verify_cite_align.py --question "..." --question "..."
    ./.venv/Scripts/python.exe scripts/verify_cite_align.py --json eval_runs/cite_align.json

说明：每题 2 次检索 + 2 次 LLM 校验，**不进 CI**（CI 没有 Key）。
纯函数断言在 tests/test_cite_align.py 里，不依赖网络与模型。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from typing import Any

import httpx

OK = "[OK]"
BAD = "[X]"
INFO = "[--]"

# 取自评测集：前 6 题是数字/表格密集型（对齐的主要用武之地），
# 后 4 题含否定、指代、比较，用来验「该拦的都拦住了」
DEFAULT_QUESTIONS = [
    "公司2024年度营收是多少？同比增长多少？",
    "公司软件服务收入占比多少？",
    "公司目前有多少员工？技术人员占比多少？",
    "公司实验室面积和设备数量分别是多少？",
    "公司在哪些城市设有分支机构？",
    "运维部负责人是谁？团队多少人？",
    "公司的CEO是谁？",
    "省级电网项目的合同金额是多少？",
    "2024年公司净利润是1.2亿元，对吗？",
    "公司的培训体系包含哪些内容？",
]


class Report:
    def __init__(self) -> None:
        self.checks: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append((name, ok, detail))
        print(f" {OK if ok else BAD} {name:<40} {detail}")
        return ok

    def note(self, text: str) -> None:
        print(f" {INFO} {text}")

    @property
    def failed(self) -> list[str]:
        return [n for n, ok, _ in self.checks if not ok]


def login(client: httpx.Client, base: str, user: str, pwd: str) -> str:
    r = client.post(
        f"{base}/api/auth/login", data={"username": user, "password": pwd}, timeout=30
    )
    if r.status_code != 200:
        raise RuntimeError(f"登录失败 HTTP {r.status_code}: {r.text[:160]}")
    return r.json()["access_token"]


def pick_kb(client: httpx.Client, base: str, token: str, wanted: str | None) -> str:
    r = client.get(f"{base}/api/kb", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    data = r.json()
    items = data if isinstance(data, list) else data.get("data") or []
    if not items:
        raise RuntimeError("没有知识库可用")
    if wanted:
        if any(k.get("id") == wanted for k in items):
            return wanted
        raise RuntimeError(f"找不到知识库 {wanted}")
    items.sort(key=lambda k: k.get("doc_count", 0), reverse=True)
    return items[0]["id"]


def mechanism_selfcheck(rep: Report) -> None:
    """
    先证明开关没坏，再看真实语料触发几次。

    合成样本不碰知识库、不碰网络：它测的是「机制」——
    该走的走、该拦的拦、开关关了要回到 NLI。
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from src.grounding import GroundingChecker

    calls = {"n": 0}

    async def fake_llm(messages, **kwargs):  # noqa: ARG001
        calls["n"] += 1
        return '{"verdicts":[{"i":1,"v":"supported","cite":1,"why":"一致"}]}'

    chunks = [
        {
            "text": (
                "# 组织架构\n公司在全国共设有 5 个分支机构（含总部）：\n"
                "北京（总部）、上海（分公司）、深圳（分公司）、成都（分公司）、武汉（办事处）。\n"
                "西安、杭州仅有常驻销售代表 1 至 2 人，不设办公场所，不计入分支机构数量。"
            ),
            "source": "组织架构.md",
        }
    ]
    answer = (
        "公司共设有 5 个分支机构（含总部）：北京、上海、深圳、成都、武汉[1]。"
        "西安、杭州仅有常驻销售代表 1 至 2 人，不设办公场所[1]。"
    )

    c = GroundingChecker(llm_call=fake_llm, use_llm=True, cite_align_enabled=True)
    r = asyncio.run(c.acheck(answer, chunks))
    rep.check("机制自检：逐字重述走引用对齐", r["method"] == "cite_align", r["method"])
    rep.check("机制自检：引用对齐一次 LLM 都没调", calls["n"] == 0, f"llm_calls={calls['n']}")
    rep.check(
        "机制自检：逐条留下引用与证据句",
        bool(r["details"].get("align"))
        and all(a["cites"] == [1] and a["evidence"] for a in r["details"]["align"]),
        f"{len(r['details'].get('align') or [])} 条",
    )

    calls["n"] = 0
    wrong = asyncio.run(
        c.acheck("公司共设有 6 个分支机构（含总部）：北京、上海、深圳[1]。", chunks)
    )
    rep.check(
        "机制自检：改数字必须走 LLM",
        wrong["method"] == "llm_nli" and calls["n"] == 1,
        f"{wrong['method']} llm_calls={calls['n']} reasons={wrong['details'].get('align_reasons')}",
    )

    calls["n"] = 0
    off = GroundingChecker(llm_call=fake_llm, use_llm=True, cite_align_enabled=False)
    back = asyncio.run(off.acheck(answer, chunks))
    rep.check(
        "机制自检：开关关掉回到 NLI",
        back["method"] == "llm_nli" and calls["n"] == 1,
        f"{back['method']} llm_calls={calls['n']}",
    )

    # ---- 实体级比对（ADR-054）----
    #
    # 这三条是「篡改探针」：真实语料上的答案都是对的，实体检查在它上面
    # 一次都不会触发（本轮 9 题 0 次）——不主动注入错误，就不知道它有没有用。
    # 长句是关键：把李四换成王五只错 2 个二元组（27 个里），覆盖率 0.926，
    # 数字 25 / 5 也全是原文里的真数字，旧判据一定会放过。
    long_chunks = [
        {
            "text": (
                "研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层。"
                "运维部负责人为王五，编制 18 人，办公地点在北京总部 6 层。"
            ),
            "source": "组织架构.md",
        }
    ]
    honest = "研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层[1]。"
    ok = asyncio.run(c.acheck(honest, long_chunks))
    rep.check(
        "机制自检：长句如实重述仍走引用对齐",
        ok["method"] == "cite_align",
        f"{ok['method']} reasons={ok['details'].get('align_reasons')}",
    )

    calls["n"] = 0
    person = asyncio.run(
        c.acheck("研发部负责人为赵敏，编制 25 人，办公地点在北京总部 5 层[1]。", long_chunks)
    )
    rep.check(
        "机制自检：长句换人名必须走 LLM",
        person["method"] == "llm_nli" and calls["n"] >= 1,
        f"{person['method']} reasons={person['details'].get('align_reasons')} "
        f"missing={[x.get('missing') for x in (person['details'].get('align_failed') or [])]}",
    )

    dept = asyncio.run(
        c.acheck("测试部负责人为李四，编制 25 人，办公地点在北京总部 5 层[1]。", long_chunks)
    )
    rep.check(
        "机制自检：长句换部门必须走 LLM",
        dept["method"] == "llm_nli",
        f"{dept['method']} reasons={dept['details'].get('align_reasons')}",
    )

    # 反过来证明「是实体比对挡住了它」：关掉之后同一条断言会被放过
    no_entity = GroundingChecker(
        llm_call=fake_llm,
        use_llm=True,
        cite_align_enabled=True,
        entity_check_enabled=False,
    )
    leaked = asyncio.run(
        no_entity.acheck("研发部负责人为赵敏，编制 25 人，办公地点在北京总部 5 层[1]。", long_chunks)
    )
    rep.check(
        "机制自检：关掉实体比对后旧判据确实放过它",
        leaked["method"] == "cite_align",
        f"{leaked['method']}（这条就是 ADR-054 要补的洞）",
    )


def wiring_checks(
    client: httpx.Client,
    base: str,
    kb_id: str,
    headers: dict[str, str],
    question: str,
    rep: Report,
) -> dict[str, Any]:
    """REST 只验接线：字段收得下、route 与 method 自洽、显式开关不进缓存。"""
    body = {
        "question": question,
        "top_k": 5,
        "high_precision": False,
        "use_cache": True,  # 故意开着：显式指定对齐时必须无视缓存
        "verify_cite_align": True,
    }
    r = client.post(f"{base}/api/kb/{kb_id}/query", headers=headers, json=body, timeout=180)
    if r.status_code != 200:
        rep.check("REST 接受 verify_cite_align 字段", False, f"HTTP {r.status_code} {r.text[:120]}")
        return {}
    d = r.json()["data"]

    route = (d.get("verification_route") or "").lower()
    method = (d.get("grounding_method") or "").lower()
    rep.check(
        "显式指定对齐的请求不进缓存",
        d.get("cached") is False,
        f"cached={d.get('cached')}",
    )
    if route == "cite_align":
        rep.check("route=cite_align 时 method 也是 cite_align", method == "cite_align", method)
        rep.check(
            "引用对齐的答案可信度为满分",
            d.get("faithfulness") == 1.0,
            f"faithfulness={d.get('faithfulness')}",
        )
    else:
        rep.check(
            "未走对齐时不冒称 cite_align",
            method != "cite_align",
            f"method={method} route={route}",
        )
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.getenv("RAG_BASE", "http://127.0.0.1:8099"))
    ap.add_argument("--kb", default=None)
    ap.add_argument("--user", default=os.getenv("DEMO_USER", "admin"))
    ap.add_argument("--password", default=os.getenv("DEMO_PASSWORD", "demo1234"))
    ap.add_argument("--question", action="append", dest="questions")
    ap.add_argument("--json", default=None, help="把逐题结果写到这个路径")
    ap.add_argument("--no-wiring", action="store_true", help="跳过 REST 接线检查")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    questions = args.questions or DEFAULT_QUESTIONS
    rep = Report()
    rows: list[dict[str, Any]] = []

    mechanism_selfcheck(rep)

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from src.config import get_settings
    from src.knowledge_base import KnowledgeBaseManager

    settings = get_settings()
    mgr = KnowledgeBaseManager(settings.working_dir)

    with httpx.Client() as client:
        token = login(client, base, args.user, args.password)
        headers = {"Authorization": f"Bearer {token}"}
        kb_id = pick_kb(client, base, token, args.kb)
        rep.note(f"知识库 {kb_id}，{len(questions)} 个问题")

        if not args.no_wiring:
            wiring_checks(client, base, kb_id, headers, questions[0], rep)

        pipeline = mgr.get_query_pipeline(kb_id)
        if pipeline is None:
            print("拿不到查询管道，检查 kb_id")
            return 2

        triggered = 0
        comparable = 0
        saved_ms = 0

        for q in questions:
            # 一次检索拿住答案与完整片段：后面两次校验用**同一份输入**
            t0 = time.perf_counter()
            d = asyncio.run(
                pipeline.aquery(
                    q, use_cache=False, verify_routing=False, cite_align=False
                )
            )
            base_ms = int((time.perf_counter() - t0) * 1000)
            answer = d.get("answer") or ""
            chunks = d.get("chunks") or []

            if not answer or d.get("is_refusal") or not chunks:
                rep.note(f"· {q[:24]}… 拒答或空答案，跳过")
                continue

            tn = time.perf_counter()
            nli = asyncio.run(
                pipeline.checker.acheck(answer, chunks, routing=False, cite_align=False)
            )
            nli_ms = int((time.perf_counter() - tn) * 1000)
            t1 = time.perf_counter()
            al = asyncio.run(
                pipeline.checker.acheck(answer, chunks, routing=False, cite_align=True)
            )
            align_ms = int((time.perf_counter() - t1) * 1000)

            route = (al.get("details") or {}).get("verification_route")
            row = {
                "question": q,
                "answer": answer,
                "claims": (al.get("details") or {}).get("total_claims"),
                "route": route,
                "method": al.get("method"),
                "faithfulness_align": al.get("faithfulness"),
                "faithfulness_nli": nli.get("faithfulness"),
                "verdicts_nli": [v["verdict"] for v in nli.get("verdicts") or []],
                "align": (al.get("details") or {}).get("align"),
                "align_reasons": (al.get("details") or {}).get("align_reasons"),
                "align_failed": (al.get("details") or {}).get("align_failed"),
                "align_ms": align_ms,
                "nli_ms": nli_ms,
                "base_ms": base_ms,
            }
            rows.append(row)

            summary = (
                f"· {q[:24]}… align={route} "
                f"nli={nli.get('faithfulness')}/{nli_ms}ms "
                f"对齐={al.get('faithfulness')}/{align_ms}ms"
            )
            if route != "cite_align":
                print(f"\n {summary}")
                rep.note(f"    回 NLI 的原因：{row['align_reasons']}")
                rep.check(
                    f"「{q[:10]}…」没对齐时 method 不是 cite_align",
                    al.get("method") != "cite_align",
                    f"method={al.get('method')}",
                )
                comparable += 1
                continue

            triggered += 1
            comparable += 1
            print(f"\n {summary}")
            rep.note(
                f"    对齐明细：{[(a['cites'], a['coverage']) for a in (row['align'] or [])]}"
            )

            # 核心断言：对齐判 supported 的断言，NLI 也必须认为全被支持。
            # 这里比的是**同一份答案**，所以「NLI 只给 0.5」就是对齐放水了。
            ok = nli.get("faithfulness") == 1.0
            rep.check(
                f"「{q[:10]}…」对齐与 NLI 结论一致",
                ok,
                f"nli={nli.get('faithfulness')} verdicts={row['verdicts_nli']}",
            )
            if not ok:
                failed = [
                    (v["claim"][:40], v["verdict"])
                    for v in (nli.get("verdicts") or [])
                    if v["verdict"] != "supported"
                ]
                rep.note(f"    NLI 不认的断言：{failed}")
            else:
                saved_ms += max(0, nli_ms - align_ms)
                rep.note(f"    校验耗时 {nli_ms}ms → {align_ms}ms（省下一次 LLM 调用）")
                rep.check(
                    f"「{q[:10]}…」对齐必须比 NLI 快",
                    align_ms < nli_ms,
                    f"{align_ms}ms vs {nli_ms}ms",
                )

    print("\n" + "=" * 62)
    if comparable:
        ratio = triggered / comparable
        print(f" 对齐率：{triggered}/{comparable} = {ratio:.0%}")
        if triggered:
            print(f" 校验环节合计省下 {saved_ms}ms（{triggered} 次 LLM 调用被跳过）")
        else:
            print(" 未触发：本批答案的断言都没能完整落在被引用的片段上（见上面的原因）")
    else:
        print(" 没有可比样本（全部拒答或上游不可用）")

    if args.json:
        os.makedirs(os.path.dirname(args.json) or ".", exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "kb_id": kb_id,
                    "triggered": triggered,
                    "comparable": comparable,
                    "rows": rows,
                },
                f,
                ensure_ascii=False,
                indent=1,
            )
        rep.note(f"结果已写入 {args.json}")

    failed = rep.failed
    print(f"\n {len(rep.checks) - len(failed)}/{len(rep.checks)} 通过")
    if failed:
        print(" 失败项：")
        for name in failed:
            print(f"   - {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
