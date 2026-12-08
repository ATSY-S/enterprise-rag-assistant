"""
重排序（Cross-Encoder Rerank）

召回和精排是两件事：
  召回（BM25 / 向量 / 图）追求"不漏"，所以要宽（recall 高）；
  精排追求"排得准"，用交叉编码器把 question 和每个候选片段拼成一对，
  逐对打分——计算贵，但只在少量候选上做，成本可控。

工程约束（这条很重要，决定了本项目能否"免费公网部署"）：
  bge-reranker-v2-m3 约 2.2GB，bge-reranker-base 的 fp32 权重约 1.1GB
  （加载后常驻约 2.2GB）。Render 免费实例只有 512MB 内存，装不下。
  所以设计为：默认关闭 + 可插拔 + 失败自动降级为纯 RRF。
  开着跑不动就自动退，不能因为"模型加载失败"把整个查询接口打挂。

实测代价（docs/DECISIONS.md ADR-013）：
  排序精度 MRR 0.676 → 0.944，但 CPU 单次检索 141ms → 4909ms（35 倍）。
  这台机器上它是"高精度模式"，不是默认模式。
"""

from __future__ import annotations

import logging
import math
import threading
from typing import Any, Sequence

logger = logging.getLogger(__name__)


class BaseReranker:
    name = "base"

    def rerank(self, query: str, items: Sequence[dict], top_k: int) -> list[dict]:
        raise NotImplementedError


class NoopReranker(BaseReranker):
    """
    空实现：不改变顺序。

    它不是"没有功能"，而是明确的降级策略——
    重排不可用时，系统的行为退化为纯 RRF，可预测、可解释。
    """

    name = "none"

    def __init__(self, reason: str = "disabled"):
        self.reason = reason

    def rerank(self, query: str, items: Sequence[dict], top_k: int) -> list[dict]:
        out: list[dict] = []
        for i, item in enumerate(items[: max(top_k, 1)], start=1):
            out.append({**item, "rank": i, "rerank_score": None})
        return out


def _sigmoid(x: float) -> float:
    try:
        return 1.0 / (1.0 + math.exp(-x))
    except OverflowError:
        return 0.0 if x < 0 else 1.0


def resolve_model_path(model_name: str) -> str:
    """
    把 "BAAI/bge-reranker-base" 这种仓库名解析成本地目录（如果已经下过）。

    为什么需要这一步：
      离线/无外网环境（HF_HUB_OFFLINE=1，或公司内网机器）下，按仓库名加载
      会直接失败 → 触发降级 → 高精度开关变成摆设。
      仓库里 `models/` 已经放了权重，就应该优先用它，而不是每次去连 HF。
    """
    from pathlib import Path

    given = Path(model_name)
    if given.exists():
        return str(given)

    local = Path(__file__).resolve().parents[2] / "models" / model_name.split("/")[-1]
    if local.exists():
        return str(local)

    return model_name


class CrossEncoderReranker(BaseReranker):
    """交叉编码器重排。优先 FlagEmbedding.FlagReranker，退化到 sentence-transformers。"""

    def __init__(self, model_name: str):
        self.model_name = model_name
        self.name = f"cross-encoder:{model_name}"
        self._path = resolve_model_path(model_name)
        self._impl = None
        self._kind: str | None = None
        self._load()

    # ---------- 加载 ----------

    def _load(self) -> None:
        self._load_flagembedding() or self._load_sentence_transformers()
        if self._impl is None:
            raise RuntimeError(
                f"无法加载重排模型 {self.model_name}（已尝试本地路径 {self._path}）"
            )

    def _load_flagembedding(self) -> bool:
        try:
            from FlagEmbedding import FlagReranker

            self._impl = FlagReranker(self._path, use_fp16=False)
            self._kind = "flag"
            return True
        except Exception as e:  # 依赖缺失 / 模型下载失败 / 内存不足
            logger.debug("FlagEmbedding 重排加载失败: %s", e)
            return False

    def _load_sentence_transformers(self) -> bool:
        try:
            from sentence_transformers import CrossEncoder

            self._impl = CrossEncoder(self._path)
            self._kind = "st"
            return True
        except Exception as e:
            logger.debug("sentence-transformers 重排加载失败: %s", e)
            return False

    # ---------- 打分 ----------

    def _scores(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []

        if self._kind == "flag":
            raw = self._impl.compute_score(
                [[query, t] for t in texts], normalize=False
            )
            if isinstance(raw, (int, float)):
                raw = [raw]
            return [_sigmoid(float(s)) for s in raw]

        preds = self._impl.predict([(query, t) for t in texts])
        try:
            values = [float(v) for v in preds]
        except TypeError:
            values = [float(preds)]
        return [_sigmoid(v) for v in values]

    # ---------- 对外 ----------

    def rerank(self, query: str, items: Sequence[dict], top_k: int) -> list[dict]:
        if not items:
            return []

        texts = [item.get("text", "") for item in items]
        scores = self._scores(query, texts)

        scored = list(zip(items, scores))
        scored.sort(key=lambda pair: pair[1], reverse=True)

        out: list[dict] = []
        for rank, (item, score) in enumerate(scored[: max(top_k, 1)], start=1):
            out.append(
                {
                    **item,
                    # 用交叉编码器分数覆盖融合分数：这才是"最终相关性"
                    "score": round(float(score), 4),
                    "rerank_score": round(float(score), 4),
                    "rank": rank,
                    "reranked": True,
                }
            )
        return out


# ---------------------------------------------------------------------------
# 进程级单例：模型只加载一次，多个知识库共用
# ---------------------------------------------------------------------------

_singleton: BaseReranker | None = None
_singleton_key: tuple | None = None
_lock = threading.Lock()


def get_reranker(enabled: bool, model_name: str) -> BaseReranker:
    """
    获取重排器（带单例缓存）。

    加载失败不会抛异常，而是缓存一个 NoopReranker 并告警——
    避免每个请求都重试下载一个注定装不下的模型。
    """
    global _singleton, _singleton_key

    if not enabled:
        return NoopReranker("disabled")

    key = (bool(enabled), model_name)
    with _lock:
        if _singleton_key == key and _singleton is not None:
            return _singleton

        try:
            logger.info("正在加载重排模型: %s", model_name)
            _singleton = CrossEncoderReranker(model_name)
            logger.info("重排模型就绪: %s", _singleton.name)
        except Exception as e:
            logger.warning("重排模型加载失败，降级为纯 RRF: %s", e)
            _singleton = NoopReranker(f"load_failed:{type(e).__name__}")

        _singleton_key = key
        return _singleton


def reset_reranker_cache() -> None:
    """测试用：清空单例。"""
    global _singleton, _singleton_key
    with _lock:
        _singleton = None
        _singleton_key = None
