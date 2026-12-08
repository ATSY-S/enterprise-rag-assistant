"""迁移 venv 后修复 Scripts/*.exe 的 shebang（一次性工具）。

Windows 的 venv 把 console script 编译成 launcher exe，exe 内嵌一行绝对路径
shebang 指向 .venv\\Scripts\\python.exe。整个 .venv 目录被移动后，python.exe 自己
仍能启动（它靠自身位置推 sys.prefix），但这些 exe 依然指向旧路径 ——
如果旧 venv 还在，命令会"成功"但装东西装进了旧环境，这种错最难查。

launcher 的结构是：exe 本体 + "#!<路径>\n" + zip 包。
launcher 从 shebang 之后顺序读 zip，zip 内部偏移是相对 zip 起点的，
所以替换成更短/更长的路径是安全的，只要事后校验 PK 头紧接 shebang 结束处。
"""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_ARG = next((a for a in sys.argv[1:] if not a.startswith("-")), None)
SCRIPTS = Path(SCRIPTS_ARG) if SCRIPTS_ARG else Path(__file__).resolve().parents[1] / ".venv" / "Scripts"
TARGET = SCRIPTS / "python.exe"


def build_shebang(new_path: Path) -> bytes:
    return b"#!" + str(new_path).encode("utf-8") + b"\n"


def fix_one(exe: Path, new_sb: bytes, apply: bool) -> tuple[str, str]:
    raw = exe.read_bytes()
    # 从尾部 8KB 里找 "#!<...>\\n"，避免误伤 exe 正文里偶然出现的 "#!"
    tail_start = max(0, len(raw) - 8192)
    idx = -1
    cursor = len(raw) - 1
    while cursor >= tail_start:
        cursor = raw.rfind(b"#!", tail_start, cursor + 1)
        if cursor < 0:
            break
        eol = raw.find(b"\n", cursor)
        if eol > 0 and eol < len(raw) and raw[eol + 1:eol + 5] == b"PK\x03\x04":
            idx = cursor
            break
        cursor -= 1

    if idx < 0:
        return "skip", "找不到 shebang（可能不是 launcher）"

    old_sb = raw[idx:raw.find(b"\n", idx) + 1]
    if old_sb == new_sb:
        return "ok", "已经指向新路径"

    fixed = raw[:idx] + new_sb + raw[idx + len(old_sb):]

    # 校验：PK 头必须紧接新 shebang 结束处
    pk = fixed.find(b"PK\x03\x04", idx)
    if pk != idx + len(new_sb):
        return "bad", f"zip 偏移错位（PK@{pk} != {idx + len(new_sb)}），已跳过"

    if apply:
        if not exe.with_suffix(exe.suffix + ".bak").exists():
            exe.with_suffix(exe.suffix + ".bak").write_bytes(raw)
        exe.write_bytes(fixed)

    return "fixed", f"{len(old_sb)}B -> {len(new_sb)}B"


def main() -> int:
    apply = "--apply" in sys.argv
    if not TARGET.exists():
        print(f"[X] 找不到 {TARGET}")
        return 1

    new_sb = build_shebang(TARGET)
    print(f"目标 shebang: {new_sb.decode('utf-8').strip()}")
    print(f"长度 {len(new_sb)} 字节 | 模式 {'真实写入' if apply else '预演(dry-run)'}")
    print()

    exes = sorted(p for p in SCRIPTS.glob("*.exe"))
    stats = {"fixed": 0, "ok": 0, "skip": 0, "bad": 0}
    for exe in exes:
        if exe.name in ("python.exe", "pythonw.exe"):
            continue
        status, msg = fix_one(exe, new_sb, apply)
        stats[status] += 1
        mark = {"fixed": "改", "ok": "  ", "skip": "??", "bad": "!!"}[status]
        if status != "ok":
            print(f"  [{mark}] {exe.name:26s} {msg}")

    print()
    print(f"汇总：改写 {stats['fixed']} / 已正确 {stats['ok']} / 跳过 {stats['skip']} / 失败 {stats['bad']}")
    return 0 if stats["bad"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
