"""
============================================================================
FastAPI 接口层：对外暴露 REST API（含多租户鉴权）
============================================================================

所有业务功能通过 API 暴露，前端 Vue 3 管理后台调这里。

鉴权机制：
  - HTTP Header: X-User-ID → 识别当前用户
  - 每个端点通过 Depends(get_current_user) 注入用户
  - 权限检查：MultiTenantManager.check_permission()
  - v1 开发阶段用 X-User-ID header，生产环境换 JWT

接口清单（15 + 6 = 21 个）：
  Knowledge Base:
    POST   /api/kb                         创建知识库      [admin/manager]
    GET    /api/kb                         列出知识库      [按租户过滤]
    GET    /api/kb/{kb_id}                 获取知识库详情  [按租户检查]
    DELETE /api/kb/{kb_id}                 删除知识库      [admin only]
    POST   /api/kb/{kb_id}/documents       上传文档        [admin/manager]
    GET    /api/kb/{kb_id}/documents       列出文档        [按租户检查]
    DELETE /api/kb/{kb_id}/documents/{name} 删除文档       [admin/manager]
    POST   /api/kb/{kb_id}/query           查询(带幻觉校验) [按租户检查]
    POST   /api/kb/{kb_id}/query-simple    简单查询        [按租户检查]
    GET    /api/kb/{kb_id}/stats           使用统计        [按租户检查]
    GET    /api/health                     健康检查        [公开]

  User & Tenant:
    POST   /api/users                      创建用户        [admin only]
    GET    /api/users                      列出用户        [admin only]
    POST   /api/tenants                    创建租户        [admin only]
    GET    /api/tenants                    列出租户        [admin only]
    POST   /api/tenants/{tid}/members      添加成员        [admin only]
    POST   /api/tenants/{tid}/kbs          分配知识库      [admin only]

  Eval (可选):
    POST   /api/eval/questions             新增评测题
    GET    /api/eval/questions             列出评测题
    POST   /api/eval/run                   执行评测实验
    GET    /api/eval/reports               列出历史报告

============================================================================
"""

from fastapi import FastAPI, HTTPException, Depends, Header, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import List, Optional, Dict

from .knowledge_base import KnowledgeBaseManager
from .multi_tenant import (
    MultiTenantManager, User, Role, Tenant, PERMISSIONS
)


# ============================================================================
# 请求/响应模型
# ============================================================================

class CreateKBRequest(BaseModel):
    name: str = Field(..., description="知识库名称")
    description: str = Field("", description="描述")
    chunk_size: int = Field(512, description="切片大小")
    chunk_overlap: int = Field(50, description="切片重叠")


class UploadDocsRequest(BaseModel):
    file_paths: List[str] = Field(..., description="文档路径列表")


class QueryRequest(BaseModel):
    question: str = Field(..., description="用户问题")
    top_k: int = Field(5, description="返回片段数")
    mode: str = Field("mini", description="检索模式: mini/light/naive")


class CreateUserRequest(BaseModel):
    user_id: str = Field(..., description="用户 ID")
    name: str = Field(..., description="姓名")
    role: str = Field("viewer", description="角色: admin/manager/viewer")
    department: str = Field("", description="部门")


class CreateTenantRequest(BaseModel):
    tenant_id: str = Field(..., description="租户 ID")
    name: str = Field(..., description="租户名称")


class AddMemberRequest(BaseModel):
    user_id: str = Field(..., description="用户 ID")


class AssignKBRequest(BaseModel):
    kb_id: str = Field(..., description="知识库 ID")


class EvalQuestionRequest(BaseModel):
    question: str
    expected_answer: str
    category: str = "general"
    difficulty: str = "easy"
    tags: List[str] = Field(default_factory=list)


class FeedbackRequest(BaseModel):
    question: str = ""
    feedback_type: str = ""
    reason: str = ""

class RunEvalRequest(BaseModel):
    experiment_name: str
    kb_id: Optional[str] = None
    question_ids: Optional[List[str]] = None


# ============================================================================
# 鉴权依赖
# ============================================================================

