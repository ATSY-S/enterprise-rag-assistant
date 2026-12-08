"""
============================================================================
启动自检（preflight）
============================================================================

为什么需要
----------
"能启动"和"能用"是两件事。这个项目至少有三类失败是启动时不报错、
用户点进来才发现的：

1. 数据目录只读（容器里挂错卷 / 权限 500）：上传接口报 500，日志里一堆
   PermissionError，但首页照样能打开。
2. LLM Key 没配：页面能登录、能列知识库、能上传，一点「发送」就 500。
   面试官点开那一刻就废了。
3. 前端产物没打进镜像：后端 /api/health 一切正常，访问 / 却 404。

所以启动时必须把这三类"静默失败"变成启动日志里的一行红字。

探针语义（这一条照抄 k8s 的约定）
--------------------------------
- liveness  (/api/health)：进程活着就 200，绝不检查外部依赖。
  依赖挂了不该被平台判定为"进程死了"然后重启——重启一万次也修不好
  一个写错的 API Key。
- readiness (/api/ready)：核心依赖可用才 200。返回三态：
    ready     → 200，可以接流量
    degraded  → 200，能接流量但有降级（如 LLM 未配置，问答不可用）
    not_ready → 503，不该接流量（数据目录不可写这类硬故障）
  degraded 之所以仍返回 200，是为了避免"没配 Key 的演示部署被平台
  反复杀进程"。
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Literal

from .config import Settings, get_settings

CheckStatus = Literal["pass", "warn", "fail"]


@dataclass
class Check:
    name: str
    status: CheckStatus
    detail: str
    hint: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# 单项检查
# ---------------------------------------------------------------------------

def check_data_dir(settings: Settings) -> Check:
    """数据目录必须存在且可写——不可写就是硬故障，上传/建库全废。"""
    root = Path(settings.working_dir).resolve()
    try:
        root.mkdir(parents=True, exist_ok=True)
        # 只验证"能创建"就够：创建成功即证明目录可写。
        # 删除失败（安全策略拦了 unlink、或杀毒软件锁文件）不能反推为不可写，
        # 本地就踩过一次：sandbox 把 unlink 转成回收站操作并失败了。
        fd, probe = tempfile.mkstemp(prefix=".write_probe_", dir=str(root))
        os.close(fd)
        try:
            os.remove(probe)
        except OSError:
            pass
    except Exception as e:
        return Check(
            "数据目录可写", "fail",
            f"{root} 不可写：{type(e).__name__}: {e}",
            "检查卷挂载权限；容器内建议 WORKING_DIR=/data 且该目录属主为运行用户",
        )

    free_mb = _free_mb(root)
    if free_mb is not None and free_mb < 100:
        return Check(
            "数据目录可写", "warn",
            f"{root} 可写，但剩余空间仅 {free_mb}MB",
            "免费实例的临时盘通常 512MB~1GB，建议给模型缓存留出空间",
        )
    return Check("数据目录可写", "pass", f"{root}（剩余 {free_mb}MB）" if free_mb else str(root))


def check_llm(settings: Settings) -> Check:
    """
    只核对配置是否到位，不发请求。

    启动时联网校验 Key 是个反模式：网络抖动会让部署失败、
    还会把 Key 的有效性信息写进日志。真正的连通性应该在
    /api/ready?deep=1 或一次真实查询里验。
    """
    if settings.openai_api_key:
        masked = settings.openai_api_key[:4] + "***" + settings.openai_api_key[-3:] \
            if len(settings.openai_api_key) > 8 else "***"
        return Check("LLM 配置", "pass", f"{settings.llm_model} @ {settings.openai_api_base}（key={masked}）")

    if settings.is_production:
        # 生产模式 config 层已经拦了，这里只是兜底提示
        return Check("LLM 配置", "fail", "生产环境未配置 OPENAI_API_KEY", "在平台环境变量中注入")
    return Check(
        "LLM 配置", "warn", "未配置 OPENAI_API_KEY，问答会失败（登录/上传/看板仍可用）",
        "在 .env 里填 OPENAI_API_KEY，或改用已配置的平台环境变量",
    )


def check_jwt(settings: Settings) -> Check:
    if settings.jwt_secret:
        if len(settings.jwt_secret) < 32:
            return Check("JWT 密钥", "fail", f"长度 {len(settings.jwt_secret)} 字符，少于 32", "换一个 ≥32 字符的随机串")
        return Check("JWT 密钥", "pass", f"来自环境变量/配置文件（长度 {len(settings.jwt_secret)}）")
    if settings.is_production:
        return Check("JWT 密钥", "fail", "生产环境未设置 JWT_SECRET", "在平台环境变量中注入 32 位以上随机串")
    return Check("JWT 密钥", "warn", "使用内置开发密钥（仅 local 可接受）", "部署前务必设置 JWT_SECRET")


def _hf_cache_has(model_id: str) -> Path | None:
    """在 HuggingFace 缓存里找已下载的模型，找到就返回目录（不做任何网络请求）。"""
    cache_root = os.environ.get("HF_HOME") or os.environ.get("TRANSFORMERS_CACHE")
    candidates = []
    if cache_root:
        candidates.append(Path(cache_root) / "hub")
    home = Path.home()
    candidates.append(home / ".cache" / "huggingface" / "hub")
    candidates.append(home / "AppData" / "Local" / "huggingface" / "hub")
    slug = "models--" + model_id.replace("/", "--")
    for root in candidates:
        snap = root / slug / "snapshots"
        if snap.is_dir():
            subs = [p for p in snap.iterdir() if p.is_dir()]
            if subs:
                return subs[0]
    return None


def check_embedding(settings: Settings) -> Check:
    """
    embedding 模型能不能拿到：本地目录 > HF 缓存 > 需要联网下载。

    不在这里加载模型——加载要 3~10 秒和几百 MB 内存，
    放在启动路径上会让健康检查超时。真正的加载发生在首次检索时。
    """
    model = settings.embedding_model
    p = Path(model)
    if p.is_dir() and (p / "config.json").is_file():
        return Check("Embedding 模型", "pass", f"本地目录 {p}")
    cached = _hf_cache_has(model)
    if cached:
        return Check("Embedding 模型", "pass", f"HF 缓存命中 {model}")
    if settings.is_production:
        return Check(
            "Embedding 模型", "warn", f"{model} 未预置，首次检索会联网下载（约 95MB）",
            "离线环境请把模型放进 models/ 并把 EMBEDDING_MODEL 指向该目录",
        )
    return Check("Embedding 模型", "warn", f"{model} 未预置，首次检索会下载", "首次启动多等几秒即可")


def check_frontend(settings: Settings) -> Check:
    if not settings.serve_frontend:
        return Check("前端托管", "pass", "已关闭（纯 API 模式，前端由 CDN 提供）")
    dist = Path(settings.frontend_dist).resolve()
    index = dist / "index.html"
    if index.is_file():
        size_mb = _dir_mb(dist)
        return Check("前端托管", "pass", f"{dist}（{size_mb}MB）")
    return Check(
        "前端托管", "warn", f"未找到 {index}，访问 / 会 404（/api 与 /docs 正常）",
        "构建前端：cd frontend && npm ci && npm run build；或设 SERVE_FRONTEND=false",
    )


def check_knowledge(settings: Settings) -> Check:
    root = Path(settings.working_dir)
    meta = root / "kb_metadata.json"
    if not meta.is_file():
        from .bootstrap import bootstrap_status

        st = bootstrap_status()
        if st.get("running"):
            return Check("知识库数据", "warn", f"演示数据导入中（{st.get('detail', '')}），约 40 秒")
        if st.get("done"):
            return Check("知识库数据", "pass", f"演示数据导入完成（{st.get('detail', '')}）")
        return Check("知识库数据", "warn", "尚无知识库元数据，启动后将按需引导演示数据")
    import json
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except Exception as e:
        return Check("知识库数据", "fail", f"kb_metadata.json 解析失败：{e}", "删除该文件让系统重建")
    kbs = data.get("kbs", data) if isinstance(data, dict) else {}
    n = len(kbs) if hasattr(kbs, "__len__") else 0
    return Check("知识库数据", "pass" if n else "warn", f"{n} 个知识库")


def _free_mb(path: Path) -> int | None:
    try:
        return int(shutil.disk_usage(str(path)).free / (1024 * 1024))
    except Exception:
        return None


def _dir_mb(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return int(total / (1024 * 1024))


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------

def run_preflight(settings: Settings | None = None) -> dict[str, Any]:
    s = settings or get_settings()
    checks = [
        check_data_dir(s),
        check_llm(s),
        check_jwt(s),
        check_embedding(s),
        check_frontend(s),
        check_knowledge(s),
    ]
    counts = {k: sum(1 for c in checks if c.status == k) for k in ("pass", "warn", "fail")}

    if counts["fail"]:
        state = "not_ready"
    elif counts["warn"]:
        state = "degraded"
    else:
        state = "ready"

    return {
        "state": state,
        "ok": state != "not_ready",
        "counts": counts,
        "checks": [c.as_dict() for c in checks],
        "env": s.app_env,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def format_report(report: dict[str, Any]) -> str:
    """给启动日志用的对齐表格（纯文本，避免依赖 rich）。"""
    icon = {"pass": "[OK]", "warn": "[!!]", "fail": "[XX]"}
    lines = ["", "=" * 68, " 启动自检", "=" * 68]
    for c in report["checks"]:
        lines.append(f" {icon[c['status']]} {c['name']:<14} {c['detail']}")
        if c["hint"] and c["status"] != "pass":
            lines.append(f"      -> {c['hint']}")
    counts = report["counts"]
    lines.append("-" * 68)
    lines.append(
        f" 结论：{report['state']}（pass {counts['pass']} / warn {counts['warn']} / fail {counts['fail']}）"
    )
    if report["state"] == "not_ready":
        lines.append(" 硬故障未修复，进程可以起来但不应对外提供流量")
    elif report["state"] == "degraded":
        lines.append(" 可以对外服务，但存在降级项（见上方 [!!]）")
    lines.append("=" * 68)
    return "\n".join(lines)
