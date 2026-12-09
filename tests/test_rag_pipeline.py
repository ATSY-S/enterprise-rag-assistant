"""
阶段 2：RAG 核心重构 —— 回归测试（不依赖 minirag / 真实 LLM / 网络）

运行：
    python tests/test_rag_pipeline.py

覆盖的核心不变量（每一条都对应原实现的一个真实缺陷）：
  1. 切片是可复现的（同一文档 → 同一批 chunk_id）
  2. BM25 索引落盘，重启后仍可用；重复索引同一文档不产生重复片段
  3. RRF 能把同一段话的两路召回合并成一条（from == both）
  4. 重排关闭 / 加载失败都必须自动降级，不能抛异常
  5. 「真重检索」：重试时关键词、检索模式、top_k、生成上下文都必须真的变了
  6. 「同一上下文」：校验用的片段 === 生成用的片段
  7. 语义矛盾（营收 vs 净利润）能被 LLM NLI 识别；规则兜底必须标注 method
  8. API 层确实 await 了异步管道（不再阻塞事件循环）
"""
import asyncio
import json
import os
import shutil
import sys
import types
from pathlib import Path

os.environ["APP_ENV"] = "local"
os.environ["CORS_ORIGINS"] = "http://localhost:5173"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# Mock RAG 重依赖
# ---------------------------------------------------------------------------
def _mock(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


class _DummyRAG:
    def insert(self, *a, **k):
        pass

    def query(self, *a, **k):
        return ""

    async def aquery(self, *a, **k):
        return ""


_mock(
    "minirag",
    MiniRAG=_DummyRAG,
    QueryParam=lambda **k: types.SimpleNamespace(**k),
)
_mock("minirag.utils", EmbeddingFunc=lambda **k: None, safe_unicode_decode=lambda x: x)
_mock("minirag.llm")
_mock("minirag.llm.hf", hf_embed=lambda *a, **k: None)
_mock(
    "transformers",
    AutoModel=types.SimpleNamespace(from_pretrained=lambda *a, **k: None),
    AutoTokenizer=types.SimpleNamespace(from_pretrained=lambda *a, **k: None),
)
_mock("nest_asyncio", apply=lambda: None)

# ---------------------------------------------------------------------------
from src.rag.chunking import TextChunker, tokenize  # noqa: E402
from src.rag.bm25_store import Bm25Store  # noqa: E402
from src.rag.fusion import rrf_fuse  # noqa: E402
from src.rag.rerank import NoopReranker, get_reranker, reset_reranker_cache  # noqa: E402
from src.rag.hybrid import HybridRetriever  # noqa: E402
from src.generation import AnswerGenerator  # noqa: E402
from src.grounding import GroundingChecker  # noqa: E402
from src.pipeline import VerifiedQueryPipeline  # noqa: E402
from src.config import Settings  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        FAIL.append((name, detail))
        print(f"  [FAIL] {name}  {detail}")


TMP = ROOT / "tests" / "_tmp_rag"


def fresh_tmp(name):
    p = TMP / name
    if p.exists():
        shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True, exist_ok=True)
    return p


# ===========================================================================
# 1. 切片
# ===========================================================================
def test_chunking():
    print("\n[1] 切片：确定性 / 覆盖 / 去重")
    text = (
        "2024 年度报告。公司实现营业收入 500 亿元，同比增长 12%。\n\n"
        "净利润为 80 亿元，毛利率 35%。\n\n"
        "研发投入 42 亿元，占营收 8.4%，研发人员 3200 人。\n\n"
        "海外市场收入占比 18%，主要来自东南亚与欧洲。"
    )
    chunker = TextChunker(chunk_size=70, overlap=15)
    a = chunker.split(text, source="年报.txt")
    b = chunker.split(text, source="年报.txt")

    check("切片数量 > 1", len(a) > 1, f"实际 {len(a)}")
    check(
        "同一文档两次切片 chunk_id 完全一致（可复现）",
        [c.chunk_id for c in a] == [c.chunk_id for c in b],
    )
    check("chunk_id 无重复", len({c.chunk_id for c in a}) == len(a))

    # 每个原始句子都应至少出现在一个片段里（不能被切丢）
    sentences = [s for s in text.split("。") if s.strip()]
    joined = "".join(c.text for c in a).replace("\n", "")
    missing = [s for s in sentences if s.strip() not in joined]
    check("原文句子未被切丢", not missing, f"缺失 {missing[:2]}")
    check("超长片段不超过上限", all(len(c.text) <= 70 + 30 for c in a))

    toks = tokenize("营业收入同比增长")
    check("分词非空且非逐字", len(toks) >= 2, f"tokens={toks}")