# 全局引用，在 create_app() 中设置
_auth_mgr: Optional[MultiTenantManager] = None
_anonymous_user = User("anonymous", "匿名用户", Role.VIEWER, department="")


def _require_auth():
    """检查鉴权管理器是否可用"""
    if _auth_mgr is None:
        # 无鉴权模式：返回匿名管理员
        return User("admin", "管理员", Role.ADMIN, department="")


def get_current_user(x_user_id: str = Header(default="anonymous")):
    """
    从 HTTP Header 解析当前用户。

    用法：
        @app.get("/api/kb")
        async def list_kbs(user: User = Depends(get_current_user)):
            ...
    """
    if _auth_mgr is None:
        return _anonymous_user

    user = _auth_mgr.get_user(x_user_id)
    if user is None:
        # 未知用户 → viewer 角色（只能看公开内容）
        user = User(x_user_id, f"访客_{x_user_id}", Role.VIEWER, department="")
    return user


def require_role(*roles: Role):
    """
    角色权限守卫（工厂函数）。

    用法：
        @app.post("/api/kb")
        async def create_kb(user: User = Depends(require_role(Role.ADMIN, Role.MANAGER))):
            ...
    """
    def _check(user: User = Depends(get_current_user)):
        if user.role not in roles:
            raise HTTPException(
                status_code=403,
                detail=f"权限不足：需要 {'/'.join(r.value for r in roles)} 角色"
            )
        return user
    return _check


def check_kb_access(kb_id: str, user: User, action: str = "query"):
    """检查用户是否能访问指定知识库"""
    if _auth_mgr is None:
        return  # 无鉴权模式，放行

    if not _auth_mgr.check_permission(user, action, kb_id):
        raise HTTPException(
            status_code=403,
            detail=f"无权访问知识库 {kb_id}（需要 {action} 权限）"
        )


# ============================================================================
# 应用工厂
# ============================================================================

