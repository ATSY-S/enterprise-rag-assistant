"""迁移 venv 后修复内部硬编码路径（一次性工具，可重复运行）。

Windows 的 venv 把路径散在三类地方，整目录移动后**都还指向旧位置**：

1. ``Scripts\\*.exe`` —— distlib launcher，exe 内部嵌 ``#!<venv>\\Scripts\\python.exe\\n``。
   结构是 ``exe 本体 + shebang 行 + zip``，launcher 顺序读 shebang 到换行、
   剩下全当 zip；zip 内部偏移相对 zip 起点，所以改长度安全（改动后校验 PK 头位置）。

2. 文本启动脚本 —— ``activate`` / ``activate.bat`` 里的 VIRTUAL_ENV、
   ``numba`` / ``vba_extract.py`` 的 shebang 行。

3. ``pyvenv.cfg`` 的 ``command`` 行（只作记录，不影响运行，但留着旧路径会让
   下次检查误判）。

为什么必须修（而不是重建 venv）：``python.exe`` 靠自身位置推 sys.prefix，
搬完自动正确，所以「看起来一切正常」；但 ``pip.exe`` 不会报错——只要旧 venv
还在，它照常 exit 0，只是把包装进了旧环境。等旧目录一删才发现新环境缺包。

用法::

    python scripts/fix_venv_launchers.py                    # 预演
    python scripts/fix_venv_launchers.py --apply            # 真实写入
    python scripts/fix_venv_launchers.py --old "E:\\x\\.venv" --apply   # 手动指定旧路径
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

SCRIPTS_ARG = next((a for a in sys.argv[1:] if not a.startswith("-")), None)
SCRIPTS = Path(SCRIPTS_ARG) if SCRIPTS_ARG else Path(__file__).resolve().parents[1] / ".venv" / "Scripts"
VENV = SCRIPTS.parent
TARGET = SCRIPTS / "python.exe"

TEXT_FILES = ["activate", "activate.bat", "Activate.ps1", "numba", "vba_extract.py"]


def detect_old_venv() -> str | None:
    """从 pyvenv.cfg 的 command 行反推旧 venv 路径（venv 创建时写死的那句）。"""
    cfg = VENV / "pyvenv.cfg"
    if not cfg.exists():
        return None
    m = re.search(r"-m\s+venv\s+(.+?)\s*$", cfg.read_text(encoding="utf-8", errors="ignore"), re.M)
    return m.group(1).strip() if m else None


def fix_exe(exe: Path, old_sb: bytes, new_sb: bytes, apply: bool) -> tuple[str, str]:
    raw = exe.read_bytes()
    idx = raw.rfind(old_sb)
    if idx < 0:
        if new_sb in raw:
            return "ok", "已指向新路径"
        return "skip", "未找到旧 shebang"

    fixed = raw[:idx] + new_sb + raw[idx + len(old_sb):]
    pk = fixed.find(b"PK\x03\x04", idx)
    if pk != idx + len(new_sb):
        return "bad", f"zip 偏移错位（PK@{pk} != {idx + len(new_sb)}），跳过"

    if apply:
        bak = exe.with_suffix(exe.suffix + ".bak")
        if not bak.exists():
            bak.write_bytes(raw)
        exe.write_bytes(fixed)
    return "fixed", f"{len(old_sb)}B -> {len(new_sb)}B"


def fix_text(name: str, old_venv: str, new_venv: str, apply: bool) -> tuple[str, str]:
    p = VENV / "pyvenv.cfg" if name == "pyvenv.cfg" else SCRIPTS / name
    if not p.exists():
        return "skip", "文件不存在"
    raw = p.read_bytes()
    old_b, new_b = old_venv.encode("utf-8"), new_venv.encode("utf-8")
    n = raw.count(old_b)
    if n == 0:
        return "ok", "无旧路径"
    if apply:
        p.write_bytes(raw.replace(old_b, new_b))
    return "fixed", f"{n} 处引用"


def main() -> int:
    apply = "--apply" in sys.argv
    if not TARGET.exists():
        print(f"[X] 找不到 {TARGET}")
        return 1

    new_venv = str(VENV)
    old_arg = None
    for i, a in enumerate(sys.argv):
        if a == "--old" and i + 1 < len(sys.argv):
            old_arg = sys.argv[i + 1]
    old_venv = old_arg or detect_old_venv()

    print(f"新 venv: {new_venv}")
    if not old_venv:
        print("[X] 无法推断旧 venv 路径，用 --old 指定")
        return 1
    print(f"旧 venv: {old_venv}")
    if old_venv == new_venv:
        print("\n[OK] 两者相同，无需处理")
        return 0
    print(f"模式: {'真实写入' if apply else '预演 (--apply 才写)'}\n")

    old_sb = b"#!" + (old_venv + r"\Scripts\python.exe").encode("utf-8") + b"\n"
    new_sb = b"#!" + (new_venv + r"\Scripts\python.exe").encode("utf-8") + b"\n"

    stats = {"fixed": 0, "ok": 0, "skip": 0, "bad": 0}

    print("— exe launcher —")
    for exe in sorted(SCRIPTS.glob("*.exe")):
        if exe.name in ("python.exe", "pythonw.exe"):
            continue
        st, msg = fix_exe(exe, old_sb, new_sb, apply)
        stats[st] += 1
        if st == "fixed":
            print(f"  [改] {exe.name:26s} {msg}")

    print("\n— 文本启动脚本 —")
    for name in TEXT_FILES + ["pyvenv.cfg"]:
        st, msg = fix_text(name, old_venv, new_venv, apply)
        stats[st] += 1
        if st != "ok":
            print(f"  [{'改' if st == 'fixed' else '??'}] {name:26s} {msg}")

    print(f"\n汇总：改写 {stats['fixed']} / 已正确 {stats['ok']} / 跳过 {stats['skip']} / 失败 {stats['bad']}")
    return 0 if stats["bad"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
