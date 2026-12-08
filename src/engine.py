"""
============================================================================
引擎层：封装 MiniRAG 图索引管线
============================================================================

职责：把 MiniRAG 的底层能力封装成统一接口。
上游模块只调这一层，不直接碰 MiniRAG 源码。

MiniRAG 提供（我复用的）：
  - 文档解析：TXT / Markdown → 语义切片 → 异构图索引
  - 实体提取 + 图构建
  - 拓扑增强检索：在图结构上做多跳检索

LLM: DeepSeek API（OpenAI 兼容）
Embedding: HuggingFace 本地模型（sentence-transformers/all-MiniLM-L6-v2）

关键适配：
  MiniRAG 的 openai_complete 在实体提取时设 response_format="json"，
  走 beta.chat.completions.parse API。DeepSeek 对此支持不完整。

  本模块自定义 deepseek_complete，关闭 JSON 强制模式，
  用提示词引导 LLM 输出 MiniRAG 分隔符格式，兼容 DeepSeek。
============================================================================
"""

import os
import sys
import time
import asyncio
import weakref
from typing import List, Optional, Dict, Any
from pathlib import Path

# nest_asyncio: 历史遗留的全局补丁，为兼容原 uvicorn 启动方式而保留。
# TODO(并发阶段): 改用 run_in_executor + 原生 uvicorn.run 后移除此补丁，
# 全局 apply() 会污染整个进程的事件循环语义，生产环境不应保留。
import nest_asyncio
nest_asyncio.apply()

# 集中式配置（替代散落的 os.getenv，启动即校验）
from .config import get_settings
from .logging_config import get_logger

logger = get_logger()

# BM25 关键词索引（持久化 + 缓存）
from .rag.bm25_store import Bm25Store
from .rag.chunking import TextChunker

# MiniRAG 底座
from minirag import MiniRAG, QueryParam
from minirag.utils import EmbeddingFunc

# HuggingFace 本地 Embedding（无需 API Key）
from transformers import AutoModel, AutoTokenizer
from minirag.llm.hf import hf_embed


# 注意：openai 必须在这里导入，不能留在 _get_async_client() 里懒加载。
# SDK 首次导入在 Windows 上约 1 秒，而第一次调用发生在**事件循环内部**：
# 那一秒里 SSE 的「检索已完成」事件已经进队但发不出去，前端看到的是
# 「检索中转圈 1.9 秒，最后提示耗时 744ms」——步骤耗时和体感对不上。
# 放到模块导入期，这 1 秒挪到启动阶段，用户提问时就是热的。
from openai import AsyncOpenAI


# ============================================================================
# LLM 客户端复用
# ============================================================================

# 原实现每次 LLM 调用都新建 AsyncOpenAI，等于每次请求都新建连接池，
# 高并发下既浪费 TCP/TLS 握手，也容易触发服务端连接数限制。
#
# 但不能简单做成全局单例：httpx 的 AsyncClient 绑定事件循环，
# 本模块同时存在「FastAPI 主循环」和「脚本 asyncio.run 的新循环」两条路径，
# 跨循环复用同一个 client 会抛 "attached to a different loop"。
# 所以按事件循环做缓存——同一循环内复用连接池，跨循环各用各的。
#
# 缓存键必须是 loop 对象本身（弱引用），不能用 id(loop)：
# id 是内存地址，事件循环被回收后地址会被新循环复用，于是新循环会命中
# 一个已关闭的 client，报 "Event loop is closed"。脚本里连续 asyncio.run
# 很容易踩到，故改用 WeakKeyDictionary（loop 回收后条目自动消失）。
_clients: "weakref.WeakKeyDictionary[Any, tuple]" = weakref.WeakKeyDictionary()
_clients_no_loop: Dict[str, tuple] = {}   # 无运行循环时（极少）的兜底槽
_MAX_CLIENT_CACHE = 8


def _build_async_client(conf: tuple):
    """真正构造客户端（同步、慢，第一次约 1.1 秒）。只在工作线程里调用。"""
    return AsyncOpenAI(
        api_key=conf[0],
        base_url=conf[1],
        timeout=60.0,
        max_retries=2,
    )


