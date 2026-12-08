"""
Dockerfile 静态审计（无需 docker daemon）

为什么需要这个脚本：
  本机没有 Docker Desktop，WSL 又被安全策略拦着，`docker build` 真跑不起来。
  但 `docker build` 最常见的失败原因其实是**构建前就能算出来的**：
    1. COPY 的源路径在构建上下文里不存在（改了目录名忘改 Dockerfile）
    2. 源路径存在但被 .dockerignore 排除了（上下文里根本没有它）
    3. COPY --from=xxx 指向一个不存在/未定义的阶段
    4. ENV 写了个不存在的配置键 —— 构建通过、容器起来，但那个开关完全没生效
    5. requirements 里有 git+ 依赖却没装 git；有 torch 却没预装 CPU 版
      （后者不会失败，但会从 30 秒变成拉 2.5GB CUDA）
  这几类占实际踩坑的绝大多数，全部可以在毫秒级离线断言。

它不能替代什么（说清楚，免得当成绿灯）：
  - 不解析 apt / pip 的可用性，不验证基础镜像标签是否存在
  - 不验证多阶段之间产物的实际内容（COPY --from 只检查阶段名）
  - 不验证容器起来的运行时行为（那是 deploy 阶段的事）

用法：
    python scripts/verify_dockerfile.py
    python scripts/verify_dockerfile.py --root .          # 指定项目根
退出码 0 = 全部通过；1 = 有 [X] 项
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

OK, WARN, BAD = "[OK]", "[!]", "[X]"

problems: list[str] = []
warnings: list[str] = []


def ok(msg: str) -> None:
    print(f" {OK} {msg}")


def warn(msg: str) -> None:
    print(f" {WARN} {msg}")
    warnings.append(msg)


def bad(msg: str) -> None:
    print(f" {BAD} {msg}")
    problems.append(msg)


# ---------------------------------------------------------------------------
# .dockerignore 匹配
# ---------------------------------------------------------------------------

def _pattern_to_regex(pat: str) -> re.Pattern[str]:
    """按 Docker 的规则把一条 ignore 模式转成正则（相对路径全匹配）。"""
    out = []
    i = 0
    while i < len(pat):
        c = pat[i]
        if c == "*":
            if pat[i:i + 2] == "**":
                out.append(".*")
                i += 2
                # **/ 还要吃掉可选的空目录层级
                if i < len(pat) and pat[i] == "/":
                    out[-1] = "(?:.*/)?"
                    i += 1
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


class DockerIgnore:
    """docker 的匹配规则：按行、后写的覆盖先写的、! 开头是反向排除。"""

    def __init__(self, text: str) -> None:
        self.rules: list[tuple[re.Pattern[str], bool]] = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            negate = line.startswith("!")
            if negate:
                line = line[1:].strip()
            line = line.lstrip("/").rstrip("/")
            if not line:
                continue
            self.rules.append((_pattern_to_regex(line), negate))

    def ignored(self, relpath: str) -> bool:
        relpath = relpath.replace("\\", "/")
        parts = relpath.split("/")
        candidates = {relpath}
        # 父目录命中目录型模式时，子文件同样被排除
        for i in range(1, len(parts)):
            candidates.add("/".join(parts[:i]))
        state = False
        for regex, negate in self.rules:
            if any(regex.match(c) for c in candidates):
                state = not negate
        return state


# ---------------------------------------------------------------------------
# Dockerfile 解析
# ---------------------------------------------------------------------------

def parse_instructions(text: str) -> list[tuple[str, str]]:
    """展开反斜杠续行，返回 [(INSTRUCTION, rest), ...]"""
    lines: list[str] = []
    buf = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
            continue
        buf += stripped
        lines.append(buf)
        buf = ""
    if buf:
        lines.append(buf)

    out = []
    for line in lines:
        m = re.match(r"^([A-Za-z]+)\s+(.*)$", line, re.S)
        if not m:
            continue
        out.append((m.group(1).upper(), m.group(2).strip()))
    return out


def parse_env_keys(env_rest: str) -> list[str]:
    """解析 ENV 的两种写法：ENV K=V K2=V2  与  ENV K value"""
    text = env_rest.strip()
    if "=" not in text:
        key = text.split(None, 1)[0]
        return [key]
    keys = []
    for m in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)=", text):
        keys.append(m.group(1))
    return keys


def split_copy_args(rest: str) -> tuple[list[str], list[str]]:
    """COPY 的参数：先摘出 --from= 之类的 flag，剩下的最后一个是目标。"""
    flags = []
    tokens = []
    for tok in rest.split():
        if tok.startswith("--"):
            flags.append(tok)
        else:
            tokens.append(tok)
    return flags, tokens


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Dockerfile 静态审计")
    ap.add_argument("--root", default=".", help="项目根（作为构建上下文）")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    df_path = root / "Dockerfile"
    if not df_path.exists():
        print(f"{BAD} 找不到 {df_path}")
        return 1

    print()
    print("Dockerfile 静态审计（本机无 docker daemon，只检查构建前可算的部分）")
    print("=" * 72)
    print(f" 上下文：{root}")
    print()

    text = df_path.read_text(encoding="utf-8")
    instructions = parse_instructions(text)

    # ---- 1. 阶段结构 ----
    stages: list[str] = []
    stage_base: dict[str, str] = {}
    for instr, rest in instructions:
        if instr == "FROM":
            toks = rest.split()
            base = toks[0]
            alias = toks[toks.index("AS") + 1] if "AS" in toks else f"stage{len(stages)}"
            stages.append(alias)
            stage_base[alias] = base
    if len(stages) < 2:
        warn(f"只有 {len(stages)} 个阶段（多阶段构建才能把 node_modules 挡在运行镜像外）")
    else:
        ok(f"多阶段构建：{' → '.join(f'{s}({stage_base[s]})' for s in stages)}")

    # ---- 2. .dockerignore ----
    di_path = root / ".dockerignore"
    ignore = DockerIgnore(di_path.read_text(encoding="utf-8") if di_path.exists() else "")
    if di_path.exists():
        ok(f".dockerignore 已就绪（{len(ignore.rules)} 条规则）")
    else:
        warn("没有 .dockerignore：.venv / node_modules 会整包送进 daemon")

    # ---- 3. 逐条 COPY / ADD ----
    checked = 0
    for instr, rest in instructions:
        if instr not in ("COPY", "ADD"):
            continue
        flags, tokens = split_copy_args(rest)
        if len(tokens) < 2:
            bad(f"{instr} 参数不足：{rest}")
            continue
        srcs, dst = tokens[:-1], tokens[-1]

        from_stage = None
        for f in flags:
            if f.startswith("--from="):
                from_stage = f.split("=", 1)[1]

        if from_stage is not None:
            if from_stage.isdigit():
                idx = int(from_stage)
                if idx >= len(stages):
                    bad(f"COPY --from={from_stage} 阶段序号越界（共 {len(stages)} 个阶段）")
                else:
                    ok(f"COPY --from={from_stage}（= {stages[idx]}）→ {dst}")
            elif from_stage in stage_base:
                ok(f"COPY --from={from_stage} → {dst}")
            else:
                # 可能是外部镜像，如 --from=nginx:alpine
                warn(f"COPY --from={from_stage} 不是本文件定义的阶段（按外部镜像处理）")
            checked += 1
            continue

        for src in srcs:
            if src.startswith("http://") or src.startswith("https://"):
                warn(f"ADD 远程地址 {src}（构建期需要网络，且不会校验内容）")
                continue
            rel = src.lstrip("./")
            # 带通配符的源（package*.json）
            if any(ch in rel for ch in "*?["):
                parent = (root / rel).parent
                pattern = Path(rel).name
                hits = sorted(p.name for p in parent.glob(pattern)) if parent.exists() else []
                if not hits:
                    bad(f"{instr} {src}：通配符在上下文里没命中任何文件")
                else:
                    ignored_hits = [h for h in hits if ignore.ignored(f"{rel.rsplit('/', 1)[0]}/{h}" if "/" in rel else h)]
                    if len(ignored_hits) == len(hits):
                        bad(f"{instr} {src}：命中的文件全被 .dockerignore 排除（{ignored_hits}）")
                    else:
                        ok(f"{instr} {src} → 命中 {len(hits)} 个（{', '.join(hits)}）")
                checked += 1
                continue

            target = root / rel
            if not target.exists():
                bad(f"{instr} {src}：上下文里不存在 {target}")
            elif ignore.ignored(rel):
                bad(f"{instr} {src}：被 .dockerignore 排除，构建时会报 'not found'")
            else:
                kind = "目录" if target.is_dir() else "文件"
                size = ""
                if target.is_file():
                    size = f"，{target.stat().st_size / 1024:.0f}KB"
                ok(f"{instr} {src}（{kind}{size}）→ {dst}")
            checked += 1

    if checked == 0:
        bad("没有找到任何 COPY/ADD —— 镜像里不会有代码")

    # ---- 4. ENV 的键必须是真实存在的配置项 ----
    config_py = root / "src" / "config.py"
    if config_py.exists():
        cfg_text = config_py.read_text(encoding="utf-8")
        known = {
            m.group(1).lower()
            for m in re.finditer(r"^\s{4}([a-z_][a-z0-9_]*)\s*:\s", cfg_text, re.M)
        }
        # 框架/系统级变量，不属于 Settings
        system_keys = {
            "pythonunbuffered", "pythondontwritebytecode", "pip_no_cache_dir",
            "pip_disable_pip_version_check", "hf_hub_offline", "transformers_offline",
            "nltk_disable_import_security", "path", "lang", "home",
        }
        env_keys: list[str] = []
        for instr, rest in instructions:
            if instr == "ENV":
                env_keys.extend(parse_env_keys(rest))

        unknown = [
            k for k in env_keys
            if k.lower() not in known and k.lower() not in system_keys
        ]
        if unknown:
            for k in unknown:
                bad(f"ENV {k} 在 src/config.py 里没有对应字段（写了也不会生效，拼错了？）")
        else:
            ok(f"ENV 的 {len(env_keys)} 个键都在 src/config.py 有对应字段")
    else:
        warn("找不到 src/config.py，跳过 ENV 键校验")

    # ---- 5. 运行时必需项 ----
    # 只关心最后一个 FROM 之后的指令：前面的属于构建阶段
    from_positions = [i for i, (ins, _) in enumerate(instructions) if ins == "FROM"]
    final_stage_instructions = instructions[from_positions[-1] + 1:] if from_positions else []

    has_cmd = any(i == "CMD" or i == "ENTRYPOINT" for i, _ in final_stage_instructions)
    if has_cmd:
        ok("最终阶段有 CMD/ENTRYPOINT")
    else:
        bad("最终阶段没有 CMD/ENTRYPOINT，容器起来会立刻退出")

    expose = [r for i, r in final_stage_instructions if i == "EXPOSE"]
    health = [r for i, r in final_stage_instructions if i == "HEALTHCHECK"]
    if expose:
        port = expose[-1].split()[0]
        ok(f"EXPOSE {port}")
        if health and f"${{PORT}}" in health[-1]:
            env_port = re.search(r"ENV[^A-Za-z]*PORT=(\d+)", text)
            if env_port and env_port.group(1) != port:
                bad(f"ENV PORT={env_port.group(1)} 与 EXPOSE {port} 不一致（健康检查会打错端口）")
            else:
                ok(f"HEALTHCHECK 用的 ${{PORT}} 与 EXPOSE 一致（{port}）")
    else:
        warn("最终阶段没有 EXPOSE")

    # ---- 6. requirements 的两个陷阱 ----
    req = root / "requirements.txt"
    if req.exists():
        req_text = req.read_text(encoding="utf-8")
        if "git+" in req_text:
            if re.search(r"apt-get install[^\n]*\bgit\b", text) or re.search(r"\bgit\b.*apt-get", text):
                ok("requirements 含 git+ 依赖，镜像里已装 git")
            else:
                bad("requirements 含 git+ 依赖，但 Dockerfile 没装 git（pip 会直接失败）")
        # torch 不在 requirements.txt 里，它是 sentence-transformers 的传递依赖。
        # 所以判据不能写 ^torch，要看「会不会把 torch 拖进来」。
        pulls_torch = re.search(r"^(sentence-transformers|transformers|torch)\b", req_text, re.M | re.I)
        if pulls_torch:
            if "download.pytorch.org/whl/cpu" in text:
                ok(f"requirements 含 {pulls_torch.group(1)}（会拉 torch），已先装 CPU 版避免 2.5GB CUDA")
            else:
                warn("requirements 会拉 torch 但没预装 CPU 版，构建会下载 CUDA 版（2.5GB+）")
        if re.search(r"^-e\s|file:", req_text, re.M):
            bad("requirements 里有本地路径依赖，镜像内不会有那个路径")
    else:
        bad("找不到 requirements.txt")

    # ---- 7. 种子快照卫生 ----
    seed = root / "seed_kb_data"
    if seed.exists():
        files = [p for p in seed.rglob("*") if p.is_file()]
        total = sum(p.stat().st_size for p in files) / 1024 / 1024
        junk = [p for p in files if p.name.endswith(".log") or p.name.startswith(".write_probe")]
        if junk:
            bad(f"种子快照里混进运行时产物：{[p.name for p in junk][:3]}")
        elif not files:
            bad("seed_kb_data 是空目录（启动时 seed_copy 无内容可复）")
        else:
            ok(f"种子快照 {len(files)} 个文件 / {total:.1f}MB，无日志与探针残留")
    else:
        warn("没有 seed_kb_data/，容器首次启动要现场导入")

    # ---- 8. 前端产物来源 ----
    if any(i == "COPY" and "--from=" in r for i, r in instructions):
        ok("前端 dist 来自构建阶段，不依赖宿主机的 frontend/dist")
    else:
        warn("没有 COPY --from 前端产物：单端口形态下页面会 404")

    # ---- 汇总 ----
    print()
    print("-" * 72)
    if problems:
        print(f" 结论：{len(problems)} 项失败 / {len(warnings)} 项提醒 —— docker build 大概率就断在这些地方")
        print()
        print(" 注：本机没有 docker daemon（WSL 被安全策略拦截），以上是离线可算的断言。")
        print("     装上 Docker Desktop 后请再真跑一次：")
        print("       docker build -t rag-assistant .")
        print("       docker run --rm -p 8000:8000 -v rag_data:/data rag-assistant")
        print("       curl -fsS http://127.0.0.1:8000/api/health")
        print()
        return 1

    print(f" 结论：静态审计通过（{len(warnings)} 项提醒）")
    print()
    print(" 真跑一次（装好 Docker Desktop 后）：")
    print("   docker build -t rag-assistant .")
    print("   docker run --rm -p 8000:8000 -v rag_data:/data rag-assistant")
    print("   curl -fsS http://127.0.0.1:8000/api/ready")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
