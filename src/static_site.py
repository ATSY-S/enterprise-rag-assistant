"""
============================================================================
前端静态资源托管（单服务部署）
============================================================================

为什么需要这一层
----------------
多服务部署（后端 web + 前端 static site）会带来三个真实问题：

1. 跨域：前端域名与后端域名不同，必须维护 CORS 白名单，一旦忘记加新域名
   就整站白屏。
2. 基址漂移：前端要区分 dev（vite proxy）与 prod（绝对 URL），两套逻辑
   很容易写错。实测踩过一次——把 baseURL 改成相对路径后，静态站点上的
   请求打到了自己的域名，全部 404。
3. 版本错配：前端先发布、后端后发布（或反之），中间的几分钟线上是坏的。

单服务托管把三者一次性消掉：同域、同源、同版本。免费平台也能少建一个
服务（Render 免费实例数量有限）。

缓存策略（这一条决定首屏体感）
------------------------------
Vite 产物的文件名自带内容哈希（index-a1b2c3d4.js），内容变了名字必变，
因此可以放心给「一年 + immutable」。反过来 index.html 绝对不能缓存，
它一被 CDN 缓存住，用户就永远拿不到新版本的前端。
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .logging_config import get_logger

logger = get_logger()


class ImmutableStaticFiles(StaticFiles):
    """给带内容哈希的产物加长缓存头。"""

    def __init__(self, *args, cache_control: str = "", **kwargs):
        self._cache_control = cache_control
        super().__init__(*args, **kwargs)

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if self._cache_control:
            response.headers["Cache-Control"] = self._cache_control
        return response


def _resolve_dist(dist_dir: str | Path | None) -> Path | None:
    if not dist_dir:
        return None
    p = Path(dist_dir).resolve()
    return p if (p / "index.html").is_file() else None


def mount_spa(
    app: FastAPI,
    dist_dir: str | Path | None,
    *,
    reserved_prefixes: Iterable[str] = ("/api",),
) -> bool:
    """
    把前端构建产物挂到同一个 FastAPI 应用上。

    返回 True 表示挂载成功；False 表示没有产物（开发模式，走 vite dev server），
    此时不要注册兜底路由，否则 / 会返回 503 而不是让 vite 处理。
    """
    dist = _resolve_dist(dist_dir)
    if dist is None:
        logger.info("未发现前端产物（frontend/dist），跳过静态托管：开发模式由 vite 提供页面")
        return False

    assets_dir = dist / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets",
            ImmutableStaticFiles(
                directory=str(assets_dir),
                cache_control="public, max-age=31536000, immutable",
            ),
            name="assets",
        )

    reserved = tuple(p.rstrip("/") for p in reserved_prefixes)
    index_file = dist / "index.html"

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        """
        兜底：真实文件优先，其余交给前端路由。

        两个必须挡住的坑：
          - 未匹配的 /api/* 要返回 404 JSON，不能吐 index.html，
            否则调用方拿到 200 + HTML，报错信息会变成「Unexpected token '<'」。
          - 路径穿越（../）要拒绝，避免把容器里的其他文件读出去。
        """
        # 通配参数不带前导斜杠（"api/x" 而不是 "/api/x"），先归一化再比对。
        # 实测踩过：直接拿 full_path 和 "/api" 比，永远不相等，接口 404 变成首页 200。
        norm = "/" + full_path.lstrip("/")

        if any(norm == p or norm.startswith(p + "/") for p in reserved):
            return JSONResponse(
                {"code": 404, "detail": "接口不存在"}, status_code=404
            )

        if "\x00" in full_path or ".." in Path(full_path).parts:
            return JSONResponse(
                {"code": 404, "detail": "路径不合法"}, status_code=404
            )

        if full_path:
            candidate = (dist / full_path).resolve()
            try:
                inside = candidate.is_relative_to(dist)
            except AttributeError:  # Python < 3.9
                inside = str(candidate).startswith(str(dist))
            if inside and candidate.is_file():
                # 顶层静态文件（favicon.svg / icons.svg 等）不带哈希，给短缓存
                return FileResponse(
                    candidate,
                    headers={"Cache-Control": "public, max-age=3600"},
                )

        return FileResponse(index_file, headers={"Cache-Control": "no-cache, must-revalidate"})

    logger.info("前端静态托管已启用：{}", dist)
    return True
