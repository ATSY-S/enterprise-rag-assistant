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
import asyncio
from typing import List, Optional, Dict, Any
from pathlib import Path

from dotenv import load_dotenv

# nest_asyncio: 允许在已运行的事件循环中嵌套调用（FastAPI 场景必须）
import nest_asyncio
nest_asyncio.apply()

# 加载 .env
load_dotenv()

# MiniRAG 底座
from minirag import MiniRAG, QueryParam
from minirag.utils import EmbeddingFunc

# HuggingFace 本地 Embedding（无需 API Key）
from transformers import AutoModel, AutoTokenizer
from minirag.llm.hf import hf_embed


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
    from openai import AsyncOpenAI

    if history_messages is None:
        history_messages = []

    # 从 MiniRAG 内部 config 读模型名
    model = kwargs["hashing_kv"].global_config["llm_model_name"]

    # API 配置（从环境变量；deepseek 兼容 openai）
    api_key = os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("OPENAI_API_BASE", "https://api.deepseek.com/v1")

    client = AsyncOpenAI(api_key=api_key, base_url=base_url)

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
    """引擎配置（从环境变量读取，也可代码覆盖）"""

    def __init__(
        self,
        working_dir: str = "./rag_data",
        llm_model: str = None,
        llm_max_tokens: int = 32768,
        embedding_model: str = None,
        embedding_dim: int = None,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
    ):
        self.working_dir = working_dir
        self.llm_model = llm_model or os.getenv("LLM_MODEL", "deepseek-chat")
        self.llm_max_tokens = llm_max_tokens
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

        # 本地 HuggingFace embedding 模型
        self.embedding_model = embedding_model or os.getenv(
            "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
        )
        self.embedding_dim = embedding_dim or int(os.getenv("EMBEDDING_DIM", "384"))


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
        self._documents: Dict[str, str] = {}  # source_name → 全文（给 BM25 用）

    # ---------- 初始化 ----------

    def _get_rag(self) -> MiniRAG:
        """延迟初始化 MiniRAG 实例"""
        if self._rag is not None:
            return self._rag

        os.makedirs(self.config.working_dir, exist_ok=True)

        # 加载本地 HuggingFace Embedding 模型（首次会下载 ~80MB）
        self._tokenizer = AutoTokenizer.from_pretrained(self.config.embedding_model)
        self._embed_model = AutoModel.from_pretrained(self.config.embedding_model)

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

        # 创建 MiniRAG 实例，注入 DeepSeek 适配的 LLM 函数
        self._rag = MiniRAG(
            working_dir=self.config.working_dir,
            llm_model_func=deepseek_complete,        # ← 自定义 DeepSeek 适配
            llm_model_name=self.config.llm_model,     # "deepseek-chat"
            llm_model_max_token_size=self.config.llm_max_tokens,
            embedding_func=embedding_func,
        )

        return self._rag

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
            # 同时存原文，给 BM25 关键词检索用
            key = source_name or f"doc_{self._indexed_count}"
            self._documents[key] = text
            return {"success": True, "source": source_name, "indexed_count": self._indexed_count}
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

    def retrieve(
        self,
        question: str,
        top_k: int = 10,
        mode: str = "mini",
    ) -> List[Dict[str, Any]]:
        """
        只检索，不调用 LLM 生成答案。（同步版）
        """
        rag = self._get_rag()

        try:
            raw = rag.query(
                question,
                param=QueryParam(mode=mode, top_k=top_k, only_need_context=True),
            )
        except Exception:
            return []

        chunks = self._parse_context(raw)
        return chunks

    async def aretrieve(
        self,
        question: str,
        top_k: int = 10,
        mode: str = "mini",
    ) -> List[Dict[str, Any]]:
        """
        只检索（异步版，给 FastAPI 端点用）
        """
        rag = self._get_rag()

        try:
            raw = await rag.aquery(
                question,
                param=QueryParam(mode=mode, top_k=top_k, only_need_context=True),
            )
        except Exception:
            return []

        chunks = self._parse_context(raw)
        return chunks

    def _parse_context(self, raw_context) -> List[Dict[str, Any]]:
        """解析 MiniRAG 的 only_need_context 返回内容"""
        text = str(raw_context) if not isinstance(raw_context, str) else raw_context

        if not text or text.strip() == "":
            return []

        chunks = []

        # MiniRAG 的 context 格式是 "-----References-----" + 多段文本
        # 按 "-----" 或空行拆分
        import re
        # 移除 References 标题行
        text = re.sub(r'-{2,}References-{2,}', '', text)
        text = re.sub(r'^References\s*', '', text, flags=re.MULTILINE)

        # 按双换行或 ----- 拆分片段
        parts = re.split(r'\n\s*\n|---{3,}', text)
        parts = [p.strip() for p in parts if len(p.strip()) > 20]

        for i, p in enumerate(parts):
            chunks.append({
                "text": p,
                "source": "graph",
                "score": round(1.0 - i * 0.05, 4),  # 排名越前分数越高
                "index": i,
            })

        return chunks

    def get_documents_for_bm25(self) -> Dict[str, str]:
        """获取已索引的文档原文（给 BM25 建索引用）"""
        return dict(self._documents)

    # ---------- 管理 ----------

    def get_stats(self) -> Dict[str, Any]:
        """获取知识库统计信息"""
        return {
            "working_dir": self.config.working_dir,
            "llm_model": self.config.llm_model,
            "embedding_model": self.config.embedding_model,
            "indexed_count": self._indexed_count,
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
            except PermissionError:
                _time.sleep(0.2)
                try:
                    shutil.rmtree(self.config.working_dir)
                except PermissionError:
                    # 删不掉就改名，不影响下次使用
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
        self._documents = {}


# ============================================================================
# 工厂函数
# ============================================================================

def create_engine(working_dir: str, **kwargs) -> RAGEngine:
    """快速创建引擎实例"""
    config = EngineConfig(working_dir=working_dir, **kwargs)
    return RAGEngine(config)
