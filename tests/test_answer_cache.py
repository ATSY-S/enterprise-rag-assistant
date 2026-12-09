"""
答案缓存回归测试（不依赖 LLM / 网络 / minirag 检索）

覆盖的不变量，每一条都对应一个真实会出事的地方：

  1. 归一化只抹平「同一个问题的两种写法」，不能把两个问题并成一个
  2. key 里必须带 kb_id / top_k / 重排开关 / 内容指纹 / 历史——
     漏一个就是串答案（A 库的答案发给 B 库、取 3 条却拿到 6 条的答案）
  3. TTL 过期后不命中；LRU 超上限时淘汰最旧的
  4. 取出来的 payload 是深拷贝：调用方改它不能污染缓存里的那份
  5. 管道：同一问题第二次不再调检索/生成/校验，且事件流仍然完整
     （step(cache) → draft → verified），否则前端会一直转圈
  6. 只缓存「校验通过」的答案；低可信/拒答不缓存（不把坏运气复制两小时）
  7. 知识库指纹一变就失效（传了新文档不能还答旧答案）
  8. use_cache=False 必须真绕过（门禁/评测要量真实成本）
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.answer_cache import (  # noqa: E402
    AnswerCache,
    cache_key,
    kb_fingerprint,
    normalize_question,
)
from src.config import Settings  # noqa: E402
from src.pipeline import VerifiedQueryPipeline  # noqa: E402


# ===========================================================================
# 1. 归一化与 key
# ===========================================================================
def test_normalize_only_collapses_formatting():
    assert normalize_question("  2024年度营收是多少？ ") == normalize_question(
        "2024年度营收是多少?"
    )
    # 全角空格 / 零宽字符 / 大小写 / 连续空白
    assert normalize_question("Revenue\u3000 Growth") == "revenue growth"
    assert normalize_question("营收\u200b是多少") == normalize_question("营收是多少")
    # 不做同义改写：两个不同的问题必须保持不同
    assert normalize_question("营收多少") != normalize_question("净利润多少")


def test_key_differs_on_every_dimension():
    base = dict(
        kb_id="kb_a",
        fingerprint="1|2|t|3",
        question="营收多少",
        top_k=5,
        use_rerank=False,
        history_sig="",
    )
    k = cache_key(**base)
    assert k == cache_key(**base), "同样的输入必须得到同样的 key"
    # 同义写法（全半角标点）应当共用同一条缓存
    assert cache_key(**{**base, "question": "营收多少？"}) == k

    for field, value in [
        ("kb_id", "kb_b"),
        ("fingerprint", "1|3|t|4"),
        ("top_k", 6),
        ("use_rerank", True),
        ("question", "净利润多少"),
        ("history_sig", "abc123"),
    ]:
        assert cache_key(**{**base, field: value}) != k, f"{field} 没进 key"


# ===========================================================================
# 2. TTL / LRU / 失效 / 隔离
# ===========================================================================
class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_ttl_expiry():
    clock = FakeClock()
    c = AnswerCache(ttl_s=60, max_entries=4, clock=clock)
    c.set("k", "kb_a", {"answer": "A"})

    assert c.get("k") is not None
    clock.advance(59)
    assert c.get("k") is not None, "TTL 内必须命中"
    clock.advance(2)
    assert c.get("k") is None, "超过 TTL 必须不命中"
    assert c.stats()["expired"] == 1


def test_lru_eviction():
    c = AnswerCache(ttl_s=600, max_entries=2)
    c.set("a", "kb", {"answer": "a"})
    c.set("b", "kb", {"answer": "b"})
    c.get("a")  # 让 a 变成最近使用
    c.set("c", "kb", {"answer": "c"})

    assert len(c) == 2
    assert c.get("b") is None, "最久未用的 b 应被淘汰"
    assert c.get("a") is not None
    assert c.get("c") is not None


def test_invalidate_is_scoped_to_kb():
    c = AnswerCache()
    c.set("a", "kb_a", {"answer": "a"})
    c.set("b", "kb_a", {"answer": "b"})
    c.set("c", "kb_b", {"answer": "c"})

    assert c.invalidate_kb("kb_a") == 2
    assert c.get("a") is None and c.get("b") is None
    assert c.get("c") is not None, "别的知识库不该被误伤"


def test_get_returns_deep_copy():
    c = AnswerCache()
    stored = {"answer": "A", "chunks": [{"text": "x"}]}
    c.set("k", "kb", stored)

    payload, _ = c.get("k")
    payload["answer"] = "被调用方改坏了"
    payload["chunks"][0]["text"] = "也改坏了"

    again, _ = c.get("k")
    assert again["answer"] == "A"
    assert again["chunks"][0]["text"] == "x"


def test_kb_fingerprint_tracks_content(tmp_path):
    docs = tmp_path / "documents"
    docs.mkdir()
    meta = {"doc_count": 1, "chunk_count": 3, "updated_at": "2026-12-09T10:00:00"}
    fp1 = kb_fingerprint(meta, docs)

    assert kb_fingerprint(dict(meta), docs) == fp1, "内容没变指纹必须稳定"

    # 重新索引同名文档：数量不变，只有 updated_at 会变
    fp2 = kb_fingerprint({**meta, "updated_at": "2026-12-09T11:00:00"}, docs)
    assert fp2 != fp1

    # 有人绕过 API 直接往目录里丢文件
    (docs / "新文档.txt").write_text("x", encoding="utf-8")
    fp3 = kb_fingerprint(meta, docs)
    assert fp3 != fp1, "目录 mtime 变化必须体现在指纹里"


# ===========================================================================
# 3. 管道：命中、不缓存坏答案、指纹失效、绕过
# ===========================================================================
CHUNKS = [
    {
        "text": "公司实现营业收入 500 亿元，同比增长 12%。",
        "source": "年报.txt",
        "score": 1.0,
        "from": "both",
        "chunk_id": "c1",
        "matched_by": ["graph", "bm25"],
        "rank": 1,
    }
]


class CountingRetriever:
    def __init__(self):
        self.calls = 0

    async def aretrieve(self, question, top_k=6, mode="naive", hl_keywords=None,
                        ll_keywords=None, use_rerank=None):
        self.calls += 1
        return {
            "chunks": list(CHUNKS),
            "meta": {
                "mode": mode,
                "top_k": top_k,
                "graph_hits": 1,
                "bm25_hits": 1,
                "reranked": False,
                "rerank_ms": 0,
                "rerank_degrade": None,
            },
        }


class CountingGenerator:
    def __init__(self, answer="公司实现营业收入 500 亿元[1]。"):
        self.calls = 0
        self.answer = answer

    async def agenerate(self, question, chunks, history=None, extra_instruction=""):
        self.calls += 1
        return {
            "answer": self.answer,
            "used_chunks": list(chunks),
            "status": "ok",
            "gen_ms": 1,
        }


class StubChecker:
    def __init__(self, passed=True, faithfulness=1.0):
        self.calls = 0
        self.passed = passed
        self.faithfulness = faithfulness
        self.threshold = 0.6

    async def acheck(self, answer, chunks, routing=None, cite_align=None):
        self.calls += 1
        return {
            "passed": self.passed,
            "faithfulness": self.faithfulness,
            "faithfulness_applicable": True,
            "is_refusal": False,
            "refusal_reason": "",
            "hallucinations": [] if self.passed else [{"claim": "编的", "reason": "无依据", "verdict": "unsupported"}],
            "verdicts": [{"claim": answer, "verdict": "supported" if self.passed else "unsupported"}],
            "method": "llm_nli",
            "details": {"check_ms": 1},
        }


def build_pipeline(*, cache=None, passed=True, faithfulness=1.0, fp=None):
    """fp 传一个可变容器：测试里改它来模拟「知识库内容变了」。"""
    retriever = CountingRetriever()
    generator = CountingGenerator()
    checker = StubChecker(passed=passed, faithfulness=faithfulness)
    holder = fp if fp is not None else ["fp-1"]
    pipe = VerifiedQueryPipeline(
        retriever=retriever,
        generator=generator,
        checker=checker,
        settings=Settings(_env_file=None, query_max_retries=0),
        max_retries=0,
        cache=cache,
        kb_id="kb_test",
        fingerprint_fn=lambda: holder[0],
    )
    return pipe, retriever, generator, checker


def test_pipeline_second_query_hits_cache():
    cache = AnswerCache(ttl_s=600)
    pipe, retriever, generator, checker = build_pipeline(cache=cache)

    events: list[dict] = []
    steps: list[dict] = []

    async def run():
        first = await pipe.aquery(
            "公司营业收入是多少？", on_step=steps.append, on_answer=events.append
        )
        second = await pipe.aquery("公司营业收入是多少?", on_step=steps.append,
                                   on_answer=events.append)
        return first, second

    first, second = asyncio.run(run())

    assert retriever.calls == 1 and generator.calls == 1 and checker.calls == 1, \
        f"第二次不该再算：{retriever.calls}/{generator.calls}/{checker.calls}"
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["answer"] == first["answer"]
    assert second["chunks"] == first["chunks"], "引用片段必须与首次一致"

    # 关键：缓存不能让耗时指标变漂亮
    assert second["query_time_ms"] == first["query_time_ms"], \
        "query_time_ms 必须保持原始计算成本"
    assert second["cache_original_query_time_ms"] == first["query_time_ms"]
    assert second["cache_served_ms"] is not None
    assert second["cache_age_ms"] >= 0
    assert second["cache_ttl_s"] == 600

    # trace 必须说明这一条不是现跑的
    assert [t["stage"] for t in second["trace"]] == ["cache"]

    # 事件流：命中时也要有 step + draft + verified，否则前端一直转圈
    cache_steps = [s for s in steps if s.get("key") == "cache"]
    assert len(cache_steps) == 1 and cache_steps[0]["status"] == "success"

    drafts = [e for e in events if e["kind"] == "draft"]
    verifieds = [e for e in events if e["kind"] == "verified"]
    assert len(drafts) == 2 and len(verifieds) == 2
    assert drafts[0]["cached"] is False
    assert drafts[1]["cached"] is True
    assert verifieds[1]["faithfulness"] == 1.0


def test_pipeline_skips_cache_for_low_confidence():
    cache = AnswerCache()
    pipe, _, generator, _ = build_pipeline(cache=cache, passed=False, faithfulness=0.3)

    async def run():
        a = await pipe.aquery("公司营业收入是多少？")
        b = await pipe.aquery("公司营业收入是多少？")
        return a, b

    a, b = asyncio.run(run())
    assert a["status"] == "low_confidence"
    assert a["cache_reason"] == "status=low_confidence", \
        "未缓存要说明原因，便于排查「为什么没缓存」"
    assert b["cached"] is False, "低可信答案不该被复用（重跑有机会翻盘）"
    assert generator.calls == 2
    assert len(cache) == 0


def test_pipeline_fingerprint_change_invalidates():
    cache = AnswerCache()
    fp = ["v1"]
    pipe, _, generator, _ = build_pipeline(cache=cache, fp=fp)

    async def run():
        a = await pipe.aquery("公司营业收入是多少？")
        b = await pipe.aquery("公司营业收入是多少？")
        fp[0] = "v2"  # 传了新文档 / 重新解析
        c = await pipe.aquery("公司营业收入是多少？")
        return a, b, c

    a, b, c = asyncio.run(run())
    assert b["cached"] is True
    assert c["cached"] is False, "知识库内容变了，旧答案必须失效"
    assert generator.calls == 2


def test_pipeline_use_cache_false_bypasses():
    cache = AnswerCache()
    pipe, _, generator, _ = build_pipeline(cache=cache)

    async def run():
        await pipe.aquery("公司营业收入是多少？")
        return await pipe.aquery("公司营业收入是多少？", use_cache=False)

    second = asyncio.run(run())
    assert second["cached"] is False
    assert second["cache_reason"] == "bypassed"
    assert generator.calls == 2


def test_pipeline_without_cache_still_works():
    """不传 cache（旧构造方式、评测路径）时行为不变，只是不缓存。"""
    pipe, _, generator, _ = build_pipeline(cache=None)

    async def run():
        return await pipe.aquery("公司营业收入是多少？")

    r = asyncio.run(run())
    assert generator.calls == 1
    assert r["cached"] is False
    assert r["cache_ttl_s"] == 0
    assert r["cache_reason"] == "disabled"


def test_sync_query_defaults_to_no_cache():
    """评测走同步入口，默认必须不碰缓存（否则报告里的耗时是假的）。"""
    cache = AnswerCache()
    pipe, _, generator, _ = build_pipeline(cache=cache)

    pipe.query("公司营业收入是多少？")
    pipe.query("公司营业收入是多少？")
    assert generator.calls == 2, "同步入口默认 use_cache=False"
    assert len(cache) == 0


# ===========================================================================
# 4. API 契约：字段必须原样透出（前端靠它显示「缓存命中」）
# ===========================================================================
def test_api_payload_exposes_cache_fields():
    from fastapi.testclient import TestClient

    from src.api import create_app
    from src.knowledge_base import KnowledgeBaseManager
    from src.multi_tenant import MultiTenantManager
    from src.security import create_access_token

    tmp = ROOT / "tests" / "_tmp_cache_api"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        kb_mgr = KnowledgeBaseManager(str(tmp))
        app = create_app(
            kb_manager=kb_mgr,
            auth_mgr=MultiTenantManager(),
            eval_platform=None,
        )
        client = TestClient(app)
        kb_id = kb_mgr.create_kb("缓存接口测试")["id"]

        class FakePipeline:
            def __init__(self):
                self.calls = 0

            async def aquery(self, question, top_k=None, use_rerank=None, use_cache=True,
                             verify_routing=None, cite_align=None):
                self.calls += 1
                return {
                    "answer": "测试答案",
                    "chunks": [],
                    "faithfulness": 0.9,
                    "faithfulness_applicable": True,
                    "grounding_method": "llm_nli",
                    "status": "ok",
                    "retries": 0,
                    "attempts": [],
                    "warning": None,
                    "query_time_ms": 1234,
                    "cached": use_cache,
                    "cache_age_ms": 5000 if use_cache else None,
                    "cache_served_ms": 3,
                    "cache_original_query_time_ms": 1234,
                    "cache_ttl_s": 7200,
                    "cache_reason": None,
                }

        fake = FakePipeline()
        kb_mgr._pipelines[kb_id] = fake
        token = create_access_token("admin", "admin")
        headers = {"Authorization": f"Bearer {token}"}

        r = client.post(
            f"/api/kb/{kb_id}/query",
            json={"question": "测试问题", "top_k": 5},
            headers=headers,
        )
        assert r.status_code == 200, r.text[:200]
        data = r.json()["data"]
        assert data["cached"] is True
        assert data["cache_served_ms"] == 3
        assert data["cache_original_query_time_ms"] == 1234
        assert data["query_time_ms"] == 1234, "原始成本必须保留"
        assert data["cache_ttl_s"] == 7200

        # use_cache=false 必须透传到管道
        r2 = client.post(
            f"/api/kb/{kb_id}/query",
            json={"question": "测试问题", "top_k": 5, "use_cache": False},
            headers=headers,
        )
        assert r2.status_code == 200
        assert r2.json()["data"]["cached"] is False

        # 缓存观测接口
        s = client.get("/api/cache/stats", headers=headers)
        assert s.status_code == 200
        assert "hit_rate" in s.json()["data"]

        c = client.post("/api/cache/clear", json={}, headers=headers)
        assert c.status_code == 200
        assert "cleared" in c.json()["data"]
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