def create_app(
    kb_manager: KnowledgeBaseManager,
    auth_mgr: Optional[MultiTenantManager] = None,
    eval_platform=None,
) -> FastAPI:
    """
    创建 FastAPI 应用

    参数:
        kb_manager: 知识库管理器
        auth_mgr: 多租户权限管理器（None = 无鉴权模式）
        eval_platform: 评测平台（可选）
    """
    global _auth_mgr
    _auth_mgr = auth_mgr

    # 有鉴权管理器时，初始化演示数据
    if auth_mgr is not None:
        auth_mgr.seed_demo_data()

    app = FastAPI(
        title="Enterprise RAG Assistant",
        description="基于 MiniRAG 图索引引擎的企业私有文档知识库助手（多租户版）",
        version="0.2.0",
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ==================== 健康检查 ====================

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "auth_enabled": _auth_mgr is not None}

    # ==================== 知识库接口（带鉴权） ====================

    @app.post("/api/kb")
    async def create_kb(
        req: CreateKBRequest,
        user: User = Depends(get_current_user),
    ):
        """创建知识库——需要 admin 或 manager 角色"""
        if _auth_mgr and not _auth_mgr.check_permission(user, "create_kb"):
            raise HTTPException(status_code=403, detail="无权创建知识库")

        result = kb_manager.create_kb(
            name=req.name,
            description=req.description,
            chunk_size=req.chunk_size,
            chunk_overlap=req.chunk_overlap,
        )
        return {"code": 200, "data": result}

    @app.get("/api/kb")
    async def list_kbs(user: User = Depends(get_current_user)):
        """列出知识库——管理员看全部，普通用户只看自己租户的"""
        all_kbs = kb_manager.list_kbs()

        if _auth_mgr is None or user.role == Role.ADMIN:
            return {"code": 200, "data": all_kbs}

        # 非管理员：过滤
        allowed_ids = set(_auth_mgr.get_allowed_kbs(user))
        filtered = [kb for kb in all_kbs if kb["id"] in allowed_ids]
        return {"code": 200, "data": filtered}

    @app.get("/api/kb/{kb_id}")
    async def get_kb(
        kb_id: str,
        user: User = Depends(get_current_user),
    ):
        check_kb_access(kb_id, user, "query")
        kb = kb_manager.get_kb(kb_id)
        if kb is None:
            raise HTTPException(status_code=404, detail="知识库不存在")
        return {"code": 200, "data": kb}

    @app.delete("/api/kb/{kb_id}")
    async def delete_kb(
        kb_id: str,
        user: User = Depends(get_current_user),
    ):
        """删除知识库——仅 admin"""
        if _auth_mgr and not _auth_mgr.check_permission(user, "delete_kb", kb_id):
            raise HTTPException(status_code=403, detail="无权删除知识库")

        ok = kb_manager.delete_kb(kb_id)
        if not ok:
            raise HTTPException(status_code=404, detail="知识库不存在")
        return {"code": 200, "message": "已删除"}

    # ==================== 文档接口 ====================

    @app.post("/api/kb/{kb_id}/documents")
    async def upload_documents(
        kb_id: str,
        req: UploadDocsRequest,
        user: User = Depends(get_current_user),
    ):
        check_kb_access(kb_id, user, "upload_doc")
        result = kb_manager.upload_documents(kb_id, req.file_paths)
        return {"code": 200, "data": result}

    @app.post("/api/kb/{kb_id}/upload-file")
    async def upload_file(
        kb_id: str,
        file: UploadFile = File(...),
        user: User = Depends(get_current_user),
    ):
        """上传单个文件（multipart/form-data），前端直接传文件"""
        check_kb_access(kb_id, user, "upload_doc")

        if not file or not file.filename:
            raise HTTPException(status_code=400, detail="未选择文件")

        # 保存到知识库目录
        import shutil
        kb = kb_manager.get_kb(kb_id)
        if not kb:
            raise HTTPException(status_code=404, detail="知识库不存在")

        kb_dir = kb_manager._get_kb_dir(kb_id)
        docs_dir = kb_dir / "documents"
        docs_dir.mkdir(parents=True, exist_ok=True)

        file_path = docs_dir / file.filename
        try:
            with open(file_path, "wb") as f:
                shutil.copyfileobj(file.file, f)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"文件保存失败: {str(e)}")

        # 索引文档
        engine = kb_manager.get_engine(kb_id)
        if engine is None:
            raise HTTPException(status_code=500, detail="引擎未初始化")

        result = engine.index_file(str(file_path))
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("error", "索引失败"))

        return {"code": 200, "data": {
            "filename": file.filename,
            "size_kb": round(file_path.stat().st_size / 1024, 1),
            "indexed": result.get("success", False),
        }}

    @app.get("/api/kb/{kb_id}/documents")
    async def list_documents(
        kb_id: str,
        user: User = Depends(get_current_user),
    ):
        check_kb_access(kb_id, user, "query")
        docs = kb_manager.list_documents(kb_id)
        return {"code": 200, "data": docs}

    @app.post("/api/kb/{kb_id}/documents/{doc_name}/reparse")
    async def reparse_document(
        kb_id: str,
        doc_name: str,
        user: User = Depends(get_current_user),
    ):
        """重新解析文档——删除旧索引后重新索引"""
        check_kb_access(kb_id, user, "upload_doc")

        kb = kb_manager.get_kb(kb_id)
        if not kb:
            raise HTTPException(status_code=404, detail="知识库不存在")

        kb_dir = kb_manager._get_kb_dir(kb_id)
        doc_path = kb_dir / "documents" / doc_name
        if not doc_path.exists():
            raise HTTPException(status_code=404, detail="文档不存在")

        engine = kb_manager.get_engine(kb_id)
        if engine is None:
            raise HTTPException(status_code=500, detail="引擎未初始化")

        result = engine.index_file(str(doc_path))
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("error", "重新解析失败"))

        return {"code": 200, "data": {"doc_name": doc_name, "indexed": True}}

    @app.delete("/api/kb/{kb_id}/documents/{doc_name}")
    async def delete_document(
        kb_id: str,
        doc_name: str,
        user: User = Depends(get_current_user),
    ):
        check_kb_access(kb_id, user, "delete_doc")
        ok = kb_manager.delete_document(kb_id, doc_name)
        if not ok:
            raise HTTPException(status_code=404, detail="文档不存在")
        return {"code": 200, "message": "已删除"}

    # ==================== 查询接口 ====================

    @app.post("/api/kb/{kb_id}/query")
    async def query_kb(
        kb_id: str,
        req: QueryRequest,
        user: User = Depends(get_current_user),
    ):
        """查询（含混合检索 + 幻觉校验）"""
        check_kb_access(kb_id, user, "query")
        kb_manager.record_query(kb_id)

        pipeline = kb_manager.get_query_pipeline(kb_id)
        if pipeline is None:
            raise HTTPException(
                status_code=404,
                detail="知识库引擎未初始化，请先上传文档"
            )

        result = pipeline.query(req.question, top_k=req.top_k)
        return {
            "code": 200,
            "data": {
                "answer": result.get("answer", ""),
                "mode": req.mode,
                "faithfulness": result.get("faithfulness", None),
                "retries": result.get("retries", 0),
                "chunks": [
                    {
                        "text": c.get("text", "")[:200],
                        "source": c.get("source", ""),
                        "score": c.get("score", 0),
                        "from": c.get("from", ""),
                    }
                    for c in result.get("chunks", [])
                ],
                "warning": result.get("warning"),
                "query_time_ms": result.get("query_time_ms", 0),
            },
        }

    @app.post("/api/kb/{kb_id}/query-simple")
    async def query_kb_simple(
        kb_id: str,
        req: QueryRequest,
        user: User = Depends(get_current_user),
    ):
        """快速查询——直调引擎，不经过混合检索和幻觉校验"""
        check_kb_access(kb_id, user, "query")
        kb_manager.record_query(kb_id)

        engine = kb_manager.get_engine(kb_id)
        if engine is None:
            raise HTTPException(
                status_code=404,
                detail="知识库引擎未初始化，请先上传文档"
            )

        result = engine.query(req.question, mode=req.mode)
        return {
            "code": 200,
            "data": {
                "answer": result.get("answer", ""),
                "mode": result.get("mode", ""),
                "query_time_ms": result.get("query_time_ms", 0),
                "status": result.get("status", "error"),
            },
        }

    # ==================== 反馈接口 ====================

    @app.post("/api/kb/{kb_id}/feedback")
    async def submit_feedback(
        kb_id: str,
        req: FeedbackRequest,
        user: User = Depends(get_current_user),
    ):
        """用户对答案的 👍👎 反馈"""
        import json as _json
        from datetime import datetime as _dt

        feedback_dir = kb_manager._get_kb_dir(kb_id) / "feedback"
        feedback_dir.mkdir(exist_ok=True)

        entry = {
            "user_id": user.user_id,
            "question": req.question or "",
            "feedback_type": req.feedback_type or "",
            "reason": req.reason or "",
            "created_at": _dt.now().isoformat(),
        }

        fname = _dt.now().strftime("%Y%m%d_%H%M%S_%f") + ".json"
        with open(feedback_dir / fname, "w", encoding="utf-8") as f:
            _json.dump(entry, f, ensure_ascii=False, indent=2)

        return {"code": 200, "message": "反馈已记录"}

    # ==================== 统计接口 ====================

    @app.get("/api/kb/{kb_id}/stats")
    async def get_stats(
        kb_id: str,
        user: User = Depends(get_current_user),
    ):
        check_kb_access(kb_id, user, "query")
        stats = kb_manager.get_usage_stats(kb_id)
        if not stats:
            raise HTTPException(status_code=404, detail="知识库不存在")
        return {"code": 200, "data": stats}

    # ==================== 用户管理接口 ====================

    @app.post("/api/users")
    async def create_user(
        req: CreateUserRequest,
        user: User = Depends(get_current_user),
    ):
        """创建用户——仅管理员"""
        if _auth_mgr is None:
            raise HTTPException(status_code=501, detail="鉴权模块未启用")

        if not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权管理用户")

        try:
            role = Role(req.role)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"无效角色: {req.role}，可选: admin/manager/viewer"
            )

        new_user = User(req.user_id, req.name, role, department=req.department)
        _auth_mgr.add_user(new_user)
        return {"code": 200, "data": {"user_id": req.user_id, "name": req.name, "role": req.role}}

    @app.get("/api/users")
    async def list_users(user: User = Depends(get_current_user)):
        """列出用户——仅管理员"""
        if _auth_mgr is None:
            raise HTTPException(status_code=501, detail="鉴权模块未启用")

        if not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权查看用户列表")

        return {"code": 200, "data": _auth_mgr.list_users()}

    # ==================== 租户管理接口 ====================

    @app.post("/api/tenants")
    async def create_tenant(
        req: CreateTenantRequest,
        user: User = Depends(get_current_user),
    ):
        """创建租户——仅管理员"""
        if _auth_mgr is None:
            raise HTTPException(status_code=501, detail="鉴权模块未启用")

        if not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权管理租户")

        tenant = Tenant(req.tenant_id, req.name)
        _auth_mgr.add_tenant(tenant)
        return {"code": 200, "data": {"tenant_id": req.tenant_id, "name": req.name}}

    @app.get("/api/tenants")
    async def list_tenants(user: User = Depends(get_current_user)):
        """列出租户——仅管理员"""
        if _auth_mgr is None:
            raise HTTPException(status_code=501, detail="鉴权模块未启用")

        if not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权查看租户列表")

        return {"code": 200, "data": _auth_mgr.list_tenants()}

    @app.post("/api/tenants/{tenant_id}/members")
    async def add_tenant_member(
        tenant_id: str,
        req: AddMemberRequest,
        user: User = Depends(get_current_user),
    ):
        """向租户添加成员——仅管理员"""
        if _auth_mgr is None:
            raise HTTPException(status_code=501, detail="鉴权模块未启用")

        if not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权管理租户成员")

        tenant = _auth_mgr.get_tenant(tenant_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="租户不存在")

        if _auth_mgr.get_user(req.user_id) is None:
            raise HTTPException(status_code=404, detail="用户不存在")

        _auth_mgr.add_member_to_tenant(tenant_id, req.user_id)
        return {"code": 200, "message": f"用户 {req.user_id} 已加入租户 {tenant_id}"}

    @app.post("/api/tenants/{tenant_id}/kbs")
    async def assign_kb_to_tenant(
        tenant_id: str,
        req: AssignKBRequest,
        user: User = Depends(get_current_user),
    ):
        """给租户分配知识库——仅管理员"""
        if _auth_mgr is None:
            raise HTTPException(status_code=501, detail="鉴权模块未启用")

        if not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权分配知识库")

        tenant = _auth_mgr.get_tenant(tenant_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="租户不存在")

        if kb_manager.get_kb(req.kb_id) is None:
            raise HTTPException(status_code=404, detail="知识库不存在")

        _auth_mgr.assign_kb_to_tenant(tenant_id, req.kb_id)
        return {"code": 200, "message": f"知识库 {req.kb_id} 已分配给租户 {tenant_id}"}

    # ==================== 评测接口 ====================

    if eval_platform:

        @app.post("/api/eval/questions")
        async def add_eval_question(req: EvalQuestionRequest):
            qid = eval_platform.add_question(
                question=req.question,
                expected_answer=req.expected_answer,
                category=req.category,
                difficulty=req.difficulty,
                tags=req.tags,
            )
            return {"code": 200, "data": {"id": qid}}

        @app.get("/api/eval/questions")
        async def list_eval_questions(
            category: Optional[str] = None,
            difficulty: Optional[str] = None,
        ):
            questions = eval_platform.list_questions(category, difficulty)
            return {"code": 200, "data": questions}

        @app.get("/api/eval/questions/stats")
        async def get_eval_stats():
            stats = eval_platform.get_question_count()
            return {"code": 200, "data": stats}

        @app.delete("/api/eval/questions/{qid}")
        async def delete_eval_question(qid: str):
            ok = eval_platform.remove_question(qid)
            if not ok:
                raise HTTPException(status_code=404, detail="题目不存在")
            return {"code": 200, "message": "已删除"}

        @app.post("/api/eval/run")
        async def run_eval(req: RunEvalRequest):
            report = eval_platform.run_eval(
                experiment_name=req.experiment_name,
                kb_id=req.kb_id,
                question_ids=req.question_ids,
            )
            if "error" in report:
                raise HTTPException(status_code=400, detail=report["error"])
            return {"code": 200, "data": report}

        @app.get("/api/eval/reports")
        async def list_reports():
            reports = eval_platform.list_reports()
            return {"code": 200, "data": reports}

        @app.get("/api/eval/reports/{report_name}")
        async def get_report(report_name: str):
            report = eval_platform.get_report(report_name)
            if report is None:
                raise HTTPException(status_code=404, detail="报告不存在")
            return {"code": 200, "data": report}

    # ==================== 数据统计接口 ====================

    @app.get("/api/stats/overview")
    async def get_stats_overview(user: User = Depends(get_current_user)):
        """全局数据概览：知识库数/文档数/查询次数"""
        kbs = kb_manager.list_kbs()
        total_docs = 0
        total_queries = 0
        kb_breakdown = []
        for kb in kbs:
            stats = kb_manager.get_usage_stats(kb["id"]) or {}
            total_docs += kb.get("doc_count", 0)
            total_queries += stats.get("query_count", 0)
            kb_breakdown.append({
                "id": kb["id"],
                "name": kb["name"],
                "doc_count": kb.get("doc_count", 0),
                "query_count": stats.get("query_count", 0),
            })
        return {"code": 200, "data": {
            "kb_count": len(kbs),
            "total_docs": total_docs,
            "total_queries": total_queries,
            "kb_breakdown": kb_breakdown,
        }}

    # ==================== 操作日志 ====================

    _op_logs: List[dict] = []  # 内存存储，v1 简化

    def _log_op(user_id: str, action: str, target: str, detail: str = ""):
        from datetime import datetime as _dt
        _op_logs.append({
            "id": _dt.now().strftime("%Y%m%d%H%M%S%f")[:16],
            "user_id": user_id,
            "action": action,
            "target": target,
            "detail": detail,
            "created_at": _dt.now().isoformat(),
        })
        # 只保留最近 200 条
        if len(_op_logs) > 200:
            _op_logs[:] = _op_logs[-200:]

    @app.get("/api/logs")
    async def list_logs(
        user_id: Optional[str] = None,
        action: Optional[str] = None,
        limit: int = 50,
        user: User = Depends(get_current_user),
    ):
        """查询操作日志——仅管理员"""
        if _auth_mgr and not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权查看操作日志")

        logs = _op_logs
        if user_id:
            logs = [l for l in logs if l["user_id"] == user_id]
        if action:
            logs = [l for l in logs if l["action"] == action]
        return {"code": 200, "data": list(reversed(logs))[:limit]}

    # ==================== Prompt 模板管理 ====================

    _prompts: Dict[str, str] = {
        "rag_response": (
            "---Role---\n"
            "You are a helpful assistant responding to questions about data in the tables provided.\n\n"
            "---Goal---\n"
            "Generate a response of the target length and format "
            "that answers the user's question, summarizing all input data tables "
            "appropriate based on the response type and length.\n\n"
            "Use the data tables below as your ONLY source of information.\n"
            "{context_data}\n\n"
            "Response format: {response_type}\n"
        ),
        "fail_response": "Sorry, I'm not able to provide an answer to that question.",
        "system_prompt": (
            "You are an enterprise knowledge base assistant. "
            "Answer questions accurately using only the provided document context. "
            "If the answer cannot be found, say so clearly without making up information. "
            "Respond in the same language as the question."
        ),
    }

    @app.get("/api/prompts")
    async def list_prompts(user: User = Depends(get_current_user)):
        """列出所有 Prompt 模板"""
        return {"code": 200, "data": [
            {"name": k, "content": v} for k, v in _prompts.items()
        ]}

    @app.put("/api/prompts/{name}")
    async def update_prompt(
        name: str,
        req: dict = None,  # type: ignore
        user: User = Depends(get_current_user),
    ):
        """更新 Prompt 模板——仅管理员"""
        if _auth_mgr and not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权管理 Prompt 模板")

        if name not in _prompts:
            raise HTTPException(status_code=404, detail="模板不存在")

        if req and "content" in req:
            _prompts[name] = req["content"]
        return {"code": 200, "message": f"模板 {name} 已更新"}

    # ==================== KB 健康评分 ====================

    @app.get("/api/kb/{kb_id}/health")
    async def get_kb_health(
        kb_id: str,
        user: User = Depends(get_current_user),
    ):
        """知识库健康评分"""
        check_kb_access(kb_id, user, "query")

        kb = kb_manager.get_kb(kb_id)
        if not kb:
            raise HTTPException(status_code=404, detail="知识库不存在")

        stats = kb_manager.get_usage_stats(kb_id) or {}
        engine = kb_manager.get_engine(kb_id)

        doc_count = kb.get("doc_count", 0)
        query_count = stats.get("query_count", 0)
        chunk_count = kb.get("chunk_count", 0)

        # 评分逻辑
        scores = {}
        # 文档覆盖度
        scores["docs"] = min(100, doc_count * 25) if doc_count > 0 else 0
        # 使用活跃度
        scores["activity"] = min(100, query_count * 10) if query_count > 0 else 0
        # 索引完整度
        scores["index"] = min(100, (chunk_count or 0) * 5) if chunk_count else (80 if engine else 0)
        # 查询成功率（v1 模拟）
        scores["success_rate"] = 95

        weights = {"docs": 0.25, "activity": 0.2, "index": 0.35, "success_rate": 0.2}
        overall = sum(scores[k] * weights[k] for k in weights)

        return {"code": 200, "data": {
            "overall": round(overall, 1),
            "scores": scores,
            "weights": weights,
            "details": {
                "doc_count": doc_count,
                "query_count": query_count,
                "chunk_count": chunk_count,
                "last_active": stats.get("updated_at", kb.get("created_at", "")),
            },
        }}

    # 在关键操作点记录日志（注入到已有端点里）
    # 通过包装 kb_manager 的方法来记录，避免修改每个端点
    _orig_create_kb = kb_manager.create_kb
    def _logged_create_kb(*args, **kwargs):
        result = _orig_create_kb(*args, **kwargs)
        _log_op("system", "create_kb", result.get("id", ""), f"创建知识库: {result.get('name', '')}")
        return result
    kb_manager.create_kb = _logged_create_kb

    _orig_delete_kb = kb_manager.delete_kb
    def _logged_delete_kb(kb_id):
        _log_op("system", "delete_kb", kb_id, f"删除知识库: {kb_id}")
        return _orig_delete_kb(kb_id)
    kb_manager.delete_kb = _logged_delete_kb

    return app


