"""
============================================================================
内存预算实测（决定"能不能部署到免费平台"）
============================================================================

为什么必须实测
--------------
"应该够/应该不够"的估算在部署上是不可靠的。这个项目有四个吃内存的大户：
  1. import torch            —— 光 import 就要几百 MB，还没跑任何东西
  2. sentence-transformers 加载 embedding 模型
  3. MiniRAG 的图索引 + BM25 索引（随文档量增长）
  4. 交叉编码器重排模型（1.1GB 权重的 fp32 版本，本脚本默认不加载）

免费平台的限制：Render 免费实例 512MB，HF Spaces 免费 CPU 16GB。
差 30 倍，选错平台就是部署完一直 OOM 重启。

用法：
    python scripts/measure_memory.py            # 基础三段（空/import/embedding）
    python scripts/measure_memory.py --rerank   # 额外测重排模型（本机需有权重）

输出是"当前进程工作集"，单位 MB。数值比 Linux 的 RSS 略高（含图形/共享页），
用来做平台选型的量级判断足够。
"""
from __future__ import annotations

import argparse
import ctypes
import gc
import sys
from ctypes import wintypes


class _PMC(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def mem_mb() -> float:
    """当前进程工作集（MB）。Windows 用 psapi，Linux 读 /proc。"""
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        # 必须声明 argtypes：64 位下 HANDLE 是 8 字节，
        # 不声明会被按 C int 截断，调用直接失败并返回全 0（第一版就栽在这）。
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        get_mem = psapi.GetProcessMemoryInfo
        get_mem.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
        get_mem.restype = wintypes.BOOL

        counters = _PMC()
        counters.cb = ctypes.sizeof(counters)
        if not get_mem(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise OSError(f"GetProcessMemoryInfo 失败（错误码 {ctypes.get_last_error()}）")
        return counters.WorkingSetSize / (1024 * 1024)
    with open("/proc/self/statm") as f:
        pages = int(f.read().split()[1])
    return pages * 4096 / (1024 * 1024)


def stage(name: str, fn=None) -> float:
    base = mem_mb()
    if fn:
        fn()
        gc.collect()
    cur = mem_mb()
    delta = cur - base
    print(f"  {name:<26} 当前 {cur:7.1f} MB   （本步 +{delta:6.1f} MB）")
    return cur


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rerank", action="store_true", help="额外加载重排模型")
    args = ap.parse_args()

    print("\n内存预算实测\n" + "=" * 62)
    base = stage("空 Python 进程")

    def _import_torch():
        import torch  # noqa: F401

    stage("import torch", _import_torch)

    def _load_embedding():
        from sentence_transformers import SentenceTransformer
        from src.config import get_settings

        SentenceTransformer(get_settings().embedding_model)

    stage("加载 embedding 模型", _load_embedding)

    def _load_index():
        from src.knowledge_base import KnowledgeBaseManager
        from src.config import get_settings

        mgr = KnowledgeBaseManager(get_settings().working_dir)
        for kb in mgr.list_kbs():
            mgr.get_engine(kb["id"])

    try:
        stage("加载知识库索引", _load_index)
    except Exception as e:
        print(f"  {'加载知识库索引':<26} 跳过（{type(e).__name__}: {e}）")

    if args.rerank:
        def _load_rerank():
            from src.rag.rerank import CrossEncoderReranker
            from src.config import get_settings

            CrossEncoderReranker(get_settings().rerank_model)

        try:
            stage("加载重排模型", _load_rerank)
        except Exception as e:
            print(f"  {'加载重排模型':<26} 跳过（{type(e).__name__}: {e}）")

    total = mem_mb()
    print("-" * 62)
    print(f" 峰值工作集：{total:.0f} MB")
    print("\n 平台适配判断：")
    for name, limit in [("Render 免费", 512), ("Fly.io 1GB", 1024), ("HF Spaces 免费 CPU", 16384)]:
        verdict = "可以" if total < limit * 0.8 else ("勉强，容易 OOM" if total < limit else "不可行")
        print(f"   {name:<20} {limit:>6} MB → {verdict}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, ".")
    sys.exit(main())