# ===========================================================================
# 2. BM25 持久化
# ===========================================================================
def test_bm25_persistence():
    print("\n[2] BM25：持久化 / 幂等 / 删除")
    d = fresh_tmp("bm25")
    text = "公司实现营业收入 500 亿元。净利润 80 亿元。研发投入 42 亿元。"

    s1 = Bm25Store(d)
    n1 = s1.add_document("年报.txt", text)
    check("首次索引产出片段", n1 > 0, f"n={n1}")

    hits = s1.search("营业收入", top_k=3)
    check("关键词能召回", len(hits) > 0)
    check("召回来自正确文档", hits and hits[0]["source"] == "年报.txt")
    check("召回带 chunk_id", bool(hits and hits[0].get("chunk_id")))

    cnt_before = s1.chunk_count
    s1.add_document("年报.txt", text)
    check("重复索引同一文档不产生重复片段", s1.chunk_count == cnt_before,
          f"{cnt_before} -> {s1.chunk_count}")

    # 关键：新实例读同一目录 —— 模拟进程重启
    s2 = Bm25Store(d)
    check("重启后片段数一致（落盘生效）", s2.chunk_count == cnt_before,
          f"{cnt_before} vs {s2.chunk_count}")
    check("重启后仍能检索", len(s2.search("净利润", top_k=3)) > 0)

    s2.remove_document("年报.txt")
    check("删除文档后不再召回", len(s2.search("营业收入", top_k=3)) == 0)


# ===========================================================================
# 3. RRF
# ===========================================================================
def test_fusion():
    print("\n[3] RRF 融合")
    same = "公司实现营业收入 500 亿元"
    a = [{"text": same, "source": "年报.txt", "score": 0.9}]
    b = [{"text": same + "。", "source": "年报.txt", "score": 7.2}]

    fused = rrf_fuse([("graph", a, 0.6), ("bm25", b, 0.4)], top_k=3)
    check("同一段话两路命中合并为一条", len(fused) == 1, f"len={len(fused)}")
    check("标记为 both", fused and fused[0]["from"] == "both")
    check("记录两路来源", fused and len(fused[0]["matched_by"]) == 2)
    check("归一分数为 1.0", fused and fused[0]["score"] == 1.0)

    a2 = [{"text": "AAA 内容一", "score": 1}, {"text": "BBB 内容二", "score": 0.5}]
    fused2 = rrf_fuse([("graph", a2, 1.0)], top_k=5)
    check("单路结果按名次排序", [f["text"] for f in fused2] == ["AAA 内容一", "BBB 内容二"])
    check("名次字段连续", [f["rank"] for f in fused2] == [1, 2])


# ===========================================================================
# 4. 重排降级
# ===========================================================================
def test_rerank_degradation():
    print("\n[4] 重排：关闭 / 加载失败必须降级")
    reset_reranker_cache()
    r1 = get_reranker(False, "BAAI/bge-reranker-base")
    check("关闭时返回 Noop", isinstance(r1, NoopReranker))
    check("Noop 不改变顺序",
          [x["text"] for x in r1.rerank("q", [{"text": "a"}, {"text": "b"}], 2)] == ["a", "b"])

    r2 = get_reranker(True, "不存在的组织/不存在的模型-xyz")
    check("模型加载失败不抛异常", isinstance(r2, NoopReranker), f"got {type(r2)}")
    check("降级原因被记录", r2.reason.startswith("load_failed"), r2.reason)
    reset_reranker_cache()