# ============================================================================
# 快捷启动
# ============================================================================

def run_server(host: str = "0.0.0.0", port: int = 8000):
    """一键启动开发服务器（含多租户鉴权 + 评测平台）"""
    import uvicorn
    import os
    import asyncio

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(project_root)

    kb_mgr = KnowledgeBaseManager("./kb_data")
    auth_mgr = MultiTenantManager()

    from .eval_platform import EvalPlatform
    eval_platform = EvalPlatform(kb_manager=kb_mgr, eval_dir="./eval_data")
    # 初始化演示评测题
    if eval_platform.get_question_count()["total"] == 0:
        eval_platform.seed_demo_questions()

    app = create_app(kb_manager=kb_mgr, auth_mgr=auth_mgr, eval_platform=eval_platform)
    print(f"  鉴权模式: X-User-ID Header")
    print(f"  演示用户: admin / zhangsan / lisi")
    print(f"  评测题目: {eval_platform.get_question_count()['total']} 题")
    print(f"  API 文档: http://localhost:{port}/docs")
    print(f"  健康检查: http://localhost:{port}/api/health")

    # nest_asyncio 打过补丁的 asyncio.run() 不支持 uvicorn 传入的 loop_factory
    # 绕过 uvicorn.run()，直接用事件循环启动 Server.serve()
    # （uvicorn 内部 asyncio_run → asyncio.run，各处引用已固化，无法 monkey-patch）
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(server.serve())
