"""
============================================================================
工作目录引导（让"点开就有内容"成为默认行为）
============================================================================

问题
----
免费部署没有持久磁盘：容器一重启，kb_data 就回到初始状态。面试官点开链接，
看到的是一个空知识库列表加一个「新建知识库」按钮——他得自己上传文档、
等 40 秒建索引，才能看到这个项目到底做了什么。很多人到这一步就走了。

另一个更隐蔽的问题：建索引要调 LLM 抽实体，没配 Key 或配额用完时，
导入会在半路失败，留下一个「有文档但没有索引」的坏状态。

解决
----
优先用**预建索引快照**（seed）。索引是纯 JSON，实测整个演示库只有 2.2MB，
不含任何本机绝对路径，可以安全地随镜像分发。启动时把它复制到工作目录，
零 LLM 调用、零等待、离线可用。

次选是**现场导入**（kb_samples 三篇 Markdown），需要 LLM Key，且要 40 秒左右，
所以放在后台线程做，不阻塞启动——健康检查不会因为建索引超时把实例判死。

两种情况都幂等：工作目录里已有 kb_metadata.json 就什么都不做。
"""
from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Any

from .config import Settings, get_settings
from .logging_config import get_logger

logger = get_logger()

_import_lock = threading.Lock()
_import_state: dict[str, Any] = {"running": False, "done": False, "detail": ""}


def _has_knowledge(root: Path) -> bool:
    meta = root / "kb_metadata.json"
    if not meta.is_file():
        return False
    try:
        import json
        data = json.loads(meta.read_text(encoding="utf-8"))
        return bool(data)
    except Exception:
        return False


def _copy_seed(seed: Path, root: Path) -> None:
    """
    把种子快照复制到工作目录。

    用逐文件合并而不是 rmtree+copytree：万一工作目录里已有用户数据，
    复制失败也不会把它删掉。
    """
    root.mkdir(parents=True, exist_ok=True)
    for src in seed.rglob("*"):
        rel = src.relative_to(seed)
        dst = root / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            continue
        if dst.exists():
            continue  # 不覆盖已有文件
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _import_samples_async(kb_mgr, samples_dir: Path) -> None:
    """后台建库 + 导入样例文档（需要 LLM，慢，所以不阻塞启动）。"""
    global _import_state

    def run():
        try:
            with _import_lock:
                res = kb_mgr.create_kb(
                    name="星辰科技（演示）",
                    description="系统首次启动自动导入的演示语料，可直接提问",
                )
                kb_id = res["id"]
            files = sorted(str(p) for p in samples_dir.glob("*.md"))
            logger.info("演示数据引导：开始导入 {} 篇文档到 {}", len(files), kb_id)
            out = kb_mgr.upload_documents(kb_id, files)
            _import_state = {
                "running": False,
                "done": True,
                "detail": f"kb_id={kb_id} success={out.get('success')} failed={out.get('failed')}",
            }
            logger.info("演示数据引导完成：{}", _import_state["detail"])
        except Exception as e:  # 网络/额度/模型问题都不该让进程崩
            _import_state = {"running": False, "done": False, "detail": f"{type(e).__name__}: {e}"}
            logger.warning("演示数据引导失败（不影响服务启动）：{}", e)

    _import_state = {"running": True, "done": False, "detail": "导入中"}
    threading.Thread(target=run, name="bootstrap-demo", daemon=True).start()


def bootstrap_workspace(
    settings: Settings | None = None,
    kb_mgr=None,
    *,
    seed_dir: str | Path | None = None,
    samples_dir: str | Path | None = None,
) -> dict[str, Any]:
    """
    确保工作目录可用于演示。幂等，可在每次启动时调用。

    返回 {"action": "skip"|"seed_copy"|"import_started"|"disabled", ...}
    """
    s = settings or get_settings()
    if not s.bootstrap_demo:
        return {"action": "disabled", "detail": "BOOTSTRAP_DEMO=false"}

    root = Path(s.working_dir).resolve()
    if _has_knowledge(root):
        return {"action": "skip", "detail": f"{root} 已有知识库数据"}

    seed = Path(seed_dir or s.demo_seed_dir).resolve()
    if (seed / "kb_metadata.json").is_file():
        try:
            _copy_seed(seed, root)
        except Exception as e:
            logger.warning("种子快照复制失败，退回现场导入：{}", e)
        else:
            if _has_knowledge(root):
                logger.info("演示数据引导：已从快照 {} 恢复到 {}", seed, root)
                return {"action": "seed_copy", "detail": f"{seed} -> {root}"}

    samples = Path(samples_dir or "./kb_samples").resolve()
    if kb_mgr is not None and samples.is_dir() and any(samples.glob("*.md")):
        if _import_state.get("running"):
            return {"action": "import_started", "detail": _import_state.get("detail", "")}
        if _import_state.get("done"):
            return {"action": "skip", "detail": _import_state.get("detail", "")}
        _import_samples_async(kb_mgr, samples)
        return {"action": "import_started", "detail": f"{samples}（后台导入，约 40 秒）"}

    return {"action": "skip", "detail": "无可用的种子快照或样例文档"}


def bootstrap_status() -> dict[str, Any]:
    """给 /api/ready 用：现场导入是后台任务，运维需要能看到它的进展。"""
    return dict(_import_state)


def warm_engines(kb_mgr: Any) -> None:
    """
    启动后在后台线程预热所有知识库的引擎。

    不做这件事的后果：进程刚起来时第一次提问，会同步加载 embedding 权重，
    这几秒里整个事件循环是阻塞的——SSE 连响应头都发不出去，用户看到的是
    「点了发送，什么都没有」。预热把它挪到启动阶段，代价是启动多 2~3 秒，
    换来第一次交互就是正常的。
    """
    if kb_mgr is None:
        return

    def _run() -> None:
        try:
            kbs = kb_mgr.list_kbs()
        except Exception as e:  # noqa: BLE001
            logger.warning("引擎预热跳过（列表失败）：{}", e)
            return

        import time

        t0 = time.perf_counter()
        warmed = 0
        for kb in kbs:
            try:
                engine = kb_mgr.get_engine(kb["id"])
                if engine is not None:
                    engine.warmup()
                    warmed += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("引擎预热失败 {}：{}", kb.get("id"), e)
        if warmed:
            logger.info(
                "引擎预热完成：{} 个知识库，耗时 {:.1f}s",
                warmed,
                time.perf_counter() - t0,
            )

    threading.Thread(target=_run, name="engine-warmup", daemon=True).start()


def resolve_demo_password(settings: Settings | None = None) -> tuple[str, bool]:
    """
    决定演示账号（admin / zhangsan / lisi）的密码。

    规则：
      - local：默认 demo1234，方便本地反复调试，不必每次翻日志找随机密码
      - production：必须显式设置 DEMO_PASSWORD，否则生成随机密码
        理由：这个项目是要挂公网链接的。一个公开地址 + 固定密码，等于把
        管理员后台送给任何扫到链接的人。随机密码只打印在启动日志里，
        平台日志所有者能看到，路过的人看不到。

    返回 (密码, 是否是生成的随机密码)。
    """
    import secrets

    s = settings or get_settings()
    if s.demo_password:
        return s.demo_password, False
    if not s.is_production:
        return "demo1234", False
    return secrets.token_urlsafe(12), True