# ===========================================================================
# 5+6. 真重检索 & 同一上下文
# ===========================================================================
class ScriptedEngine:
    """按检索模式返回不同上下文，用来观察重检索到底有没有换材料。"""

    def __init__(self):
        self.calls = []

    async def aretrieve(self, question, top_k=10, mode="naive",
                        hl_keywords=None, ll_keywords=None):
        self.calls.append(
            {"q": question, "mode": mode, "top_k": top_k,
             "hl": hl_keywords, "ll": ll_keywords}
        )
        if mode == "naive":
            # 第一次召回（naive 首档）：只有泛泛的摘要，没有具体数字
            return [{"text": "公司年报摘要：本年度整体经营业绩保持稳定。", "source": "年报.txt"}]
        # 重试切到 light：召回具体数据
        return [{"text": "公司实现营业收入 500 亿元，同比增长 12%。", "source": "年报.txt"}]

    def retrieve(self, question, top_k=10, mode="naive", hl_keywords=None, ll_keywords=None):
        return asyncio.run(
            self.aretrieve(question, top_k, mode, hl_keywords, ll_keywords)
        )


def _extract_after(text: str, marker: str, end: str) -> str:
    """
    取出 marker 之后、end 之前的块。

    用 rfind 而不是 find：提示词里说明性文字也会提到 marker
    （例如"请逐条判断【断言】是否被【资料】支持"），必须取最后一次出现的那处。
    """
    i = text.rfind(marker)
    if i < 0:
        return ""
    j = text.find(end, i + len(marker))
    return text[i + len(marker): j if j > 0 else None].strip()


class Recorder:
    """假 LLM：同时扮演 生成 / NLI 校验 / 关键词改写，并记录每次看到的上下文。"""

    def __init__(self):
        self.gen_contexts = []
        self.nli_contexts = []
        self.refines = 0

    async def __call__(self, messages, **kwargs):
        user = messages[-1]["content"]

        # --- 关键词改写 ---
        if "设计第二次检索线索" in user:
            self.refines += 1
            return json.dumps(
                {"keywords": ["营业收入", "500亿"], "instruction": "只引用资料原文数字"},
                ensure_ascii=False,
            )

        # --- NLI 校验 ---
        if "事实核查员" in user:
            ctx = _extract_after(user, "【资料】", "【断言】")
            self.nli_contexts.append(ctx)

            verdicts = []
            for line in _extract_after(user, "【断言】", "判定标准").splitlines():
                line = line.strip()
                if not line or "." not in line.split(" ")[0]:
                    continue
                idx = line.split(".")[0]
                claim = line.split(".", 1)[1].strip() if "." in line else ""
                if not idx.isdigit():
                    continue
                nums = [n for n in __import__("re").findall(r"\d+(?:\.\d+)?", claim)]
                ok = all(n in ctx for n in nums) if nums else (claim[:6] in ctx)
                verdicts.append(
                    {"i": int(idx), "v": "supported" if ok else "unsupported",
                     "cite": 1 if ok else None, "why": "数字比对"}
                )
            return json.dumps({"verdicts": verdicts}, ensure_ascii=False)

        # --- 生成 ---
        ctx = _extract_after(user, "【参考资料】", "【问题】")
        self.gen_contexts.append(ctx)
        if "500" in ctx:
            return "公司实现营业收入 500 亿元[1]。"
        return "公司实现营业收入 800 亿元[1]。"


