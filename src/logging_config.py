"""
结构化日志配置（loguru）

为什么用 loguru（而非标准 logging）：
  - 零模板：from loguru import logger 即用
  - 内置 rotation/retention/压缩、异步 enqueue（不阻塞请求线程）
  - 结构化 serialize=True 输出 JSON，便于后续接 ELK / Loki
  - 线程安全

本地：同时输出到控制台（彩色）与 logs/app.log（轮转）
生产：控制台 JSON（Render 等平台采集 stdout），按环境关闭文件落盘
"""
from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger

from .config import get_settings

_configured = False


def get_logger():
    """获取配置好的 logger（幂等，多次调用不重复添加 sink）。"""
    global _configured
    if not _configured:
        configure_logging()
    return logger


def configure_logging() -> None:
    global _configured
    if _configured:
        return

    settings = get_settings()
    logger.remove()  # 移除默认 sink

    # 控制台 sink：本地彩色可读；生产 JSON 结构化
    if settings.is_production:
        logger.add(
            sys.stdout,
            level="INFO",
            serialize=True,  # JSON 格式，平台日志系统友好
            enqueue=True,    # 异步队列，不阻塞事件循环
            backtrace=False,
            diagnose=False,  # 生产不打印变量值，防敏感信息泄露
        )
    else:
        logger.add(
            sys.stderr,
            level="DEBUG" if settings.debug else "INFO",
            format=(
                "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
                "<level>{level: <8}</level> | "
                "<cyan>{name}</cyan>:<cyan>{function}</cyan> - "
                "<level>{message}</level>"
            ),
            enqueue=True,
            diagnose=True,
        )
        # 本地额外落文件，按天轮转，保留 7 天
        log_dir = Path(__file__).resolve().parent.parent / "logs"
        log_dir.mkdir(exist_ok=True)
        logger.add(
            log_dir / "app_{time:YYYY-MM-DD}.log",
            level="INFO",
            rotation="00:00",
            retention="7 days",
            compression="zip",
            encoding="utf-8",
            enqueue=True,
            backtrace=True,
            diagnose=False,
        )

    _configured = True


def setup_request_logging(app) -> None:
    """注册请求日志中间件：为每个请求打 request_id 并记录耗时。"""
    import time
    import uuid

    from fastapi import Request

    log = get_logger()

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = str(uuid.uuid4())[:8]
        # 把 request_id 放进请求状态，端点内可读取
        request.state.request_id = request_id
        start = time.perf_counter()
        try:
            response = await call_next(request)
            duration_ms = (time.perf_counter() - start) * 1000
            log.info(
                f"[{request_id}] {request.method} {request.url.path} "
                f"-> {response.status_code} ({duration_ms:.0f}ms)"
            )
            response.headers["X-Request-ID"] = request_id
            return response
        except Exception:
            duration_ms = (time.perf_counter() - start) * 1000
            log.exception(f"[{request_id}] {request.method} {request.url.path} 异常 ({duration_ms:.0f}ms)")
            raise
