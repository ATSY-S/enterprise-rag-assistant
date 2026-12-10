"""
============================================================================
知识库管理模块：知识库 CRUD + 文档生命周期管理
============================================================================

提供知识库的创建、查询、更新、删除操作，以及文档的上传、索引、删除。

这是"产品功能"的核心——MiniRAG 只管底层检索，没有管理界面。
这个模块提供管理接口，前端 Vue 3 管理后台调这里。
============================================================================
"""

import os
import shutil
import threading
from typing import List, Dict, Any, Optional
from pathlib import Path
from datetime import datetime
import json

from .engine import RAGEngine, EngineConfig, create_engine
from .answer_cache import AnswerCache, kb_fingerprint


# ============================================================================
# 查询管道装配（唯一入口）
# ============================================================================

def build_pipeline(
    engine: RAGEngine,
    settings: Any,
    *,
    llm_call: Any = None,
    cache: Any = None,
    kb_id: str | None = None,
    fingerprint_fn: Any = None,
):
    """
    按**生产口径**组装一条查询管道。

    为什么要有这个函数：评测脚本此前自己 new 了一遍 retriever/generator/checker，
    于是新增的校验开关（分流、引用对齐、实体比对）配在 settings 里却进不了评测——
    评测量的是三版之前的策略，报告却写着"当前系统"。装配只留一处，
    加开关就自动同时生效于线上和评测。

    llm_call 可替换（评测要计数），其余参数一律从 settings 取。
    """
    from .entity_align import DEFAULT_ALIAS_GROUPS, build_alias_map, load_alias_file
    from .generation import AnswerGenerator
    from .grounding import GroundingChecker
    from .pipeline import VerifiedQueryPipeline
    from .rag.hybrid import HybridRetriever

    llm = llm_call or engine.acall_llm

    # 别名表是业务知识：内置的只覆盖样例语料，换语料用 ENTITY_ALIAS_FILE 覆盖。
    # 别名只做放宽（任一写法出现即算命中），所以配置写错也不会把正确断言判死
    alias_groups = list(DEFAULT_ALIAS_GROUPS) + load_alias_file(
        getattr(settings, "verify_entity_alias_file", "") or ""
    )

    retriever = HybridRetriever(engine, engine.bm25, settings=settings)
    generator = AnswerGenerator(llm, max_context_chars=6000)
    checker = GroundingChecker(
        threshold=settings.grounding_threshold,
        llm_call=llm,
        use_llm=settings.grounding_use_llm,
        max_claims=settings.grounding_max_claims,
        routing_enabled=settings.verify_routing_enabled,
        min_coverage=settings.verify_router_min_coverage,
        cite_align_enabled=settings.verify_cite_align_enabled,
        cite_min_coverage=settings.verify_cite_align_min_coverage,
        entity_check_enabled=settings.verify_entity_align_enabled,
        entity_map=build_alias_map(alias_groups),
    )
    return VerifiedQueryPipeline(
        retriever=retriever,
        generator=generator,
        checker=checker,
        llm_call=llm,
        settings=settings,
        cache=cache,
        kb_id=kb_id,
        # 传函数而不是传值：指纹必须在**每次查询时**现取，
        # 建管道时取一次的话，之后传了文档也还是老指纹，缓存永远不会失效。
        fingerprint_fn=fingerprint_fn,
    )


# ============================================================================
# 知识库元数据管理
# ============================================================================