def test_true_re_retrieval():
    print("\n[5] 真重检索：重试时上下文必须真的变化")
    print("[6] 同一上下文：校验 === 生成")

    settings = Settings(_env_file=None, query_max_retries=1)
    engine = ScriptedEngine()
    bm25 = Bm25Store(fresh_tmp("empty_bm25"))  # 空语料，隔离关键词路
    retriever = HybridRetriever(engine, bm25, settings=settings,
                                reranker=NoopReranker("test"))
    rec = Recorder()
    gen = AnswerGenerator(rec)
    checker = GroundingChecker(threshold=0.6, llm_call=rec, use_llm=True)
    pipe = VerifiedQueryPipeline(retriever, gen, checker, llm_call=rec,
                                 settings=settings, max_retries=1)

    result = asyncio.run(pipe.aquery("公司营业收入是多少？"))

    check("第一次确实失败并触发重试", result["retries"] == 1, f"retries={result['retries']}")
    check("最终通过校验", result["status"] == "ok", result.get("status"))
    check("最终 faithfulness == 1.0", result["faithfulness"] == 1.0,
          f"faithfulness={result['faithfulness']}")

    c0, c1 = engine.calls[0], engine.calls[1]
    check("重试改变了检索模式", c0["mode"] == "naive" and c1["mode"] == "light",
          f"{c0['mode']} -> {c1['mode']}")
    check("重试扩大了 top_k", c1["top_k"] > c0["top_k"],
          f"{c0['top_k']} -> {c1['top_k']}")
    check("重试注入了新关键词", bool(c1["hl"]) and c1["hl"] != c0["hl"],
          f"{c0['hl']} -> {c1['hl']}")
    # naive 通道不读 hl/ll_keywords，关键词必须拼进查询串才真的改变向量召回
    check("重试改写了检索查询串",
          bool(c1["q"]) and c1["q"] != c0["q"] and c0["q"] in c1["q"],
          f"{c0['q']} -> {c1['q']}")
    check("重试触发了一次关键词改写", rec.refines == 1, f"refines={rec.refines}")

    check("两次生成的上下文不同（不再重复问同一个问题）",
          len(rec.gen_contexts) == 2 and rec.gen_contexts[0] != rec.gen_contexts[1],
          f"{rec.gen_contexts}")

    check("校验用的上下文 === 生成用的上下文（第1次）",
          rec.gen_contexts[0] == rec.nli_contexts[0])
    check("校验用的上下文 === 生成用的上下文（第2次）",
          rec.gen_contexts[1] == rec.nli_contexts[1])

    check("最终答案来自新上下文", "500" in result["answer"], result["answer"])
    check("返回结构含 grounding_method", result.get("grounding_method") == "llm_nli",
          result.get("grounding_method"))
    check("返回 attempts 记录每次尝试", len(result.get("attempts", [])) == 2)


# ===========================================================================
# 7. 语义矛盾 vs 规则兜底
# ===========================================================================
def test_grounding_semantics():
    print("\n[7] 校验：语义矛盾识别 / 规则兜底标注")

    async def contradict_llm(messages, **kwargs):
        # 模拟 NLI 正确识别"指标搞混"
        return json.dumps(
            {
                "verdicts": [
                    {"i": 1, "v": "contradicted", "cite": None,
                     "why": "资料只提到净利润 500 亿，未提营收"}
                ]
            },
            ensure_ascii=False,
        )

    chunks = [{"text": "公司净利润 500 亿元。", "source": "年报.txt"}]
    checker = GroundingChecker(threshold=0.6, llm_call=contradict_llm, use_llm=True)
    r = asyncio.run(checker.acheck("公司营业收入 500 亿元。", chunks))

    check("指标错配被判为 contradicted",
          r["verdicts"] and r["verdicts"][0]["verdict"] == "contradicted")
    check("faithfulness 归零", r["faithfulness"] == 0.0)
    check("未通过阈值", r["passed"] is False)
    check("进入 hallucination 列表", len(r["hallucinations"]) == 1)
    check("method 标记为 llm_nli", r["method"] == "llm_nli")

    # 规则兜底：无 LLM 时必须明确标注，不能假装是 NLI
    rule = GroundingChecker(threshold=0.6, llm_call=None, use_llm=False)
    r2 = asyncio.run(
        rule.acheck("公司实现营业收入 500 亿元。", [{"text": "公司净利润 80 亿元。"}])
    )
    check("无 LLM 时 method=rule_fallback", r2["method"] == "rule_fallback", r2["method"])
    check("兜底结果附带能力声明", "note" in r2["details"])
    check("数字无依据被判不支持", r2["faithfulness"] < 1.0, f"{r2['faithfulness']}")

    # 拒答识别
    r3 = asyncio.run(rule.acheck("资料中未找到相关信息。", chunks))
    check("拒答被识别", r3["is_refusal"] is True)
    # 拒答没有做出任何断言 → 不适用，而不是 0 分（ADR-024）。
    # 若记 0，「宁可拒答也不编」的正确行为会被指标当成最差答案。
    check("拒答不打分（None 而非 0）", r3["faithfulness"] is None,
          f"faithfulness={r3['faithfulness']}")
    check("拒答标记为不适用", r3["faithfulness_applicable"] is False)
    check("拒答不算通过", r3["passed"] is False)


