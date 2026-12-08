"""把项目发布到 Hugging Face Spaces（Docker SDK，免费 CPU basic 16GB）。

为什么不用 git push：
  本机没有配置 HF 的 git 凭据，而 HfApi 一次上传 + 设置 secret 都在同一个
  鉴权上下文里完成，失败点更少、可重入（exist_ok=True 重跑不会炸）。

用法：
  # 只看会传什么，不联网（默认行为）
  ./.venv/Scripts/python.exe scripts/publish_hf_space.py --dry-run

  # 真发（需要一个 write 权限的 token）
  HF_TOKEN=hf_xxx ./.venv/Scripts/python.exe scripts/publish_hf_space.py --space enterprise-rag-assistant

需要事先准备：
  - HF 账号 + write token（https://huggingface.co/settings/tokens）
  - .env 里有 OPENAI_API_KEY（会上传为 Space secret，不会写进镜像）
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 这些不进 Space 仓库：镜像里会重新装/重新构建，或者根本不该公开
IGNORE = [
    ".venv/**", "venv/**", ".venv-ci/**", "**/__pycache__/**", "**/*.pyc",
    "frontend/node_modules/**", "frontend/dist/**", "frontend/.vite/**",
    "models/**", "logs/**", "eval_runs/**", ".git/**", "**/*.log",
    ".pytest_cache/**", "**/.DS_Store", ".dev_server.*", ".dev_edge.pid",
    # 运行时数据目录：会被用户操作改动、体积随使用增长，而且里面混着
    # minirag.log 与 .write_probe_* 探针文件 —— 公开 Space 上不该有这些。
    # 镜像要的是只读快照 seed_kb_data/（入库、无日志），两者必须分开。
    "kb_data/**", "kb_data.bak/**", "eval_data/**", "test_kb_data/**",
    # 本地下载的二进制（cloudflared.exe 55MB）与发布清单
    "tools/**", ".cf_rel.json",
    # 密钥文件绝不上传：Space 是公开仓库，token 只能走 Space secrets
    ".env", ".env.*", "**/.env", "*.pem", "*.key",
]

# 上传前的硬断言：命中即中止。宁可发不出去，也不能把 Key 推到公开仓库。
FORBIDDEN = (".env", ".pem", ".key", "id_rsa")

README_HEAD = """---
title: Enterprise RAG Assistant
emoji: 📚
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 8000
pinned: false
---

# 企业私有知识库智能问答系统

MiniRAG 图索引 + BM25 混合检索（RRF 融合）+ 逐条断言 NLI 校验 + Vue 3 管理后台。
单镜像单端口，容器启动时从内置快照恢复演示索引（零 LLM 调用）。

**演示账号**：`admin` / `zhangsan`(部门经理) / `lisi`(普通员工)，密码为 Space 的 `DEMO_PASSWORD`。

| 能力 | 实现 |
|---|---|
| 混合检索 | MiniRAG 图检索 + BM25 + RRF，可选 CrossEncoder 高精度重排 |
| 幻觉治理 | 生成/校验共用同一批片段，逐条断言判 supported/partial/unsupported/contradicted |
| 流式体验 | SSE 推步骤进度（检索/重排/生成/校验/精修），校验通过后揭示答案 |
| 评测平台 | 多维指标、趋势卡、历史报告对比、CSV 导出 |