def _get_async_client():
    """获取当前事件循环绑定的 AsyncOpenAI 客户端（按循环缓存）。同步版，脚本用。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    settings = get_settings()
    conf = (settings.openai_api_key, settings.openai_api_base)

    if loop is not None:
        cached = _clients.get(loop)
        if cached and cached[1] == conf:
            return cached[0]
    else:
        cached = _clients_no_loop.get("default")
        if cached and cached[1] == conf:
            return cached[0]

    client = _build_async_client(conf)
    if loop is not None:
        if len(_clients) >= _MAX_CLIENT_CACHE:
            _clients.clear()  # 防止长期运行累积已关闭循环的客户端
        _clients[loop] = (client, conf)
    else:
        _clients_no_loop["default"] = (client, conf)
    return client


async def _aget_async_client():
    """
    异步版：首次构造丢到线程里做，不占事件循环。

    为什么必须这样——实测（脚本 scripts/probe_sse_timing.py）：
      AsyncOpenAI() 冷启动构造约 **1114ms**，而这行代码跑在事件循环里、
      且发生在「检索已完成」这个 SSE 事件已经入队之后：
        前端收到检索成功事件比后端记录的时刻晚了 1.15s，
        思考链最终显示「检索 743ms」，用户实际盯着转圈 1.9s。
      步骤耗时与体感对不上，等于思考链在撒谎。

    放线程里之后，这 1.1 秒变成「生成步骤的耗时」（诚实，且会计入 elapsedMs），
    事件队列也不会被堵住。再配合启动期预热（awarm_llm_client），
    正常用户的第一次提问连这 1.1 秒都不用等。
    """
    loop = asyncio.get_running_loop()
    settings = get_settings()
    conf = (settings.openai_api_key, settings.openai_api_base)

    cached = _clients.get(loop)
    if cached and cached[1] == conf:
        return cached[0]

    client = await asyncio.to_thread(_build_async_client, conf)
    if len(_clients) >= _MAX_CLIENT_CACHE:
        _clients.clear()
    _clients[loop] = (client, conf)
    return client


async def awarm_llm_client() -> None:
    """
    启动预热：在服务真正开始接流量前把 LLM 客户端建好。

    必须在**服务用的那个事件循环**里调用（按循环缓存），
    否则建好的客户端会落在另一个循环的槽位上，请求时还是要重建。
    """
    await _aget_async_client()


# ============================================================================
# DeepSeek 兼容的 LLM 完成函数
# ============================================================================

async def deepseek_complete(
    prompt,
    system_prompt=None,
    history_messages=None,
    keyword_extraction=False,
    **kwargs,
):
    """
    替代 MiniRAG 默认 openai_complete 的 DeepSeek 适配版。

    与 openai_complete 的区别：
      - 实体提取时 不 设 response_format="json"
      - 不 走 beta.chat.completions.parse（DeepSeek 不支持）
      - 全部走标准 chat.completions.create
      - 实体提取时在 prompt 末尾追加格式强制指令

    签名保持和 minirag.llm.openai.openai_complete 一致，
    确保能作为 drop-in replacement 传入 MiniRAG(llm_model_func=...)
    """
    if history_messages is None:
        history_messages = []

    # 从 MiniRAG 内部 config 读模型名
    model = kwargs["hashing_kv"].global_config["llm_model_name"]

    # 复用当前事件循环的客户端（原实现每次调用都新建，浪费连接池）
    # 用异步版：首次构造 1.1 秒不能压在事件循环上（建库时同样会堵住查询）
    client = await _aget_async_client()

    # 构建消息
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.extend(history_messages)

    # === 实体提取时的格式强化 ===
    # DeepSeek 适配核心：不靠 API 层 response_format，而靠 system prompt 强约束
    if keyword_extraction:
        system_prompt = (
            system_prompt or ""
        ) + (
            "\n\nCRITICAL: You MUST respond in this EXACT format. "
            "Each entity on one line: "
            '("entity"<|>entity_name<|>entity_type<|>description)'
            "##"
            "Each relationship on one line: "
            '("relationship"<|>source<|>target<|>desc<|>keywords<|>score)'
            "##"
            "Output ONLY plain text with <|> delimiters and ## record separators. "
            'End with <|COMPLETE|>. '
            "NO markdown, NO JSON, NO code blocks. "
            "Entity names MUST be in the SAME LANGUAGE as the input text (Chinese for Chinese input)."
        )

    # === RAG 回答时的约束强化（提升并稳定可信度） ===
    # 检测是否为 RAG 最终回答（system_prompt 中包含 MiniRAG 的 rag_response 模板特征）
    is_rag_response = (
        not keyword_extraction
        and system_prompt is not None
        and ("---Role---" in system_prompt or "---Goal---" in system_prompt)
    )

    if is_rag_response:
        constraint = (
            "CRITICAL RULES:\n"
            "1. Answer ONLY using facts EXPLICITLY stated in the provided context.\n"
            "2. DO NOT perform calculations, estimations, or derivations.\n"
            "3. Quote numbers and facts EXACTLY as they appear in the context.\n"
            "4. If the context lacks the information, say so directly without guessing.\n"
            "5. Keep the response concise (under 200 words).\n\n"
        )
        system_prompt = constraint + system_prompt

    messages.append({"role": "user", "content": prompt})

    # 温度策略：实体提取 0.3 / RAG 回答 0.2（稳定可信度）/ 兜底 0.5
    if keyword_extraction:
        temperature = 0.3
    elif is_rag_response:
        temperature = 0.2
    else:
        temperature = 0.5

    # 全部走标准 create（不走 beta.parse）
    response = await client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=2048 if is_rag_response else 4096,
    )

    content = response.choices[0].message.content
    if content is None:
        return ""

    # 处理 unicode 转义
    if r"\u" in content:
        from minirag.utils import safe_unicode_decode
        content = safe_unicode_decode(content.encode("utf-8"))

    return content


# ============================================================================
# 配置
# ============================================================================

class EngineConfig:
    """
    引擎配置

    注意 chunk_size / chunk_overlap 的语义修正：
      原实现把这两个值存下来传给 rag.insert()，但 MiniRAG 的 insert() 根本没有
      切片参数——切片参数属于构造函数（chunk_token_size / chunk_overlap_token_size）。
      也就是说前端那个"切片策略配置"从来没生效过。

      现在这两个值真正传给 MiniRAG 构造函数，单位是 token。
    """

    def __init__(
        self,
        working_dir: str = "./rag_data",
        llm_model: str = None,
        llm_max_tokens: int = 32768,
        embedding_model: str = None,
        embedding_dim: int = None,
        chunk_size: int = None,
        chunk_overlap: int = None,
        bm25_chunk_chars: int = None,
        bm25_chunk_overlap: int = None,
    ):
        _settings = get_settings()
        self.working_dir = working_dir
        self.llm_model = llm_model or _settings.llm_model
        self.llm_max_tokens = llm_max_tokens

        # MiniRAG 切片（token）
        self.chunk_size = chunk_size if chunk_size is not None else _settings.chunk_token_size
        self.chunk_overlap = (
            chunk_overlap if chunk_overlap is not None else _settings.chunk_overlap_token_size
        )

        # BM25 切片（字符）
        self.bm25_chunk_chars = bm25_chunk_chars or _settings.bm25_chunk_chars
        self.bm25_chunk_overlap = (
            bm25_chunk_overlap
            if bm25_chunk_overlap is not None
            else _settings.bm25_chunk_overlap
        )

        # 本地 HuggingFace embedding 模型
        self.embedding_model = embedding_model or _settings.embedding_model
        self.embedding_dim = embedding_dim or _settings.embedding_dim


# ============================================================================
# 核心引擎
# ============================================================================

class RAGEngine:
    """
    MiniRAG 封装层

    使用方式：
        engine = RAGEngine(EngineConfig(working_dir="./kb_1"))
        engine.index_text("这是一篇文档的完整文本内容...")
        result = engine.query("文档里讲了什么？")
    """

    def __init__(self, config: EngineConfig):
        self.config = config
        self._rag: Optional[MiniRAG] = None
        self._tokenizer = None
        self._embed_model = None
        self._indexed_count: int = 0

        # BM25 关键词索引：语料与切片落盘，重启后可恢复
        # （原实现把原文只放在内存里，重启后 BM25 静默变空、检索质量下降）
        self.bm25 = Bm25Store(
            Path(config.working_dir) / "bm25",
            chunker=TextChunker(
                chunk_size=config.bm25_chunk_chars,
                overlap=config.bm25_chunk_overlap,
            ),
        )

    # ---------- 初始化 ----------

    def _get_rag(self) -> MiniRAG:
        """延迟初始化 MiniRAG 实例"""
        if self._rag is not None:
            return self._rag

        os.makedirs(self.config.working_dir, exist_ok=True)

        # 加载本地 HuggingFace Embedding 模型（首次会下载 ~80MB）
        #
        # 关键：本地缓存已有该模型时必须 local_files_only。
        # 否则 transformers 会为了校验 tokenizer_config.json 去 HEAD huggingface.co，
        # 无外网 / 墙内环境下每个文件重试 5 次、每次 10s 超时——首次查询要等 1 分钟以上。
        # 这段等待发生在事件循环里，会连带把健康检查和所有接口一起卡住。
        model_name = self.config.embedding_model
        local_only = False
        if "/" in model_name:
            hub = Path(
                os.getenv("HF_HUB_CACHE")
                or (
                    Path(os.getenv("HF_HOME", str(Path.home() / ".cache" / "huggingface")))
                    / "hub"
                )
            )
            local_only = (hub / ("models--" + model_name.replace("/", "--"))).is_dir()
        if local_only:
            # loguru 用 {} 占位符（标准 logging 才是 %s），写错会原样打印出 %s
            logger.info("Embedding 模型使用本地缓存加载（不再联网校验）: {}", model_name)

        self._tokenizer = AutoTokenizer.from_pretrained(
            model_name, local_files_only=local_only
        )
        self._embed_model = AutoModel.from_pretrained(
            model_name, local_files_only=local_only
        )

        # 创建 EmbeddingFunc
        embedding_func = EmbeddingFunc(
            embedding_dim=self.config.embedding_dim,
            max_token_size=1000,
            func=lambda texts: hf_embed(
                texts,
                tokenizer=self._tokenizer,
                embed_model=self._embed_model,
            ),
        )

        # 切片参数必须走构造函数——这是 MiniRAG 的真实 API。
        # 用 try/except 兼容旧版本（老版本不接受这两个 kwargs）。
        base_kwargs = dict(
            working_dir=self.config.working_dir,
            llm_model_func=deepseek_complete,        # ← 自定义 DeepSeek 适配
            llm_model_name=self.config.llm_model,     # "deepseek-chat"
            llm_model_max_token_size=self.config.llm_max_tokens,
            embedding_func=embedding_func,
        )
        try:
            self._rag = MiniRAG(
                **base_kwargs,
                chunk_token_size=self.config.chunk_size,
                chunk_overlap_token_size=self.config.chunk_overlap,
            )
        except TypeError:
            # 旧版 MiniRAG 没有切片参数 → 用默认值，避免启动失败
            self._rag = MiniRAG(**base_kwargs)

        return self._rag

    def warmup(self) -> None:
        """
        预热：把 embedding 权重与图存储加载进内存。

        为什么需要它：模型加载是同步阻塞的，如果等第一个用户提问时再加载，
        这 2~3 秒会卡住整个事件循环——健康检查、其他接口、SSE 的首个事件
        全都一起卡住，前端表现为「点了发送，页面完全没反应」。
        放到启动后的后台线程里做，用户第一次提问就是热的。
        """
        self._get_rag()

    # ---------- 文档索引 ----------

    def index_text(self, text: str, source_name: str = "") -> Dict[str, Any]:
        """
        索引一篇文档的文本内容

        参数:
            text: 文档全文（先读文件再传入）
            source_name: 文档名（仅用于日志）

        返回:
            {"success": True, "source": "report.txt"}
        """
        rag = self._get_rag()
        try:
            rag.insert(text)
            self._indexed_count += 1
            # 同步写入 BM25 索引（落盘，重启不丢）
            key = source_name or f"doc_{self._indexed_count}"
            chunk_count = self.bm25.add_document(key, text)
            return {
                "success": True,
                "source": source_name,
                "indexed_count": self._indexed_count,
                "bm25_chunks": chunk_count,
            }
        except Exception as e:
            return {"success": False, "source": source_name, "error": str(e)}

    def index_file(self, file_path: str) -> Dict[str, Any]:
        """
        读取文件内容并索引

        支持格式：TXT / Markdown / PDF / DOCX / PPTX
        """
        path = Path(file_path)
        if not path.exists():
            return {"success": False, "error": f"文件不存在: {file_path}"}

        suffix = path.suffix.lower()
        text = None

        # === TXT / Markdown ===
        if suffix in ('.txt', '.md', '.markdown', '.csv', '.json', '.xml', '.html', '.py', '.js', '.ts', '.yaml', '.yml', '.log'):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
            except UnicodeDecodeError:
                try:
                    with open(path, "r", encoding="gbk") as f:
                        text = f.read()
                except Exception:
                    return {"success": False, "error": f"无法读取文本编码: {file_path}"}

        # === PDF ===
        elif suffix == '.pdf':
            try:
                import PyPDF2
                reader = PyPDF2.PdfReader(str(path))
                parts = []
                for page in reader.pages:
                    page_text = page.extract_text()
                    if page_text:
                        parts.append(page_text)
                text = "\n\n".join(parts)
            except Exception as e:
                return {"success": False, "error": f"PDF 解析失败: {str(e)}"}

        # === Word ===
        elif suffix in ('.docx', '.doc'):
            try:
                from docx import Document
                doc = Document(str(path))
                parts = [p.text for p in doc.paragraphs if p.text.strip()]
                text = "\n".join(parts)
            except Exception as e:
                return {"success": False, "error": f"Word 文档解析失败: {str(e)}"}

        # === PowerPoint ===
        elif suffix == '.pptx':
            try:
                from pptx import Presentation
                prs = Presentation(str(path))
                parts = []
                for slide in prs.slides:
                    slide_text = []
                    for shape in slide.shapes:
                        if shape.has_text_frame:
                            slide_text.append(shape.text_frame.text)
                    if slide_text:
                        parts.append("\n".join(slide_text))
                text = "\n\n---\n\n".join(parts)
            except Exception as e:
                return {"success": False, "error": f"PPT 解析失败: {str(e)}"}

        else:
            # 未知格式：尝试当文本读
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
            except Exception:
                return {"success": False, "error": f"不支持的文档格式: {suffix}"}

        if not text or not text.strip():
            return {"success": False, "error": "文件内容为空"}

        return self.index_text(text, path.name)

    def index_documents(self, file_paths: List[str]) -> Dict[str, Any]:
        """
        批量索引文档

        返回:
            {"success": N, "failed": M, "details": [...], "errors": [...]}
        """
        details = []
        errors = []
        for fp in file_paths:
            result = self.index_file(fp)
            details.append(result)
            if not result.get("success"):
                errors.append(result.get("error", str(fp)))
        return {
            "success": sum(1 for d in details if d.get("success")),
            "failed": sum(1 for d in details if not d.get("success")),
            "details": details,
            "errors": errors,
        }

    # ---------- 查询 ----------

    def query(
        self,
        question: str,
        mode: str = "mini",
        top_k: int = None,
    ) -> Dict[str, Any]:
        """
        查询知识库，返回 LLM 生成的答案（同步版）

        参数:
            question: 用户问题
            mode: 检索模式
                - "mini": 图拓扑增强检索（MiniRAG 特有，适合多跳推理）
                - "light": 轻量检索
                - "naive": 朴素向量检索（兜底）
            top_k: 返回片段数（可选，底层 QueryParam 支持）

        返回:
            {"answer": "...", "mode": "mini", "status": "ok"}
        """
        rag = self._get_rag()
        import time
        start = time.time()

        try:
            param_kwargs = {"mode": mode}
            if top_k is not None:
                param_kwargs["top_k"] = top_k
            response = rag.query(question, param=QueryParam(**param_kwargs))
            answer = str(response) if not isinstance(response, str) else response
            answer = answer.replace("\n", " ").replace("\r", "")
            query_time_ms = int((time.time() - start) * 1000)

            return {
                "answer": answer,
                "mode": mode,
                "query_time_ms": query_time_ms,
                "status": "ok",
            }
        except Exception as e:
            return {
                "answer": f"查询失败: {str(e)}",
                "mode": mode,
                "query_time_ms": int((time.time() - start) * 1000),
                "status": "error",
            }

    async def aquery(
        self,
        question: str,
        mode: str = "mini",
        top_k: int = None,
    ) -> Dict[str, Any]:
        """
        查询知识库（异步版，给 FastAPI 端点用）
        """
        rag = self._get_rag()
        import time
        start = time.time()

        try:
            param_kwargs = {"mode": mode}
            if top_k is not None:
                param_kwargs["top_k"] = top_k
            response = await rag.aquery(question, param=QueryParam(**param_kwargs))
            answer = str(response) if not isinstance(response, str) else response
            answer = answer.replace("\n", " ").replace("\r", "")
            query_time_ms = int((time.time() - start) * 1000)

            return {
                "answer": answer,
                "mode": mode,
                "query_time_ms": query_time_ms,
                "status": "ok",
            }
        except Exception as e:
            return {
                "answer": f"查询失败: {str(e)}",
                "mode": mode,
                "query_time_ms": int((time.time() - start) * 1000),
                "status": "error",
            }

    # ---------- 仅检索（不生成答案，给混合检索用） ----------

    @staticmethod
    def _build_query_param(
        mode: str,
        top_k: int,
        hl_keywords: Optional[List[str]],
        ll_keywords: Optional[List[str]],
    ) -> QueryParam:
        """
        构造 QueryParam。

        hl_keywords / ll_keywords 是 MiniRAG 原生支持的字段：
        一旦传入，它就不再自己做关键词抽取，而是用我们的词走图检索。
        这正是"重检索"能真正改变召回结果的抓手。
        """
        kwargs: Dict[str, Any] = {
            "mode": mode,
            "top_k": top_k,
            "only_need_context": True,
        }
        if hl_keywords:
            kwargs["hl_keywords"] = list(hl_keywords)
        if ll_keywords:
            kwargs["ll_keywords"] = list(ll_keywords)
        return QueryParam(**kwargs)

    def retrieve(
        self,
        question: str,
        top_k: int = 10,
        mode: str = "naive",
        hl_keywords: Optional[List[str]] = None,
        ll_keywords: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        只检索，不调用 LLM 生成答案。（同步版）

        默认 mode="naive"：纯 chunk 向量检索，返回的是**原文片段**，
        可以回溯、可以引用、可以送进 NLI 校验。

        为什么不用默认的 "mini"：mini 模式内部会先让 LLM 抽关键词，
        再把图谱组织成 ```csv``` 文本返回——那是"给最终答案用的组装上下文"，
        不是可引用的原文；用它做检索通道会同时损失可回溯性和一次 LLM 调用。
        """
        rag = self._get_rag()

        try:
            raw = rag.query(
                question,
                param=self._build_query_param(mode, top_k, hl_keywords, ll_keywords),
            )
        except Exception:
            return []

        return self._parse_context(raw, mode=mode)

    async def aretrieve(
        self,
        question: str,
        top_k: int = 10,
        mode: str = "naive",
        hl_keywords: Optional[List[str]] = None,
        ll_keywords: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        只检索（异步版）。

        注意 MiniRAG 的 aquery 内部仍可能触发同步 IO，
        调用方（HybridRetriever.aretrieve）已用 to_thread 兜底。
        """
        rag = self._get_rag()

        try:
            raw = await rag.aquery(
                question,
                param=self._build_query_param(mode, top_k, hl_keywords, ll_keywords),
            )
        except Exception:
            return []

        return self._parse_context(raw, mode=mode)

    def _parse_context(self, raw_context, mode: str = "naive") -> List[Dict[str, Any]]:
        """
        解析 MiniRAG `only_need_context=True` 的返回值。

        必须按模式解析——这是之前最大的坑：
          - naive：原文片段用 "--New Chunk--" 分隔
          - light / mini：返回的是三段格式化文本
                -----Entities-----```csv...```
                -----Relationships-----```csv...```
                -----Sources-----```csv...```   ← 原文片段在 Sources 里
            其中 Sources 的列是 id,content，content 才是可引用的原文。

        旧实现只按空行 / "---" 切分，既不认 "--New Chunk--"，也不认 ```csv 围栏，
        结果把「一个 chunk 内部的小节」拆成多条：6 个 chunk 被拆成 57 条，
        边界、顺序、条数全部失真，RRF 拿着错误的 rank 排序，第一位自然是噪音。

        另外：旧实现给每条打 score = 1.0 - i*0.05 的"假分数"，
        它既不是余弦相似度也不是 BM25 分，却会被当成相关性信号，
        这里改为 None，只保留 rank —— RRF 本来就只看名次，不看分数。
        """
        import csv as _csv
        import io as _io
        import re

        text = raw_context if isinstance(raw_context, str) else str(raw_context)
        if not text or not text.strip():
            return []

        # MiniRAG 的"没检索到"占位语，不要当成片段
        if text.strip() in ("Sorry, I'm not able to provide an answer to that question.",
                            "Sorry, I'm not able to provide an answer to that question"):
            return []

        parts: List[str] = []

        if "--New Chunk--" in text:
            # ---- naive：原文 chunk，分隔符明确 ----
            parts = text.split("--New Chunk--")

        elif "-----Sources-----" in text:
            # ---- light / mini：从 Sources 的 csv 里取原文 ----
            m = re.search(
                r"-----Sources-----\s*```(?:csv)?\s*(.*?)```", text, re.DOTALL
            )
            if m:
                rows = list(_csv.reader(_io.StringIO(m.group(1).strip())))
                for row in rows:
                    if len(row) < 2:
                        continue
                    if row[0].strip().lower() in ("id", "") and row[1].strip().lower() == "content":
                        continue  # 表头
                    body = row[1] if row[1].strip() else row[-1]
                    if body.strip():
                        parts.append(body)
            else:
                parts = re.split(r"\n\s*\n|---{3,}", text)

        else:
            # ---- 兜底：老格式（纯文本 + 分隔线） ----
            cleaned = re.sub(r"-{2,}References-{2,}", "", text)
            cleaned = re.sub(r"^References\s*", "", cleaned, flags=re.MULTILINE)
            parts = re.split(r"\n\s*\n|---{3,}", cleaned)

        chunks: List[Dict[str, Any]] = []
        for i, body in enumerate(parts):
            body = (body or "").strip()
            # 过滤围栏残留、csv 表头、过短的碎片
            if len(body) <= 20:
                continue
            if body.startswith("```") and body.count("\n") <= 1:
                continue
            chunks.append(
                {
                    "text": body,
                    # 这里原本写死 "graph"，是拿通道名冒充文件名：前端引用面板上
                    # 「来源」一栏会原样显示 graph，用户无法知道内容出自哪份文档。
                    # 图谱召回的文本是跨文档拼接的，确实回溯不到单一文件，
                    # 所以留空让上层显示「未标注来源」——宁可承认没有，也不撒谎。
                    "source": "",
                    "channel_mode": mode,
                    "score": None,          # 不伪造相关性分数
                    "rank": i + 1,
                    "index": i,
                }
            )

        return chunks

    def get_documents_for_bm25(self) -> Dict[str, str]:
        """获取已索引的文档原文（BM25 语料，来自持久化存储）"""
        return self.bm25.documents()

    def remove_document(self, source_name: str) -> bool:
        """删除某文档的 BM25 索引（MiniRAG 侧不支持单文档删除）"""
        return self.bm25.remove_document(source_name)

    # ---------- LLM 调用（供生成 / 校验复用） ----------

    async def acall_llm(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.2,
        max_tokens: int = 1024,
        response_format: Optional[str] = None,
    ) -> str:
        """
        直接调用 LLM 生成补全。

        这是"统一上下文"的关键接口：生成器自己拼好 messages（只含我们检索到的片段），
        再交给这里执行。它不经过 MiniRAG 的对话逻辑，所以上下文完全可控。
        """
        client = await _aget_async_client()

        kwargs: Dict[str, Any] = {
            "model": self.config.llm_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format:
            kwargs["response_format"] = {"type": response_format}

        try:
            resp = await client.chat.completions.create(**kwargs)
        except Exception:
            # 部分模型不支持 response_format，去掉后重试一次
            if "response_format" in kwargs:
                kwargs.pop("response_format")
                resp = await client.chat.completions.create(**kwargs)
            else:
                raise

        content = resp.choices[0].message.content or ""

        if r"\u" in content:
            try:
                from minirag.utils import safe_unicode_decode

                content = safe_unicode_decode(content.encode("utf-8"))
            except Exception:
                pass

        return content

    def call_llm(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> str:
        """同步版（脚本 / 评测用）"""
        return asyncio.run(self.acall_llm(messages, temperature, max_tokens))

    # ---------- 管理 ----------

    def get_stats(self) -> Dict[str, Any]:
        """获取知识库统计信息"""
        try:
            bm25_stats = self.bm25.stats()
        except Exception:
            bm25_stats = {}
        return {
            "working_dir": self.config.working_dir,
            "llm_model": self.config.llm_model,
            "embedding_model": self.config.embedding_model,
            "indexed_count": self._indexed_count,
            "chunk_token_size": self.config.chunk_size,
            "chunk_overlap_token_size": self.config.chunk_overlap,
            "bm25": bm25_stats,
        }

    def clear(self) -> None:
        """清空当前知识库（删除索引文件）"""
        import shutil
        import time as _time
        if os.path.exists(self.config.working_dir):
            # 先强制关闭 MiniRAG 的 logger，释放 minirag.log 文件锁
            for handler in __import__('logging').getLogger().handlers[:]:
                handler.close()
            for handler in __import__('logging').getLogger('minirag').handlers[:]:
                handler.close()
            try:
                shutil.rmtree(self.config.working_dir)
            except OSError:
                # PermissionError 只是 OSError 的一种。Windows 上杀软扫描、
                # 索引服务、日志句柄都可能让 rmtree 抛 WinError 32/5 —— 都是 OSError。
                # 原先只捕 PermissionError，其余情况直接冒到 API 层变 500，
                # 用户看到的是"删除失败"而目录还在。这里统一兜住，重试一次再改名。
                _time.sleep(0.2)
                try:
                    shutil.rmtree(self.config.working_dir)
                except OSError:
                    # 删不掉就改名，不影响下次使用（旧目录名不进索引）
                    import uuid
                    bak = self.config.working_dir + f".bak_{uuid.uuid4().hex[:6]}"
                    try:
                        os.rename(self.config.working_dir, bak)
                    except Exception:
                        pass
        self._rag = None
        self._tokenizer = None
        self._embed_model = None
        self._indexed_count = 0
        # BM25 索引目录随 working_dir 一起被删了，这里同步清空内存态
        try:
            self.bm25.clear()
        except Exception:
            pass


# ============================================================================
# 工厂函数
# ============================================================================

def create_engine(working_dir: str, **kwargs) -> RAGEngine:
    """快速创建引擎实例"""
    config = EngineConfig(working_dir=working_dir, **kwargs)
    return RAGEngine(config)