# ===========================================================================
# 8. API 接线：确实 await 了异步管道
# ===========================================================================
def test_api_async_wiring():
    print("\n[8] API：await 异步管道")
    from fastapi.testclient import TestClient

    from src.api import create_app
    from src.knowledge_base import KnowledgeBaseManager
    from src.multi_tenant import MultiTenantManager
    from src.security import create_access_token

    kb_mgr = KnowledgeBaseManager(str(fresh_tmp("api_kb")))
    auth_mgr = MultiTenantManager()
    app = create_app(kb_manager=kb_mgr, auth_mgr=auth_mgr, eval_platform=None)
    client = TestClient(app)

    created = kb_mgr.create_kb("测试库")
    kb_id = created["id"]

    class FakePipeline:
        # use_cache 与真实管道对齐：/query 现在会把它透传下来，
        # 桩函数少一个参数就会 TypeError——这类「契约漂移」只在接线测试里暴露
        async def aquery(self, question, top_k=None, use_rerank=None, use_cache=True,
                         verify_routing=None, cite_align=None):
            return {
                "answer": "测试答案",
                "chunks": [{"text": "片段", "source": "a.txt", "score": 1.0,
                            "from": "both", "matched_by": ["graph", "bm25"]}],
                "faithfulness": 0.9,
                "faithfulness_applicable": True,
                "grounding_method": "llm_nli",
                "status": "ok",
                "retries": 1,
                "attempts": [{"attempt": 0}],
                "warning": None,
                "query_time_ms": 12,
            }

    kb_mgr._pipelines[kb_id] = FakePipeline()

    token = create_access_token("admin", "admin")
    resp = client.post(
        f"/api/kb/{kb_id}/query",
        json={"question": "测试问题", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    check("查询接口 200", resp.status_code == 200, resp.text[:200])
    data = resp.json().get("data", {}) if resp.status_code == 200 else {}
    check("返回 grounding_method", data.get("grounding_method") == "llm_nli")
    check("返回 status", data.get("status") == "ok")
    check("返回 attempts", len(data.get("attempts", [])) == 1)
    check("chunks 带 matched_by", bool(data.get("chunks", [{}])[0].get("matched_by")))


# ===========================================================================
def main():
    print("=" * 66)
    print("阶段 2 · RAG 核心重构回归测试")
    print("=" * 66)

    test_chunking()
    test_bm25_persistence()
    test_fusion()
    test_rerank_degradation()
    test_true_re_retrieval()
    test_grounding_semantics()
    test_api_async_wiring()

    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)

    print("\n" + "=" * 66)
    print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
    if FAIL:
        for name, detail in FAIL:
            print(f"  FAILED: {name} {detail}")
        sys.exit(1)
    print("全部通过")
    print("=" * 66)


if __name__ == "__main__":
    main()