冷启动约 40~90 秒（加载 torch + 中文 embedding 模型）。指标与决策依据见仓库 `docs/DECISION_TABLE.md`。
"""


def _env_value(key: str) -> str:
    """从 .env 读一个值（不打印、不落盘）。"""
    env = ROOT / ".env"
    if not env.exists():
        return ""
    for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def collect() -> list[tuple[Path, int]]:
    """返回 (相对路径, 字节数)，按体积降序。"""
    out = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT).as_posix()
        if any(p.match(pat) or rel.startswith(pat.rstrip("**").rstrip("/")) for pat in IGNORE):
            continue
        if rel.startswith((
            ".venv/", "venv/", ".venv-ci/", "models/", "logs/", "eval_runs/",
            "frontend/node_modules/", "frontend/dist/",
            "kb_data/", "eval_data/", "test_kb_data/", "tools/",
        )):
            continue
        out.append((p, p.stat().st_size))
    # 双保险：忽略规则写错时，这里拦住，不让发布流程继续
    leaked = [p.relative_to(ROOT).as_posix() for p, _ in out if p.name in FORBIDDEN or p.suffix in (".pem", ".key")]
    if leaked:
        raise SystemExit(f"中止：上传清单里出现疑似密钥文件 {leaked}。请检查 IGNORE 规则。")
    return sorted(out, key=lambda x: -x[1])


def dry_run() -> int:
    files = collect()
    total = sum(s for _, s in files)
    print(f"{'文件':<52}{'大小':>10}")
    print("-" * 64)
    for p, s in files[:15]:
        print(f"{p.relative_to(ROOT).as_posix():<52}{s / 1024:>9.0f}K")
    if len(files) > 15:
        print(f"... 其余 {len(files) - 15} 个文件")
    print("-" * 64)
    print(f"合计 {len(files)} 个文件，{total / 1024 / 1024:.1f} MB")
    must = ["Dockerfile", "requirements.txt", "main.py", "seed_kb_data", "frontend/package.json"]
    missing = [m for m in must if not (ROOT / m).exists()]
    print("必需项:", "齐全" if not missing else f"缺失 {missing}")

    # 与 IGNORE 无关的独立断言：运行时目录一旦出现在清单里就是规则写漏了
    leaked_runtime = [
        p.relative_to(ROOT).as_posix() for p, _ in files
        if p.relative_to(ROOT).as_posix().split("/")[0] in ("kb_data", "eval_data", "tools", "logs")
    ]
    if leaked_runtime:
        print(f"运行时文件泄漏: {len(leaked_runtime)} 个，例如 {leaked_runtime[:3]}")
        return 1
    print("运行时目录:", "已排除（kb_data / eval_data / tools / logs）")
    has_key = bool(_env_value("OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY"))
    print("OPENAI_API_KEY:", "已就绪" if has_key else "缺失（发布后必须设为 Space secret）")
    override = total / 1024 / 1024 > 300
    print("体积检查:", "偏大，建议再瘦身" if override else "可接受（HF 单文件上限 10GB，仓库无硬限）")
    return 0 if not missing else 1


def publish(space: str, demo_password: str, wait: bool) -> int:
    try:
        from huggingface_hub import HfApi
    except ImportError:
        print("缺少 huggingface_hub：./.venv/Scripts/python.exe -m pip install huggingface_hub", file=sys.stderr)
        return 2

    token = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or ""
    if not token:
        print("没有 HF_TOKEN。请到 https://huggingface.co/settings/tokens 建一个 write token，"
              "然后 HF_TOKEN=hf_xxx 再跑一次。", file=sys.stderr)
        return 2

    api = HfApi(token=token)
    who = api.whoami()
    user = who.get("name") or ""
    repo_id = space if "/" in space else f"{user}/{space}"
    print(f"账号 {user} → Space {repo_id}")

    url = api.create_repo(repo_id=repo_id, repo_type="space", space_sdk="docker",
                          private=False, exist_ok=True)
    print(f"仓库就绪：{url}")

    readme = ROOT / "README.md"
    original = readme.read_text(encoding="utf-8", errors="ignore")
    readme.write_text(README_HEAD + "\n---\n\n" + original, encoding="utf-8")
    try:
        api.upload_folder(
            folder_path=str(ROOT),
            repo_id=repo_id,
            repo_type="space",
            ignore_patterns=IGNORE,
            commit_message="deploy: single-port RAG assistant",
        )
    finally:
        # 本地 README 保持原样：frontmatter 只对 Space 有意义，留在仓库里会污染项目说明
        readme.write_text(original, encoding="utf-8")
    print("代码已上传")

    # 空值的 secret 会被 HF 拒绝写入，而且给了个空 Key 比没有更糟：
    # 服务能起来、检索能跑，一到生成就 401，排查时容易往错的方向找。
    llm_key = os.getenv("OPENAI_API_KEY") or _env_value("OPENAI_API_KEY")
    if llm_key:
        api.add_space_secret(repo_id=repo_id, key="OPENAI_API_KEY", value=llm_key)
    else:
        print("  [!] 没有 OPENAI_API_KEY：Space 能起来、能检索，但生成会失败。"
              "请到 Space Settings → Secrets 补上。")
    api.add_space_secret(repo_id=repo_id, key="JWT_SECRET", value=secrets.token_hex(32))
    api.add_space_secret(repo_id=repo_id, key="DEMO_PASSWORD", value=demo_password)
    api.add_space_variable(repo_id=repo_id, key="OPENAI_API_BASE",
                           value=_env_value("OPENAI_API_BASE") or "https://api.deepseek.com/v1")
    api.add_space_variable(repo_id=repo_id, key="APP_ENV", value="production")
    api.add_space_variable(repo_id=repo_id, key="RERANK_ALLOWED", value="false")
    print("Secrets / Variables 已配置")

    print(f"\n演示地址：https://{repo_id.replace('/', '-').lower()}.hf.space")
    print(f"构建日志：{url}/logs")
    print(f"演示密码：{demo_password}  ← 请记下，之后可在 Space Settings 里改")

    if wait:
        print("\n等待构建（首次 8~15 分钟）...")
        wait_space(api, repo_id, timeout=1800)
    else:
        print("\n构建是异步的，用 --wait 可以直接等它跑完。")
    return 0


def wait_space(api, repo_id: str, timeout: int = 1800) -> None:
    """轮询 Space 的 runtime stage。

    0.36 版没有 wait_for_space，只能问 get_space_runtime ——
    这样反而更好排查：卡在 BUILD_ERROR 能立刻看到，而不是等超时。
    """
    import time

    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            rt = api.get_space_runtime(repo_id=repo_id)
            stage = str(getattr(rt, "stage", "")).split(".")[-1]
        except Exception as e:  # noqa: BLE001 — 刚建仓时可能 404
            stage = f"等待中（{type(e).__name__}）"
        if stage != last:
            print(f"  [{time.strftime('%H:%M:%S')}] {stage}")
            last = stage
        if stage == "RUNNING":
            print("构建完成")
            return
        if stage in ("BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR", "NO_APP_FILE"):
            print(f"构建失败，stage={stage}；日志：https://huggingface.co/spaces/{repo_id}/logs")
            return
        time.sleep(15)
    print(f"等待超时，去这里看进度：https://huggingface.co/spaces/{repo_id}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--space", default="enterprise-rag-assistant", help="Space 名（不含用户名也行）")
    ap.add_argument("--demo-password", default="", help="演示密码，留空则随机生成")
    ap.add_argument("--dry-run", action="store_true", help="只列清单，不联网")
    ap.add_argument("--wait", action="store_true", help="等构建结束再返回")
    args = ap.parse_args()
    if args.dry_run:
        return dry_run()
    return publish(args.space, args.demo_password or secrets.token_urlsafe(9), args.wait)


if __name__ == "__main__":
    raise SystemExit(main())
