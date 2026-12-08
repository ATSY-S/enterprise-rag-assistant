"""
知识库元数据计数测试（不依赖 minirag / 不下载模型）

覆盖两个真实踩到的 bug：
  1. `chunk_count` 建库时写 0，上传后从不回写 → API 的索引完整度评分恒为 0
  2. `doc_count += success` → 同名文件重复上传被当成新增，计数虚高

运行：
    python tests/test_kb_metadata.py
    python -m pytest tests/test_kb_metadata.py -q
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("APP_ENV", "local")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.knowledge_base import KnowledgeBaseManager  # noqa: E402

_passed = 0
_failed = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global _passed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed.append(name)
        print(f"  FAIL  {name}  {detail}")


class FakeBm25:
    """只提供计数接口，避免拉起真实索引。"""

    def __init__(self, n: int):
        self._n = n

    @property
    def chunk_count(self) -> int:
        return self._n


class FakeEngine:
    def __init__(self, n: int):
        self.bm25 = FakeBm25(n)


def test_refresh_counts_overwrites_not_accumulates():
    print("\n[1] doc_count 以磁盘实际文件数为准（重复上传不加倍）")
    with tempfile.TemporaryDirectory() as td:
        docs = Path(td) / "documents"
        docs.mkdir()
        for i in range(3):
            (docs / f"d{i}.md").write_text("x", encoding="utf-8")

        meta = {"doc_count": 9, "chunk_count": 0}
        # 模拟"同一份文档传了 3 次"：旧实现会 doc_count 9+3=12，现在应等于 3
        KnowledgeBaseManager._refresh_counts(meta, FakeEngine(39), docs)

        check("doc_count = 磁盘文件数 3", meta["doc_count"] == 3, f"实际 {meta['doc_count']}")
        check("chunk_count = BM25 实际片段数 39", meta["chunk_count"] == 39,
              f"实际 {meta['chunk_count']}")


def test_refresh_counts_survives_engine_error():
    print("\n[2] 取 chunk 数失败时不能抛异常，保留旧值")
    with tempfile.TemporaryDirectory() as td:
        docs = Path(td) / "documents"
        docs.mkdir()
        meta = {"doc_count": 0, "chunk_count": 7}

        class Boom:
            @property
            def chunk_count(self):
                raise RuntimeError("索引文件损坏")

        class BoomEngine:
            bm25 = Boom()

        KnowledgeBaseManager._refresh_counts(meta, BoomEngine(), docs)
        check("异常被吞掉，chunk_count 保留 7", meta["chunk_count"] == 7,
              f"实际 {meta['chunk_count']}")


def test_refresh_counts_missing_dir():
    print("\n[3] documents 目录不存在时不崩、不写负数")
    with tempfile.TemporaryDirectory() as td:
        meta = {"doc_count": 5, "chunk_count": 0}
        KnowledgeBaseManager._refresh_counts(meta, FakeEngine(0), Path(td) / "nope")
        check("doc_count 保留旧值（无目录可数）", meta["doc_count"] == 5,
              f"实际 {meta['doc_count']}")


def test_real_kb_metadata_self_heals():
    print("\n[4] 真实库：拿到 engine 后 chunk_count 不再是 0")
    kb_root = ROOT / "kb_data"
    if not (kb_root / "kb_metadata.json").exists():
        print("  SKIP  本地没有 kb_data，跳过（跑过 run_real_eval.py 才会生成）")
        return
    kb = KnowledgeBaseManager(str(kb_root))
    kbs = kb.list_kbs()
    if not kbs:
        print("  SKIP  知识库列表为空")
        return
    kb_id = kbs[0]["id"]
    engine = kb.get_engine(kb_id)
    real = engine.bm25.chunk_count
    meta = kb.get_kb(kb_id)
    check("chunk_count 与 BM25 实际片段数一致",
          meta["chunk_count"] == real,
          f"meta={meta['chunk_count']} bm25={real}")
    check("chunk_count > 0", real > 0, f"实际 {real}")


if __name__ == "__main__":
    test_refresh_counts_overwrites_not_accumulates()
    test_refresh_counts_survives_engine_error()
    test_refresh_counts_missing_dir()
    test_real_kb_metadata_self_heals()

    print(f"\n{'=' * 50}")
    print(f"通过 {_passed}，失败 {len(_failed)}")
    if _failed:
        for f in _failed:
            print("  -", f)
        raise SystemExit(1)
    print("全部通过")
