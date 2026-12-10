"""
集中式配置层（pydantic-settings 强类型）

设计目标：
  1. 所有环境变量在此一处定义、校验，杜绝 os.getenv 散落各处
  2. 启动即校验必填项（如 JWT_SECRET / OPENAI_API_KEY），避免运行到一半才炸
  3. 本地开发读 .env；生产（Render 等）直接注入环境变量，无需 .env 文件
  4. .env.example 作为模板入库，真实 .env 永不入库

配置优先级（pydantic-settings 默认）：
  环境变量 > .env 文件 > 代码默认值
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 项目根目录（src/ 的上一级）
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """应用全局配置。所有字段均可通过同名环境变量覆盖。"""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # 忽略无关环境变量
    )

    # ---------- 运行模式 ----------
    app_env: Literal["local", "production"] = Field(
        default="local",
        description="运行环境：local 允许 .env 与宽松 CORS；production 强制安全校验",
    )
    debug: bool = Field(default=False, description="是否开启调试日志")

    # ---------- 服务 ----------
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000, ge=1, le=65535)

    # ---------- 安全（生产必填）----------
    jwt_secret: str = Field(
        default="",
        description="JWT 签名密钥，生产环境必填，至少 32 字符",
    )
    jwt_algorithm: str = Field(default="HS256")
    access_token_expire_minutes: int = Field(default=60 * 24, ge=1)

    # ---------- CORS ----------
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        description="允许的来源，逗号分隔。生产环境必须显式配置，禁止 *",
    )

    # ---------- LLM ----------
    openai_api_key: str = Field(default="", description="LLM API Key，生产必填")
    openai_api_base: str = Field(default="https://api.deepseek.com/v1")
    llm_model: str = Field(default="deepseek-chat")

    # ---------- Embedding ----------
    # 中文场景必须用中文向量模型：
    #   all-MiniLM-L6-v2 是英文模型，实测对「研发部 vs 运维部」这类近义实体
    #   几乎无区分力（0.789 vs 0.736），只能靠 BM25 兜底。
    #   bge-small-zh-v1.5 是中文专用（512 维，约 95MB），CPU 上毫秒级。
    embedding_model: str = Field(default="BAAI/bge-small-zh-v1.5")
    embedding_dim: int = Field(default=512, gt=0)

    # ---------- 数据 ----------
    working_dir: str = Field(default="./kb_data", description="知识库数据根目录")

    # ---------- 部署 ----------
    frontend_dist: str = Field(
        default="./frontend/dist",
        description=(
            "前端构建产物目录。存在则由后端同域托管（单服务部署）；"
            "不存在则跳过，开发时由 vite dev server 提供页面"
        ),
    )
    serve_frontend: bool = Field(
        default=True,
        description="是否由后端托管前端。纯 API 部署（前端在 CDN）时设为 False",
    )
    bootstrap_demo: bool = Field(
        default=True,
        description=(
            "空数据目录时自动创建演示知识库并导入 kb_samples 样例文档。"
            "免费平台没有持久磁盘，重启即清空，这项保证「点开就有内容」"
        ),
    )
    demo_seed_dir: str = Field(
        default="./seed_kb_data",
        description=(
            "预建索引快照目录。存在则直接复制到工作目录（零 LLM 调用、零等待），"
            "比现场导入快得多；镜像里通过 COPY seed_kb_data /app/seed_kb_data 提供"
        ),
    )
    demo_password: str = Field(
        default="",
        description=(
            "演示账号（admin/zhangsan/lisi）的密码。"
            "local 默认 demo1234；production 未设置时自动生成随机密码并打印到启动日志，"
            "避免公网链接 + 固定密码 = 谁都能进管理后台"
        ),
    )

    # ---------- 切片（真正传给 MiniRAG 构造函数，不再是摆设）----------
    # 中文场景的经验值：1 token ≈ 1.5 个汉字，400 token ≈ 600 字。
    # 原来是 1200 token（≈1800 字），一篇 3000 字文档只切出 1~2 块，
    # 检索命中「整篇都命中」，粒度比 BM25 的 300 字粗一个数量级，
    # 两路融合就失去意义（实测：3 篇文档只切出 4 个 chunk）。
    chunk_token_size: int = Field(
        default=400, ge=100, le=8000,
        description="MiniRAG chunk_token_size：切片长度(token)，中文建议 300~500",
    )
    chunk_overlap_token_size: int = Field(
        default=60, ge=0, le=1000,
        description="MiniRAG chunk_overlap_token_size：切片重叠(token)",
    )
    bm25_chunk_chars: int = Field(
        default=300, ge=80, le=2000,
        description="BM25 关键词索引用的字符级切片长度",
    )
    bm25_chunk_overlap: int = Field(default=60, ge=0, le=500)

    # ---------- 检索 ----------
    retrieve_top_k: int = Field(default=6, ge=1, le=50, description="最终送进 LLM 的片段数")
    recall_multiplier: int = Field(default=4, ge=2, le=20, description="召回阶段相对 top_k 的倍数")
    rrf_k: int = Field(default=60, ge=1, description="RRF 平滑常数")
    graph_weight: float = Field(default=0.6, ge=0.0, le=1.0, description="图/语义路权重")
    bm25_weight: float = Field(default=0.4, ge=0.0, le=1.0, description="关键词路权重")

    # ---------- 重排序（可关闭；关闭=纯 RRF）----------
    rerank_allowed: bool = Field(
        default=True,
        description=(
            "是否允许按需加载重排模型。True 时请求可临时开启高精度重排（懒加载）；"
            "False 表示这台机器不装载该模型（如 512MB 免费实例），开关会直接降级为纯 RRF"
        ),
    )
    rerank_enabled: bool = Field(
        default=False,
        description=(
            "默认是否对每次查询都重排（全局默认值）。"
            "免费部署内存紧张时保持 False，由请求级 high_precision 开关临时开启"
        ),
    )
    rerank_model: str = Field(default="BAAI/bge-reranker-base")
    rerank_recall_cap: int = Field(default=20, ge=1, le=100, description="送进重排器的候选上限")

    # ---------- 答案缓存 ----------
    # 只缓存「校验通过且非拒答」的答案（见 src/answer_cache.py 与 ADR-050）。
    # TTL 取 2 小时：企业问答的高频问题是「同一批人反复问同一件事」
    # （薪资规则、报销标准、制度条款），它们的正确前提是「文档没改」，
    # 而文档改没改由指纹判断，不靠 TTL。TTL 更短只是在浪费命中率。
    answer_cache_enabled: bool = Field(
        default=True,
        description="是否启用答案缓存（相同问题在 TTL 内复用已校验结果）",
    )
    answer_cache_ttl_s: int = Field(
        default=7200, ge=0, le=86400, description="缓存有效期（秒），默认 2 小时"
    )
    answer_cache_max_entries: int = Field(
        default=256, ge=1, le=10000,
        description=(
            "缓存条目上限（LRU 淘汰）。单条约 3~8KB，256 条约 1~2MB，"
            "对 512MB 免费实例也是可接受的内存占用"
        ),
    )

    # ---------- 校验 / 重检索 ----------
    grounding_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    grounding_use_llm: bool = Field(default=True, description="用 LLM 做 NLI 判定；关闭则退化为规则校验")
    grounding_max_claims: int = Field(default=12, ge=1, le=50, description="单次校验最多判定的 claim 数")
    verify_routing_enabled: bool = Field(
        default=False,
        description=(
            "校验分流：整段答案不含数字/标识符/方向词时走规则快校，省掉一次 LLM 调用（~800ms）。"
            "**默认关闭**，两个原因（ADR-051 / ADR-056）："
            "（1）本语料答案几乎都带数字，实测 10 题 0 触发；"
            "（2）`_rule_verify` 不经过引用对齐、也不经过实体比对，打开等于把校验强度降一档。"
            "引用对齐判失败的断言已被阻断回 NLI，但 align 没跑时没有这层保护。"
        ),
    )
    verify_router_min_coverage: float = Field(
        # 必须与 src/claim_router.py 的 DEFAULT_MIN_COVERAGE 一致
        # （tests/test_claim_router.py::test_config_matches_module_default 锁住）。
        # 曾经这里写 1.0、模块写 0.8：门禁脚本直接调 route() 用 0.8，
        # 线上经 settings 装配用 1.0 —— 同一个功能两套口径，测的和跑的不是一回事。
        # 1.0 还等于「逐字覆盖率必须满分才准走快校」，中文重述几乎不可能满足，
        # 等于把这条路径配成永不触发。
        default=0.8, ge=0.0, le=1.0,
        description=(
            "规则快校的关键词覆盖率下限（字符二元组）。实测正常重述 0.90~1.00、"
            "被换掉一个人名 0.71，0.8 落在两者之间。调低会漏判短名词替换"
            "（这类漏判由实体比对兜底，见 ADR-054），调高会让中文重述全部回 NLI"
        ),
    )
    verify_cite_align_enabled: bool = Field(
        default=True,
        description=(
            "引用对齐：每条断言都落在它自己标注的 [n] 引用片段上、数字与方向都一致时，"
            "跳过 LLM 校验（~800ms）。这是唯一能在这套数字密集语料上省下 NLI 的路（ADR-052）；"
            "关掉即回到「所有断言都进 NLI」"
        ),
    )
    verify_cite_align_min_coverage: float = Field(
        default=0.85, ge=0.0, le=1.0,
        description=(
            "引用对齐的内容覆盖率下限。0.9 太严（表格被口述成句子时覆盖率约 0.84，"
            "正确断言会被拦下），0.8 以下开始放过「改一个词」。"
            "数字另有硬门槛，不依赖这个值"
        ),
    )
    verify_entity_align_enabled: bool = Field(
        default=True,
        description=(
            "实体级比对：断言里的机构/部门名必须在被引片段里出现，"
            "并用序列差分抓「同一位置换了个名字」（ADR-054）。"
            "覆盖率对长句换名的占比不敏感（27 个二元组错 2 个仍是 0.926），"
            "数字门槛也拦不住。关掉即回到 ADR-052 的三条判据"
        ),
    )
    verify_entity_alias_file: str = Field(
        default="",
        description=(
            "实体别名表 JSON（{\"groups\": [[\"全称\",\"简称\"], ...]}）的路径。"
            "留空用内置的样例语料别名；别名只做放宽——加别名不会让一条本来能过的断言变成不过"
        ),
    )
    query_max_retries: int = Field(default=1, ge=0, le=3, description="校验不通过后的重检索次数")
    # ---------- 限流 ----------
    rate_limit_per_minute: int = Field(default=30, ge=1)

    # ---------- 上传 ----------
    max_upload_mb: int = Field(default=50, ge=1, description="单文件上传大小上限(MB)")
    allowed_extensions: str = Field(
        default=".txt,.md,.markdown,.csv,.json,.pdf,.docx,.pptx",
        description="允许上传的文件扩展名，逗号分隔",
    )

    # ---------- 派生属性 ----------
    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_extension_set(self) -> set[str]:
        return {e.strip().lower() for e in self.allowed_extensions.split(",") if e.strip()}

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    # ---------- 校验 ----------
    @field_validator("jwt_secret")
    @classmethod
    def _check_jwt_secret(cls, v: str) -> str:
        # 本地开发允许空（会自动生成临时密钥并告警），生产强制校验见 model_validator
        if v and len(v) < 32:
            raise ValueError("JWT_SECRET 至少 32 个字符")
        return v

    @field_validator("cors_origins")
    @classmethod
    def _check_cors(cls, v: str) -> str:
        if v.strip() == "*":
            raise ValueError("CORS_ORIGINS 禁止配置为 *，请显式列出来源")
        return v

    @model_validator(mode="after")
    def _validate_production(self) -> "Settings":
        if self.is_production:
            if not self.jwt_secret:
                raise ValueError("生产环境必须设置 JWT_SECRET")
            if not self.openai_api_key:
                raise ValueError("生产环境必须设置 OPENAI_API_KEY")
        return self


@lru_cache
def get_settings() -> Settings:
    """单例配置。首次调用时读取并校验，后续复用。"""
    return Settings()


# 本地开发兜底密钥（仅 local 模式，且未配置时使用）
def get_jwt_secret(settings: Settings | None = None) -> str:
    s = settings or get_settings()
    if s.jwt_secret:
        return s.jwt_secret
    if s.is_production:
        raise RuntimeError("生产环境 JWT_SECRET 不可为空")
    # local 模式：固定开发密钥，保证重启后 token 仍有效
    return "dev-only-insecure-secret-change-me-please-32chars"