class KnowledgeBaseManager:
    """
    知识库管理器

    管理多个知识库实例，每个知识库有独立的：
      - 文档集（存储在 kb_dir/documents/ 下）
      - 索引（MiniRAG 图索引）
      - 切片策略配置
      - 使用统计
    """

    def __init__(self, data_root: str = "./kb_data"):
        """
        参数:
            data_root: 所有知识库数据的根目录
        """
        self.data_root = Path(data_root)
        self.data_root.mkdir(parents=True, exist_ok=True)

        # 元数据文件
        self._meta_file = self.data_root / "kb_metadata.json"
        self._engines: Dict[str, RAGEngine] = {}
        self._metas: Dict[str, Dict] = self._load_metadata()

        # 查询管道缓存（BM25 在 engine 内，管道本身很轻）
        self._pipelines: Dict[str, Any] = {}
        # 元数据读写锁：并发上传/删除时裸写 JSON 会损坏文件
        self._meta_lock = threading.RLock()

        # 答案缓存：跨知识库共用一个容器，key 里带 kb_id 做隔离。
        # 共用而不是每库一个，是为了让条目上限真的成为「总内存上限」——
        # 每库一个 256 条，10 个库就是 2560 条，内存估算立刻失真。
        from .config import get_settings

        _s = get_settings()
        self._answer_cache = AnswerCache(
            ttl_s=_s.answer_cache_ttl_s,
            max_entries=_s.answer_cache_max_entries,
        )
        self._answer_cache_enabled = bool(_s.answer_cache_enabled)

    def _get_kb_dir(self, kb_id: str) -> Path:
        """获取知识库的数据目录"""
        return self.data_root / kb_id

    # ==================== 知识库 CRUD ====================

    def create_kb(
        self,
        name: str,
        description: str = "",
        chunk_size: Optional[int] = None,
        chunk_overlap: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        创建新知识库

        切片参数单位是 token，会真正传给 MiniRAG 构造函数。
        留空则使用全局配置（CHUNK_TOKEN_SIZE / CHUNK_OVERLAP_TOKEN_SIZE）。
        """
        import uuid

        from .config import get_settings

        settings = get_settings()
        chunk_size = chunk_size if chunk_size is not None else settings.chunk_token_size
        chunk_overlap = (
            chunk_overlap
            if chunk_overlap is not None
            else settings.chunk_overlap_token_size
        )
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap 必须小于 chunk_size，否则切片会无法前进")

        kb_id = f"kb_{uuid.uuid4().hex[:8]}"
        kb_dir = self.data_root / kb_id
        kb_dir.mkdir(parents=True, exist_ok=True)

        # 创建文档子目录（存放上传的原始文档）
        docs_dir = kb_dir / "documents"
        docs_dir.mkdir(exist_ok=True)

        # 初始化引擎（MiniRAG 工作目录）
        config = EngineConfig(
            working_dir=str(kb_dir / "index"),
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        engine = RAGEngine(config)
        self._engines[kb_id] = engine

        # 记录元数据
        meta = {
            "id": kb_id,
            "name": name,
            "description": description,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "doc_count": 0,
            "chunk_count": 0,
            "query_count": 0,
        }
        self._metas[kb_id] = meta
        self._save_metadata()

        return {"id": kb_id, "name": name, "status": "created"}

    def list_kbs(self) -> List[Dict[str, Any]]:
        """列出所有知识库"""
        return [
            {
                "id": m["id"],
                "name": m["name"],
                "description": m["description"],
                "doc_count": m["doc_count"],
                "chunk_count": m["chunk_count"],
                "query_count": m["query_count"],
                "created_at": m["created_at"],
            }
            for m in self._metas.values()
        ]

    def get_kb(self, kb_id: str) -> Optional[Dict[str, Any]]:
        """获取单个知识库详情"""
        meta = self._metas.get(kb_id)
        if not meta:
            return None

        engine = self._engines.get(kb_id)
        stats = engine.get_stats() if engine else {}

        return {**meta, **stats}

    def delete_kb(self, kb_id: str) -> bool:
        """删除知识库（包括索引数据和文档）"""
        if kb_id not in self._metas:
            return False

        # 清除引擎
        engine = self._engines.pop(kb_id, None)
        if engine:
            engine.clear()

        # 清除管道缓存（否则会持有已删库的引擎引用）
        self._pipelines.pop(kb_id, None)

        # 清答案缓存（否则同 id 的答案残留在内存里，直到 TTL 才走）
        self._answer_cache.invalidate_kb(kb_id)

        # 删除元数据
        self._metas.pop(kb_id, None)
        self._save_metadata()

        # 删除文件
        kb_dir = self.data_root / kb_id
        if kb_dir.exists():
            shutil.rmtree(kb_dir)

        return True

    # ==================== 文档管理 ====================

    def upload_documents(self, kb_id: str, file_paths: List[str]) -> Dict[str, Any]:
        """
        上传文档到指定知识库并触发索引

        流程：
          1. 复制文件到 kb_dir/documents/
          2. 调 engine.index_file() 逐文件建索引
          3. 更新元数据

        参数:
            kb_id: 知识库 ID
            file_paths: 文档路径列表

        返回:
            {"success": 3, "failed": 1, "errors": [...]}
        """
        if kb_id not in self._metas:
            return {"success": 0, "failed": len(file_paths), "errors": ["知识库不存在"]}

        engine = self._engines.get(kb_id)
        if not engine:
            engine = self._init_engine_from_meta(kb_id)
            self._engines[kb_id] = engine

        kb_dir = self.data_root / kb_id
        docs_dir = kb_dir / "documents"
        docs_dir.mkdir(exist_ok=True)

        success = 0
        errors = []
        for src_path in file_paths:
            src = Path(src_path)
            if not src.exists():
                errors.append(f"文件不存在: {src_path}")
                continue

            # 复制到知识库文档目录
            dst = docs_dir / src.name
            try:
                shutil.copy2(src, dst)
            except Exception as e:
                errors.append(f"复制失败 {src.name}: {e}")
                continue

            # 索引
            result = engine.index_file(str(dst))
            if result.get("success"):
                success += 1
            else:
                errors.append(f"索引失败 {src.name}: {result.get('error')}")

        # 更新元数据
        meta = self._metas[kb_id]
        self._refresh_counts(meta, engine, docs_dir)
        meta["updated_at"] = datetime.now().isoformat()
        self._save_metadata()

        return {
            "success": success,
            "failed": len(file_paths) - success,
            "errors": errors,
        }

    def list_documents(self, kb_id: str) -> List[Dict[str, Any]]:
        """列出知识库中的所有文档"""
        kb_dir = self.data_root / kb_id
        docs_dir = kb_dir / "documents"

        if not docs_dir.exists():
            return []

        docs = []
        for file_path in sorted(docs_dir.iterdir()):
            if file_path.is_file():
                docs.append({
                    "name": file_path.name,
                    "size_kb": round(file_path.stat().st_size / 1024, 1),
                    "modified": datetime.fromtimestamp(
                        file_path.stat().st_mtime
                    ).isoformat(),
                })
        return docs

    def delete_document(self, kb_id: str, doc_name: str) -> bool:
        """
        从知识库中删除指定文档

        注意：MiniRAG 不支持单文档索引删除。v1 做法：删除文件，
        标记需要重建索引。重建策略在 v2 实现。
        """
        kb_dir = self.data_root / kb_id
        docs_dir = kb_dir / "documents"
        doc_path = docs_dir / doc_name

        if not doc_path.exists():
            # 也检查下老路径兼容
            doc_path = kb_dir / doc_name
            if not doc_path.exists():
                return False

        doc_path.unlink()

        # 同步移除 BM25 索引（否则被删文档仍会被关键词检索命中）
        engine = self._engines.get(kb_id)
        if engine is not None:
            try:
                engine.remove_document(doc_name)
            except Exception:
                pass

        meta = self._metas.get(kb_id)
        if meta:
            meta["updated_at"] = datetime.now().isoformat()
            self._save_metadata()

        # 计数按磁盘与索引的真实值重算，而不是「减 1」：
        # 中间可能还有重复上传覆盖、索引失败等情况，减 1 会越走越偏
        self.refresh_counts(kb_id)

        return True

    # ==================== 查询统计 ====================

    def record_query(self, kb_id: str) -> None:
        """记录一次查询（用于使用统计）"""
        meta = self._metas.get(kb_id)
        if meta:
            meta["query_count"] = meta.get("query_count", 0) + 1
            # 不立即保存，避免频繁 IO；每 10 次查询保存一次
            if meta["query_count"] % 10 == 0:
                self._save_metadata()

    def get_usage_stats(self, kb_id: str) -> Dict[str, Any]:
        """获取知识库使用统计"""
        meta = self._metas.get(kb_id)
        if not meta:
            return {}

        return {
            "query_count": meta.get("query_count", 0),
            "doc_count": meta.get("doc_count", 0),
            "chunk_count": meta.get("chunk_count", 0),
            "created_at": meta.get("created_at"),
            "updated_at": meta.get("updated_at"),
            # 未命中率（需要 LLM 标注，v2 实现）
            "miss_rate": None,
        }

    # ==================== 引擎访问 ====================

    def get_engine(self, kb_id: str) -> Optional[RAGEngine]:
        """获取知识库对应的引擎实例"""
        if kb_id not in self._metas:
            return None

        engine = self._engines.get(kb_id)
        if not engine:
            engine = self._init_engine_from_meta(kb_id)
            self._engines[kb_id] = engine
            # 引擎刚建好，顺手把历史库里错误的 doc/chunk 计数修正一次
            # （只在这一刻做，后续读走内存，不引入额外开销）
            self._refresh_counts(
                self._metas[kb_id], engine, self.data_root / kb_id / "documents"
            )
            self._save_metadata()
        return engine

    def refresh_counts(self, kb_id: str) -> Dict[str, int]:
        """
        把 doc_count / chunk_count 校准到真实值并落盘。

        为什么需要公开方法：`upload-file` 走的是 `engine.index_file()` 单文件路径，
        不经过 `upload_documents()`，于是上传成功但元数据计数不变——
        前端「已加入知识库」是真的，列表里却还是 0，这种不一致比报错更难查。
        """
        meta = self._metas.get(kb_id)
        empty = {"doc_count": 0, "chunk_count": 0}
        if not meta:
            return empty
        engine = self.get_engine(kb_id)
        if engine is None:
            return empty
        self._refresh_counts(meta, engine, self.data_root / kb_id / "documents")
        meta["updated_at"] = datetime.now().isoformat()
        self._save_metadata()
        # 内容变了 → 该库的旧答案一律作废。
        # 收口在这里而不是每个上传/删除接口里：所有写入路径最后都会走到
        # refresh_counts（upload-file / upload_documents / delete_document），
        # 在每个 handler 里各调一次，漏一个就是「传了新文档还答旧答案」。
        # 注意指纹里也含 updated_at，即使这里漏调，下次指纹比对也不会命中；
        # 显式失效多做一层，是为了同时把内存回收掉。
        self._answer_cache.invalidate_kb(kb_id)
        return {
            "doc_count": int(meta.get("doc_count", 0)),
            "chunk_count": int(meta.get("chunk_count", 0)),
        }

    # ==================== 答案缓存 ====================

    @property
    def answer_cache(self) -> AnswerCache:
        return self._answer_cache

    def cache_fingerprint(self, kb_id: str) -> str:
        """当前内容指纹。变了就代表该库的旧答案不能再复用。"""
        return kb_fingerprint(
            self._metas.get(kb_id), self.data_root / kb_id / "documents"
        )

    def cache_stats(self) -> Dict[str, Any]:
        stats = self._answer_cache.stats()
        stats["enabled"] = self._answer_cache_enabled
        return stats

    def clear_answer_cache(self, kb_id: Optional[str] = None) -> int:
        """人工清空（运维 / 门禁脚本要确定性的起点）。"""
        if kb_id:
            return self._answer_cache.invalidate_kb(kb_id)
        return self._answer_cache.clear()

    def get_query_pipeline(self, kb_id: str):
        """
        获取带校验的查询管道（按 kb 缓存）

        为什么必须缓存：
          原实现每次查询都新建 HybridSearch 并 build_from_documents()，
          等于每次请求都把整个语料重新切一遍、重新 build 一次 BM25。
          语料稍大就是 O(n) 的纯浪费，并发下直接把 CPU 吃满。

          现在 BM25 由 engine 持有（磁盘持久化 + 内存缓存 + 版本失效），
          管道本身无状态，构建成本接近零，按 kb 缓存一份即可。
        """
        engine = self.get_engine(kb_id)
        if not engine:
            return None

        cached = self._pipelines.get(kb_id)
        if cached is not None:
            return cached

        from .config import get_settings

        settings = get_settings()
        pipeline = build_pipeline(
            engine,
            settings,
            cache=self._answer_cache if self._answer_cache_enabled else None,
            kb_id=kb_id,
            fingerprint_fn=lambda: self.cache_fingerprint(kb_id),
        )

        self._pipelines[kb_id] = pipeline
        return pipeline

    # ==================== 内部方法 ====================

    @staticmethod
    def _refresh_counts(meta: Dict, engine, docs_dir: Path) -> None:
        """
        把 doc_count / chunk_count 校准成"磁盘上的真实值"。

        修的是两个旧 bug：
          1. `doc_count += success`：重复上传同名文件是**覆盖**而不是新增，
             累加会让计数虚高（传 3 次同一份文档 → doc_count=3）。
          2. `chunk_count` 建库时写 0 后再没回写过：API 的"索引完整度"评分
             `min(100, chunk_count*5)` 因此恒为 0，看起来像索引没建成功。

        chunk 数取 BM25 落盘索引的真实片段数——它和检索侧用的是同一份数据，
        不会出现"元数据说 12 片、实际能检索 0 片"这种自欺。
        """
        try:
            meta["doc_count"] = sum(1 for p in docs_dir.iterdir() if p.is_file())
        except OSError:
            meta["doc_count"] = meta.get("doc_count", 0)
        try:
            meta["chunk_count"] = int(engine.bm25.chunk_count)
        except Exception:
            meta["chunk_count"] = meta.get("chunk_count", 0)
        return None

    def _load_metadata(self) -> Dict[str, Dict]:
        """从磁盘加载知识库元数据"""
        if self._meta_file.exists():
            try:
                with open(self._meta_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                return {}
        return {}

    def _save_metadata(self) -> None:
        """
        保存知识库元数据。

        加锁 + 原子替换：
          并发上传时多个请求同时写同一个 JSON，轻则计数丢失，重则文件写坏
          （原来直接 open(...,"w") 覆盖，进程在中途被杀就会留下半个文件）。
        """
        with self._meta_lock:
            tmp = self._meta_file.with_suffix(".json.tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._metas, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self._meta_file)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass

    def _init_engine_from_meta(self, kb_id: str) -> RAGEngine:
        """从元数据恢复引擎实例"""
        meta = self._metas[kb_id]
        kb_dir = self.data_root / kb_id
        config = EngineConfig(
            working_dir=str(kb_dir / "index"),
            chunk_size=meta.get("chunk_size", 512),
            chunk_overlap=meta.get("chunk_overlap", 50),
        )
        return RAGEngine(config)
