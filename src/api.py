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

  Cache:
    GET    /api/cache/stats                命中率与条目数      [admin/manager]
    POST   /api/cache/clear                清空答案缓存        [admin/manager]

============================================================================
"""

from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from typing import List, Optional, Dict
import asyncio
import json as _json
import time
import jwt as _jwt

from .config import get_settings
from .security import (
    create_access_token, decode_access_token, verify_password, hash_password,
)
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
    # 这两个值现在会真正传给 MiniRAG 构造函数（token 单位）。
    # 留空表示使用全局配置 CHUNK_TOKEN_SIZE / CHUNK_OVERLAP_TOKEN_SIZE。
    chunk_size: Optional[int] = Field(
        None, ge=100, le=8000, description="切片长度(token)，留空用全局默认"
    )
    chunk_overlap: Optional[int] = Field(
        None, ge=0, le=1000, description="切片重叠(token)，留空用全局默认"
    )


class UploadDocsRequest(BaseModel):
    file_paths: List[str] = Field(..., description="文档路径列表")


class QueryRequest(BaseModel):
    question: str = Field(..., description="用户问题")
    top_k: int = Field(5, description="返回片段数")
    mode: str = Field("mini", description="检索模式: mini/light/naive")
    high_precision: bool = Field(
        False,
        description=(
            "高精度模式：对本次查询启用交叉编码器重排。"
            "排序更准（MRR 0.68→0.94），但 CPU 上单次约 +3~5 秒"
        ),
    )
    use_cache: bool = Field(
        True,
        description=(
            "是否允许命中答案缓存（相同问题 2 小时内复用已校验结果）。"
            "评测与耗时门禁必须传 false，否则量到的是字典查询、指标会假性变好"
        ),
    )
    verify_cite_align: bool | None = Field(
        None,
        description=(
            "本次查询强制开/关「引用对齐」（ADR-052）。None=跟随服务端配置。"
            "显式传值时本次不进缓存，供门禁与 A/B 对照"
        ),
    )
    verify_routing: bool | None = Field(
        None,
        description=(
            "校验分流开关：true/false 强制开/关，不传则跟随服务端配置。"
            "给 A/B 与门禁用的观测旋钮——显式指定时本次不进缓存，"
            "否则「分流开」和「分流关」会互相命中对方的结果"
        ),
    )


class CreateUserRequest(BaseModel):
    user_id: str = Field(..., description="用户 ID")
    name: str = Field(..., description="姓名")
    role: str = Field("viewer", description="角色: admin/manager/viewer")
    department: str = Field("", description="部门")
    password: str = Field(..., min_length=8, description="初始密码，至少 8 位")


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

# 进程启动时刻（用于 /api/health 的 uptime，判断是否刚被平台重启过）
_STARTED_AT: float = time.time()

# OAuth2 密码模式：Swagger UI 也能直接填 token
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="未登录或登录已过期，请重新登录",
    headers={"WWW-Authenticate": "Bearer"},
)


def get_current_user(token: Optional[str] = Depends(oauth2_scheme)) -> User:
    """
    从 JWT Bearer Token 解析当前用户（唯一可信来源）。

    安全要点：
      - 不再信任 X-User-ID 等客户端 Header（那是可以随便伪造的）
      - 无 token / 签名错误 / 过期 → 401，绝不 fail-open 降级为匿名
      - 用户必须在管理器中真实存在，否则 401
      - role 以服务端存储为准，不采信 token 里的 role（防提权）
    """
    if _auth_mgr is None:
        # 未启用鉴权管理器的场景（理论上生产不会发生）——仍要求 token 存在并解析
        # 但无法查用户表，直接拒绝，避免任何静默放行
        raise _UNAUTHORIZED

    if not token:
        raise _UNAUTHORIZED

    try:
        payload = decode_access_token(token)
    except _jwt.PyJWTError:
        raise _UNAUTHORIZED

    user_id: Optional[str] = payload.get("sub")
    if not user_id:
        raise _UNAUTHORIZED

    user = _auth_mgr.get_user(user_id)
    if user is None:
        # 用户已被删除 → 拒绝（不再自动创建 viewer）
        raise _UNAUTHORIZED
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
    """检查用户是否能访问指定知识库（无鉴权管理器时拒绝，不放行）"""
    if _auth_mgr is None:
        raise HTTPException(status_code=503, detail="鉴权服务不可用")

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
    _settings = get_settings()

    # 有鉴权管理器时，初始化演示数据。
    # 密码不能写死 demo1234：这项目是要挂公网给面试官看的，
    # 一个公开链接 + 固定密码 = 谁都能登进 admin（用户表在内存里，删了库重启就回来，
    # 但"我不认识的人能进管理后台"这件事本身就是事故）。
    if auth_mgr is not None:
        from .bootstrap import resolve_demo_password

        pwd, generated = resolve_demo_password(_settings)
        auth_mgr.seed_demo_data(password=pwd)
        if generated:
            print("\n" + "!" * 68)
            print(" 本次启动生成了随机演示密码（生产环境未设置 DEMO_PASSWORD）")
            print(f"   admin / zhangsan / lisi  密码：{pwd}")
            print("   该密码每次重启都会变。要固定下来：设置环境变量 DEMO_PASSWORD")
            print("!" * 68 + "\n")

    app = FastAPI(
        title="Enterprise RAG Assistant",
        description="基于 MiniRAG 图索引引擎的企业私有文档知识库助手（多租户版）",
        version="0.2.0",
    )

    # CORS：配置化白名单，禁止 *
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # ==================== 日志 ====================
    from .logging_config import configure_logging, setup_request_logging
    configure_logging()
    setup_request_logging(app)

    # ==================== 全局异常处理 ====================

    from fastapi.exceptions import RequestValidationError
    from fastapi.encoders import jsonable_encoder

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request, exc: RequestValidationError):
        """参数校验失败：统一 422 格式，不回显内部对象。"""
        return JSONResponse(
            status_code=422,
            content={
                "code": 422,
                "detail": "请求参数不合法",
                "errors": [
                    {"field": ".".join(str(x) for x in e.get("loc", [])[1:]), "msg": e.get("msg", "")}
                    for e in exc.errors()
                ],
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request, exc: Exception):
        """
        兜底异常：记录完整堆栈到日志，但只返回通用信息给客户端，
        防止内部路径/堆栈/SQL 泄露。
        """
        try:
            from .logging_config import get_logger
            get_logger().exception(f"未处理异常: {request.method} {request.url.path}")
        except Exception:
            pass
        return JSONResponse(
            status_code=500,
            content={"code": 500, "detail": "服务器内部错误，请稍后重试"},
        )

    # ==================== 认证 ====================

    @app.post("/api/auth/login", tags=["认证"])
    async def login(form: OAuth2PasswordRequestForm = Depends()):
        """
        密码登录，返回 JWT Bearer Token。

        前端调用方式：
          POST /api/auth/login
          Content-Type: application/x-www-form-urlencoded
          username=admin&password=demo1234
        """
        if _auth_mgr is None:
            raise HTTPException(status_code=503, detail="鉴权服务不可用")

        user = _auth_mgr.get_user(form.username)
        # 恒定时间语义：用户不存在也走一次 verify，避免用户名枚举时序差异
        stored_hash = user.hashed_password if user else ""
        if not verify_password(form.password, stored_hash) or user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="用户名或密码错误",
                headers={"WWW-Authenticate": "Bearer"},
            )

        token = create_access_token(user.user_id, user.role.value)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": {
                "user_id": user.user_id,
                "name": user.name,
                "role": user.role.value,
                "department": user.department,
            },
        }

    @app.get("/api/auth/me", tags=["认证"])
    async def get_me(user: User = Depends(get_current_user)):
        """获取当前登录用户信息（前端校验 token 有效性用）。"""
        return {
            "code": 200,
            "data": {
                "user_id": user.user_id,
                "name": user.name,
                "role": user.role.value,
                "department": user.department,
            },
        }

    # ==================== 健康检查 ====================

    @app.get("/api/health")
    async def health():
        """
        liveness：只要进程活着就 200。

        刻意不检查 LLM / 模型 / 磁盘——依赖挂了不该被平台判定为
        「进程死了」然后无限重启，一个写错的 Key 重启一万次也不会变好。
        外部依赖看 /api/ready。
        """
        return {
            "status": "ok",
            "auth_enabled": _auth_mgr is not None,
            "env": _settings.app_env,
            "uptime_s": int(time.time() - _STARTED_AT),
        }

    @app.get("/api/ready")
    async def ready():
        """
        readiness：核心依赖可用才 200，硬故障返回 503。

        返回逐项结果而不是布尔值——部署出问题时，运维（或者我自己）
        打开这个接口就能知道到底哪一项没配好，不用去翻容器日志。
        """
        from .preflight import run_preflight

        report = run_preflight(_settings)
        code = 200 if report["ok"] else 503
        return JSONResponse(status_code=code, content={"code": code, **report})

    # ==================== 重排模型预热 ====================

    @app.post("/api/rerank/warmup")
    async def warmup_reranker(user: User = Depends(get_current_user)):
        """
        预热重排模型。

        为什么需要这个接口：
          加载 bge-reranker-base 要 ~10 秒（本机实测 9.9s，sentence-transformers 路径）。
          如果等用户提问时才加载，第一次「高精度」查询会有 15 秒的沉默——
          用户只会觉得系统坏了，然后重复点击。
          前端在开关打开时先调这里，把这 10 秒挪到「用户还在打字」的时间里。

        代价说清楚：模型常驻约 1~2GB 内存。RERANK_ALLOWED=false 的部署
        （如 512MB 免费实例）会直接返回 allowed=false，前端应禁用开关。
        """
        import asyncio
        import time as _t

        if not _settings.rerank_allowed:
            return {
                "code": 200,
                "data": {
                    "allowed": False,
                    "ready": False,
                    "reason": "not_allowed",
                    "detail": "本部署未启用重排模型（RERANK_ALLOWED=false）",
                },
            }

        def _load():
            from .rag.rerank import get_reranker

            t0 = _t.perf_counter()
            r = get_reranker(True, _settings.rerank_model)
            return r, int((_t.perf_counter() - t0) * 1000)

        reranker, load_ms = await asyncio.to_thread(_load)
        ready = reranker.name != "none"
        return {
            "code": 200,
            "data": {
                "allowed": True,
                "ready": ready,
                "reranker": reranker.name,
                "load_ms": load_ms,
                "reason": None if ready else getattr(reranker, "reason", "load_failed"),
            },
        }

    # ==================== 知识库接口（带鉴权） ====================

    @app.post("/api/kb")
    async def create_kb(
        req: CreateKBRequest,
        user: User = Depends(get_current_user),
    ):
        """创建知识库——需要 admin 或 manager 角色"""
        if _auth_mgr and not _auth_mgr.check_permission(user, "create_kb"):
            raise HTTPException(status_code=403, detail="无权创建知识库")

        try:
            result = kb_manager.create_kb(
                name=req.name,
                description=req.description,
                chunk_size=req.chunk_size,
                chunk_overlap=req.chunk_overlap,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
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

        # 1) 文件名安全：防御路径穿越 + 扩展名白名单
        from .security import sanitize_filename, validate_extension
        try:
            safe_name = sanitize_filename(file.filename)
            validate_extension(safe_name, _settings.allowed_extension_set)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        # 2) 大小限制：流式读取并计数，超限即中断（不落完整文件）
        import shutil
        max_bytes = _settings.max_upload_mb * 1024 * 1024
        kb = kb_manager.get_kb(kb_id)
        if not kb:
            raise HTTPException(status_code=404, detail="知识库不存在")

        kb_dir = kb_manager._get_kb_dir(kb_id).resolve()
        docs_dir = (kb_dir / "documents")
        docs_dir.mkdir(parents=True, exist_ok=True)
        # 最终路径必须在 docs_dir 内（纵深防御）
        file_path = (docs_dir / safe_name).resolve()
        if docs_dir.resolve() not in file_path.parents:
            raise HTTPException(status_code=400, detail="非法文件路径")

        written = 0
        try:
            with open(file_path, "wb") as f:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        f.close()
                        file_path.unlink(missing_ok=True)
                        raise HTTPException(
                            status_code=413,
                            detail=f"文件超过 {_settings.max_upload_mb}MB 上限",
                        )
                    f.write(chunk)
        except HTTPException:
            raise
        except Exception as e:
            file_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail=f"文件保存失败: {str(e)}")

        # 索引文档
        engine = kb_manager.get_engine(kb_id)
        if engine is None:
            file_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail="引擎未初始化")

        result = engine.index_file(str(file_path))
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("error", "索引失败"))

        # 索引成功但元数据还是旧值是最容易漏的一步：
        # 不刷新的话，列表页文档数不变，看起来像没传上去
        counts = kb_manager.refresh_counts(kb_id)

        return {"code": 200, "data": {
            "filename": safe_name,
            "size_kb": round(file_path.stat().st_size / 1024, 1),
            "indexed": True,
            "doc_count": counts["doc_count"],
            "chunk_count": counts["chunk_count"],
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

        # 重建索引可能改变片段数，而且该库的答案缓存必须作废——
        # 原来这一步什么都没做：点了「重新解析」，列表里的片段数不变，
        # 缓存也还在，用户看到的是「解析完了，答案还是旧的」。
        counts = kb_manager.refresh_counts(kb_id)

        return {
            "code": 200,
            "data": {"doc_name": doc_name, "indexed": True, **counts},
        }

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

    def _shape_query_payload(result: dict, req: QueryRequest, high_precision: bool) -> dict:
        """
        把管道结果整理成前端契约。

        REST 与 SSE 两条通道必须返回完全一样的字段——否则前端会出现
        「普通提问有可信度、流式提问没有」这种只在某条路径上复现的 bug。
        所以只有这一份整形代码。
        """
        return {
            "answer": result.get("answer", ""),
            "mode": req.mode,
            "faithfulness": result.get("faithfulness", None),
            "faithfulness_applicable": result.get("faithfulness_applicable", True),
            "high_precision": high_precision,
            "reranked": result.get("reranked", False),
            "reranker": result.get("reranker", "none"),
            "rerank_ms": result.get("rerank_ms", 0),
            "rerank_degrade": result.get("rerank_degrade"),
            "grounding_method": result.get("grounding_method"),
            # llm / fast / fallback / skipped。`fast` 表示这次没调 LLM——
            # 底栏必须说清楚，否则「100% 可信度」会被读成「也逐句核过」
            "verification_route": result.get("verification_route"),
            "status": result.get("status"),
            "retries": result.get("retries", 0),
            "attempts": result.get("attempts", []),
            "chunks": [
                {
                    # 不再截到 200 字：SSE 的 draft/final 发的是全文（_shape_chunks），
                    # 两条通路口径不一致时，任何「拿 REST 片段去复核答案」的工具
                    # 都会看到半截证据、得出不同的校验结论（ADR-053 的实测）
                    "text": c.get("text", ""),
                    "source": c.get("source", ""),
                    # 原为 c.get("score", 0)：key 存在但值为 None 时照样返回 None，
                    # 前端 (null * 100) = NaN → 显示 "NaN%"。改为显式 null，语义透明
                    "score": c.get("score"),
                    "from": c.get("from", ""),
                    "matched_by": c.get("matched_by", []),
                }
                for c in result.get("chunks", [])
            ],
            "warning": result.get("warning"),
            "is_refusal": result.get("is_refusal", False),
            "refusal_reason": result.get("refusal_reason", ""),
            # 逐条断言的判定：前端据此区分「部分覆盖（有依据+有推测）」
            # 与「低可信（整体都不牢）」——只看一个 0.5 的数字分不出来
            "claim_verdicts": [
                {"claim": v.get("claim", ""), "verdict": v.get("verdict", "")}
                for v in result.get("verdicts", [])
            ],
            "hallucinations": [
                {"claim": h.get("claim", ""), "reason": h.get("reason", ""), "verdict": h.get("verdict", "")}
                for h in result.get("hallucinations", [])
            ],
            "query_time_ms": result.get("query_time_ms", 0),
            # ---- 缓存 ----
            # 命中时 query_time_ms 仍是**原始**计算成本（缓存不该让耗时指标变漂亮），
            # 这次实际花的时间在 cache_served_ms。前端口径：主数字用 served，
            # 原始成本放在 tooltip 里，两个数都不藏。
            "cached": bool(result.get("cached", False)),
            "cache_age_ms": result.get("cache_age_ms"),
            "cache_served_ms": result.get("cache_served_ms"),
            "cache_original_query_time_ms": result.get("cache_original_query_time_ms"),
            "cache_ttl_s": result.get("cache_ttl_s", 0),
            "cache_reason": result.get("cache_reason"),
        }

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

        # 用异步管道：MiniRAG 检索是同步阻塞的，管道内部已丢进线程池，
        # 不会像原实现那样把整个事件循环卡住
        result = await pipeline.aquery(
            req.question,
            top_k=req.top_k,
            use_rerank=req.high_precision,
            use_cache=req.use_cache,
            verify_routing=req.verify_routing,
            cite_align=req.verify_cite_align,
        )
        return {"code": 200, "data": _shape_query_payload(result, req, req.high_precision)}

    @app.post("/api/kb/{kb_id}/query/stream")
    async def query_kb_stream(
        kb_id: str,
        req: QueryRequest,
        request: Request,
        user: User = Depends(get_current_user),
    ):
        """
        流式查询（SSE）。

        事件协议（按到达顺序）：

          event: step    {key,title,status,detail,elapsedMs}
                         思考链的阶段进度

          event: step    key=cache（仅缓存命中时）
                         命中缓存：这一条不是现跑的，只有这一个 step，
                         带 age（缓存年龄）与 served（本次耗时）

          event: answer  kind=draft
                         生成完成、校验尚未开始的**未校验**答案。
                         带 answer / chunks / chars / cites / elapsedMs。
                         前端收到即开始打字机渲染，可信度位置显示「校验中」。

          event: answer  kind=verified
                         校验结论：faithfulness / passed / is_refusal /
                         hallucinations / verdicts / method。
                         前端只更新结论性元素，不动已经渲染的正文。

          event: final   data=<与 /query 完全一致的 data>
                         最终结果（含 attempts / trace / 最终 status）

          event: error   {message}

        为什么答案要分两次发：
          生成到校验之间有 ~800ms 空窗，这段时间正文早已写完、引用也已确定，
          压着不发只是让用户盯着转圈。先发 draft 让用户提前读到内容，
          校验结果补上即可——感知延迟从 1.6s 降到 0.8s，算力一分没省但体感翻倍。

        为什么不推 token：
          前半段（检索/重排）是离散阶段，天然适合步骤事件；
          而 token 级流式必须改生成器的调用方式，且会把「校验」变成
          边生成边校验，反而失去「整段可用」的语义。ADR-039 记了这条取舍。
        """
        check_kb_access(kb_id, user, "query")
        kb_manager.record_query(kb_id)

        pipeline = kb_manager.get_query_pipeline(kb_id)
        if pipeline is None:
            raise HTTPException(
                status_code=404,
                detail="知识库引擎未初始化，请先上传文档"
            )

        # 步骤回调与 HTTP 响应解耦：管道只管 put，读端按自己的节奏 yield。
        # 这样即使前端读得慢，也不会阻塞检索线程。
        queue: asyncio.Queue = asyncio.Queue()

        def on_step(step: dict) -> None:
            queue.put_nowait({"type": "step", **step})

        def on_answer(payload: dict) -> None:
            queue.put_nowait({"type": "answer", **payload})

        async def run_pipeline() -> None:
            try:
                result = await pipeline.aquery(
                    req.question,
                    top_k=req.top_k,
                    use_rerank=req.high_precision,
                    on_step=on_step,
                    on_answer=on_answer,
                    use_cache=req.use_cache,
                    verify_routing=req.verify_routing,
                    cite_align=req.verify_cite_align,
                )
                queue.put_nowait(
                    {
                        "type": "final",
                        "data": _shape_query_payload(result, req, req.high_precision),
                    }
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                # 异常必须在流里说清楚：HTTP 200 的 SSE 流里抛 500 是做不到的
                queue.put_nowait({"type": "error", "message": f"{type(e).__name__}: {e}"})
            finally:
                queue.put_nowait(None)  # 结束哨兵

        task = asyncio.create_task(run_pipeline())

        async def event_gen():
            # 首字节立刻下发：让浏览器尽快把响应头交出来，避免看起来「没反应」
            yield ": connected\n\n"
            from .logging_config import get_logger

            log = get_logger()
            t0 = time.monotonic()
            steps = 0
            first_answer_ms = None
            reason = "completed"
            try:
                while True:
                    if await request.is_disconnected():
                        reason = "client_disconnect"
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"  # 心跳：防反代 60s 空闲断开
                        continue
                    if item is None:
                        break
                    if item.get("type") == "step":
                        steps += 1
                    elif item.get("type") == "answer" and item.get("kind") == "draft":
                        # 首答可见时刻：这次改造的核心指标，必须落在日志里
                        if first_answer_ms is None:
                            first_answer_ms = int((time.monotonic() - t0) * 1000)
                    yield (
                        f"event: {item['type']}\n"
                        f"data: {_json.dumps(item, ensure_ascii=False)}\n\n"
                    )
            finally:
                # 前端点了「停止」→ 连接断开 → 这里取消管道，
                # 而不是让它在后台把整条链路跑完再把结果丢掉
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001 — 管道异常已通过 error 事件送出
                    pass
                # 注意：访问日志里 /query/stream 的耗时是**首字节时间**（响应头一发出就记），
                # 不是整条链路耗时。真实总耗时只看这一行，两者不要混着比。
                log.info(
                    "[stream] {} 结束：{} 步骤 {} 个 首答 {}ms 总耗时 {}ms",
                    kb_id,
                    reason,
                    steps,
                    first_answer_ms if first_answer_ms is not None else "-",
                    int((time.monotonic() - t0) * 1000),
                )

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                # nginx / 某些反代会攒满缓冲区才发，SSE 会变成「最后一起到达」
                "X-Accel-Buffering": "no",
            },
        )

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

        result = await engine.aquery(req.question, mode=req.mode)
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

    # ==================== 答案缓存（可观测 / 可清空）====================
    #
    # 这两个接口不是「顺手加的调试口」，它们各有明确用途：
    #   stats —— 命中率是缓存唯一的体检指标。看不到命中率，就不知道这层有没有用，
    #            也不知道 TTL 该调长还是调短。
    #   clear —— 门禁脚本（verify_progressive / verify_cache）需要一个确定性的起点：
    #            带着缓存跑「正文早于可信度」，量到的必然是两个事件同时到达。
    #            生产上批量导完文档也可以立刻刷一次，不用等 TTL。

    def _cache_guard(user: User) -> None:
        if _auth_mgr and not _auth_mgr.check_permission(user, "manage_users"):
            raise HTTPException(status_code=403, detail="无权管理答案缓存")

    @app.get("/api/cache/stats")
    async def cache_stats(user: User = Depends(get_current_user)):
        _cache_guard(user)
        return {"code": 200, "data": kb_manager.cache_stats()}

    @app.post("/api/cache/clear")
    async def cache_clear(
        body: Optional[dict] = None,
        user: User = Depends(get_current_user),
    ):
        """清空缓存；带 kb_id 时只清该库。"""
        _cache_guard(user)
        kb_id = (body or {}).get("kb_id")
        cleared = kb_manager.clear_answer_cache(kb_id)
        return {"code": 200, "data": {"cleared": cleared, "kb_id": kb_id}}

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

        # 检查重复用户
        if _auth_mgr.get_user(req.user_id) is not None:
            raise HTTPException(status_code=409, detail="用户 ID 已存在")

        new_user = User(
            req.user_id, req.name, role,
            department=req.department,
            hashed_password=hash_password(req.password),
        )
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

        def _eval_write_guard(user: User) -> None:
            """评测写操作需要 admin/manager。"""
            if user.role not in (Role.ADMIN, Role.MANAGER):
                raise HTTPException(status_code=403, detail="需要 admin 或 manager 角色")

        @app.post("/api/eval/questions")
        async def add_eval_question(
            req: EvalQuestionRequest,
            user: User = Depends(get_current_user),
        ):
            _eval_write_guard(user)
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
            user: User = Depends(get_current_user),
        ):
            questions = eval_platform.list_questions(category, difficulty)
            return {"code": 200, "data": questions}

        @app.get("/api/eval/questions/stats")
        async def get_eval_stats(user: User = Depends(get_current_user)):
            stats = eval_platform.get_question_count()
            return {"code": 200, "data": stats}

        @app.delete("/api/eval/questions/{qid}")
        async def delete_eval_question(
            qid: str,
            user: User = Depends(get_current_user),
        ):
            _eval_write_guard(user)
            ok = eval_platform.remove_question(qid)
            if not ok:
                raise HTTPException(status_code=404, detail="题目不存在")
            return {"code": 200, "message": "已删除"}

        @app.post("/api/eval/run")
        async def run_eval(
            req: RunEvalRequest,
            user: User = Depends(get_current_user),
        ):
            # 评测会大量调用 LLM，必须限权，防止任意用户刷爆账单
            _eval_write_guard(user)
            report = eval_platform.run_eval(
                experiment_name=req.experiment_name,
                kb_id=req.kb_id,
                question_ids=req.question_ids,
            )
            if "error" in report:
                raise HTTPException(status_code=400, detail=report["error"])
            return {"code": 200, "data": report}

        @app.get("/api/eval/reports")
        async def list_reports(user: User = Depends(get_current_user)):
            reports = eval_platform.list_reports()
            return {"code": 200, "data": reports}

        @app.get("/api/eval/reports/{report_name}")
        async def get_report(
            report_name: str,
            user: User = Depends(get_current_user),
        ):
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
        # get_engine 首次调用会校准 doc_count/chunk_count（历史库里那些 0 就是
        # 因为从没回写过），所以要在它之后重新读一次元数据，否则拿到的是校准前的旧值。
        kb = kb_manager.get_kb(kb_id) or kb
        stats = kb_manager.get_usage_stats(kb_id) or stats

        doc_count = kb.get("doc_count", 0)
        query_count = stats.get("query_count", 0)
        # 优先取 BM25 实际片段数：它和检索侧同源，不会出现"元数据说有片、实际检索不到"
        chunk_count = kb.get("chunk_count", 0)
        if engine is not None:
            try:
                chunk_count = engine.bm25.chunk_count or chunk_count
            except Exception:
                pass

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

    # ==================== 前端托管（必须最后注册）====================
    # 兜底路由 `/{path}` 会吃掉所有未被 API 命中的路径，
    # 因此必须在全部 API 路由注册完之后再挂，否则接口会被 index.html 覆盖。
    if _settings.serve_frontend:
        from .static_site import mount_spa

        mount_spa(app, _settings.frontend_dist)

    return app


# ============================================================================
# 快捷启动
# ============================================================================

def run_server(host: str = "0.0.0.0", port: int = None):
    """一键启动服务器（含 JWT 鉴权 + 评测平台）"""
    import uvicorn
    import os
    import asyncio

    _settings = get_settings()
    if port is None:
        port = _settings.port
    host = host or _settings.host

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(project_root)

    # ---------- 启动自检：把"静默失败"变成启动日志里的红字 ----------
    from .preflight import run_preflight, format_report

    report = run_preflight(_settings)
    print(format_report(report))
    if report["state"] == "not_ready":
        print("  [警告] 存在硬故障，服务仍会启动但不应对外提供流量\n")

    # ---------- 工作目录引导（第一步：落种子快照，必须在加载数据之前）----------
    from .bootstrap import bootstrap_workspace

    boot = bootstrap_workspace(_settings)
    if boot["action"] != "skip":
        print(f"  数据引导: {boot['action']} — {boot['detail']}")

    kb_mgr = KnowledgeBaseManager(_settings.working_dir)

    # 第二步：没有快照时才现场导入（此时 kb_mgr 才存在）
    boot = bootstrap_workspace(_settings, kb_mgr)
    if boot["action"] == "import_started":
        print(f"  数据引导: 后台导入样例文档 — {boot['detail']}")

    # 后台预热引擎：把 embedding 加载挪出首个请求（否则首次提问会卡住事件循环）
    from .bootstrap import warm_engines

    warm_engines(kb_mgr)

    auth_mgr = MultiTenantManager()

    from .eval_platform import EvalPlatform
    eval_platform = EvalPlatform(kb_manager=kb_mgr, eval_dir="./eval_data")
    # 初始化演示评测题
    if eval_platform.get_question_count()["total"] == 0:
        eval_platform.seed_demo_questions()

    app = create_app(kb_manager=kb_mgr, auth_mgr=auth_mgr, eval_platform=eval_platform)
    print(f"  运行环境: {_settings.app_env}")
    print(f"  鉴权模式: JWT Bearer Token")
    print(f"  演示账号: admin / zhangsan / lisi  (密码 = DEMO_PASSWORD；未设置则见上方随机密码)")
    print(f"  评测题目: {eval_platform.get_question_count()['total']} 题")
    print(f"  API 文档: http://localhost:{port}/docs")
    print(f"  登录接口: POST /api/auth/login")
    print(f"  健康检查: http://localhost:{port}/api/health")

    # nest_asyncio 打过补丁的 asyncio.run() 不支持 uvicorn 传入的 loop_factory
    # 绕过 uvicorn.run()，直接用事件循环启动 Server.serve()
    # （uvicorn 内部 asyncio_run → asyncio.run，各处引用已固化，无法 monkey-patch）
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    # 启动预热 LLM 客户端：AsyncOpenAI 冷构造约 1.1s（首次导入子模块 + 建传输层），
    # 拖到第一次提问就变成「检索转圈 1.9s、耗时写 743ms」的假账。
    # 必须在 serve() 用的同一个循环里建，否则缓存落不到这个循环上。
    try:
        from .engine import awarm_llm_client

        loop.run_until_complete(asyncio.wait_for(awarm_llm_client(), timeout=10))
        print("  LLM 客户端预热完成")
    except Exception as e:  # noqa: BLE001 — 没配 Key / 网络不通都不该拦启动
        print(f"  [警告] LLM 客户端预热失败（不影响启动，首次提问会补建）：{e}")

    loop.run_until_complete(server.serve())
