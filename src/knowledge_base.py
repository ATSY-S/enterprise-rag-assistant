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
from typing import List, Dict, Any, Optional
from pathlib import Path
from datetime import datetime
import json

from .engine import RAGEngine, EngineConfig, create_engine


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

    def _get_kb_dir(self, kb_id: str) -> Path:
        """获取知识库的数据目录"""
        return self.data_root / kb_id

    # ==================== 知识库 CRUD ====================

    def create_kb(
        self,
        name: str,
        description: str = "",
        chunk_size: int = 512,
        chunk_overlap: int = 50,
    ) -> Dict[str, Any]:
        """
        创建新知识库

        返回:
            {"id": "kb_xxx", "name": "...", "status": "created"}
        """
        import uuid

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
        meta["doc_count"] = meta.get("doc_count", 0) + success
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

        meta = self._metas.get(kb_id)
        if meta:
            meta["doc_count"] = max(0, meta.get("doc_count", 1) - 1)
            meta["updated_at"] = datetime.now().isoformat()
            self._save_metadata()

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
        return engine

    def get_query_pipeline(self, kb_id: str):
        """
        获取带幻觉校验的查询管道

        返回 VerifiedQueryPipeline 实例，如果 kb_id 不存在返回 None。
        """
        engine = self.get_engine(kb_id)
        if not engine:
            return None

        from .hybrid_search import HybridSearch
        from .faithfulness import FaithfulnessChecker, VerifiedQueryPipeline

        # 构建/更新 BM25 索引
        hs = HybridSearch()
        hs.build_from_documents(engine.get_documents_for_bm25())

        checker = FaithfulnessChecker(threshold=0.6)
        pipeline = VerifiedQueryPipeline(
            engine=engine,
            hybrid_search=hs,
            checker=checker,
        )
        return pipeline

    # ==================== 内部方法 ====================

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
        """保存知识库元数据到磁盘"""
        with open(self._meta_file, "w", encoding="utf-8") as f:
            json.dump(self._metas, f, ensure_ascii=False, indent=2)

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
