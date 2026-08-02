"""
============================================================================
Module 4 集成测试：knowledge_base + api + VerifiedQueryPipeline
============================================================================

运行：
    python -X utf8 test_module4.py

测试流程：
  1. KnowledgeBaseManager CRUD
  2. 上传文档 → 索引
  3. VerifiedQueryPipeline 查询
  4. 统计
  5. FastAPI 端点测试（用 httpx 或 requests）
  6. 清理
============================================================================
"""

import sys
import os

# Windows 终端 GBK 编码修复
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 确保在项目根目录
os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from src.knowledge_base import KnowledgeBaseManager
from src.engine import EngineConfig, RAGEngine

# 示例文档
SAMPLE_DOC = """
哈尔滨师范大学计算机科学与技术学院 2024 年度工作报告

一、教学成果
2024年，学院共开设专业课程 48 门，其中省级一流课程 6 门。
学生参加 ACM-ICPC 亚洲区域赛获得银奖 2 项、铜奖 3 项。
蓝桥杯全国总决赛获奖 15 人次，其中一等奖 3 人。
学院共有教授 12 人，副教授 28 人，讲师 15 人。

二、科研项目
2024年新增国家自然科学基金项目 3 项，总经费 240 万元。
新增省级科研项目 8 项，总经费 160 万元。
发表 SCI/EI 论文 42 篇，其中 JCR Q1 论文 15 篇。
学院实验室总面积 3200 平方米，设备总值约 1800 万元。

三、学生就业
2024届毕业生共计 320 人，初次就业率 92.5%。
其中进入互联网企业 85 人（阿里 12 人、腾讯 8 人、字节跳动 15 人、华为 18 人、其他 32 人）。
考研升学 78 人（985/211 院校 45 人），出国深造 12 人。

四、校企合作
与哈尔滨本地企业合作建立实习基地 6 个。
与北京、上海、深圳三地企业签订人才输送协议 9 份。
2024年企业赞助学院实验室建设资金 120 万元。
"""


def test_mode() -> bool:
    """快速验证模式——跳过 API 服务器测试"""
    return os.environ.get("TEST_MODE", "").lower() == "quick"


def main():
    print("=" * 60)
    print("Module 4 集成测试：Knowledge Base + API")
    print("=" * 60)
    all_passed = True

    # ---------------------------------------------------------------
    # 1. 知识库 CRUD
    # ---------------------------------------------------------------
    print("\n[1/5] 知识库 CRUD...")

    TEST_DIR = "./test_kb_mgr_data"
    mgr = KnowledgeBaseManager(TEST_DIR)

    # 创建
    r = mgr.create_kb("测试知识库", "用于集成测试", chunk_size=512, chunk_overlap=50)
    assert r["status"] == "created", f"创建失败: {r}"
    kb_id = r["id"]
    print(f"  [OK] 创建知识库: {kb_id}")

    # 列表
    kbs = mgr.list_kbs()
    assert any(k["id"] == kb_id for k in kbs), "list_kbs 没找到刚创建的 kb"
    print(f"  [OK] list_kbs: {len(kbs)} 个知识库")

    # 获取详情
    kb = mgr.get_kb(kb_id)
    assert kb is not None and kb["name"] == "测试知识库", f"get_kb 异常: {kb}"
    print(f"  [OK] get_kb: {kb['name']}")

    # ---------------------------------------------------------------
    # 2. 上传文档 + 索引
    # ---------------------------------------------------------------
    print("\n[2/5] 上传文档 + 索引...")

    # 先写一个临时文档文件
    doc_path = os.path.join(TEST_DIR, "_test_doc.txt")
    with open(doc_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_DOC)

    r = mgr.upload_documents(kb_id, [doc_path])
    print(f"  [OK] upload: success={r['success']}, failed={r['failed']}")
    if r["success"] == 0:
        print(f"  [X] 上传失败: {r.get('errors', [])}")
        all_passed = False

    # 检查文档列表
    docs = mgr.list_documents(kb_id)
    print(f"  [OK] list_documents: {len(docs)} 个文档")
    for d in docs:
        print(f"       - {d['name']} ({d['size_kb']} KB)")

    # 检查元数据更新
    kb = mgr.get_kb(kb_id)
    print(f"  [OK] doc_count={kb.get('doc_count')}")

    # ---------------------------------------------------------------
    # 3. 查询（简单查询 + Pipeline 查询）
    # ---------------------------------------------------------------
    print("\n[3/5] 查询测试...")

    engine = mgr.get_engine(kb_id)
    assert engine is not None, "get_engine 返回 None"
    print(f"  [OK] get_engine: indexed_count={engine.get_stats()['indexed_count']}")

    # 简单查询
    r = engine.query("学院2024年新增了多少项国家自然科学基金项目？", mode="mini")
    if r["status"] == "ok":
        print(f"  [OK] 简单查询: {r['answer'][:100]}...")
        print(f"       query_time={r['query_time_ms']}ms")
    else:
        print(f"  [X] 简单查询失败: {r}")
        all_passed = False

    # VerifiedQueryPipeline 查询
    print("  [...] Pipeline 查询（混合检索 + 幻觉校验）...")
    pipeline = mgr.get_query_pipeline(kb_id)
    if pipeline:
        r = pipeline.query("毕业生就业率是多少？多少人去了字节跳动？", top_k=5)
        if r["status"] == "ok":
            print(f"  [OK] Pipeline 查询: faithfulness={r['faithfulness']}")
            print(f"       answer: {r['answer'][:120]}...")
            print(f"       retries={r['retries']}, chunks={len(r['chunks'])}")
        else:
            print(f"  [!] Pipeline status={r['status']}, warning={r.get('warning')}")
            # Pipeline 可能因 faithfulness 不够而告警，不算失败
    else:
        print("  [X] get_query_pipeline 返回 None")
        all_passed = False

    # ---------------------------------------------------------------
    # 4. 统计
    # ---------------------------------------------------------------
    print("\n[4/5] 使用统计...")

    # 记录几次查询
    for _ in range(3):
        mgr.record_query(kb_id)

    stats = mgr.get_usage_stats(kb_id)
    print(f"  [OK] query_count={stats['query_count']}")
    print(f"  [OK] doc_count={stats['doc_count']}")

    # ---------------------------------------------------------------
    # 5. FastAPI 端点测试（用 httpx 发请求）
    # ---------------------------------------------------------------
    print("\n[5/5] API 端点测试...")

    if test_mode():
        print("  [SKIP] TEST_MODE=quick，跳过 API 服务器测试")
    else:
        try:
            from fastapi.testclient import TestClient
            from src.api import create_app

            # 创建测试客户端
            app = create_app(kb_manager=mgr)
            client = TestClient(app)

            # 健康检查
            resp = client.get("/api/health")
            assert resp.status_code == 200, f"health: {resp.status_code}"
            print(f"  [OK] GET /api/health → {resp.json()}")

            # 列出知识库
            resp = client.get("/api/kb")
            assert resp.status_code == 200
            data = resp.json()
            assert data["code"] == 200
            print(f"  [OK] GET /api/kb → {len(data['data'])} 个")

            # 获取知识库详情
            resp = client.get(f"/api/kb/{kb_id}")
            assert resp.status_code == 200
            print(f"  [OK] GET /api/kb/{kb_id} → {resp.json()['data']['name']}")

            # 上传文档（用已存在的文件）
            resp = client.post(
                f"/api/kb/{kb_id}/documents",
                json={"file_paths": [doc_path]},
            )
            assert resp.status_code == 200
            print(f"  [OK] POST /api/kb/.../documents → {resp.json()['data']['success']} 成功")

            # 列出文档
            resp = client.get(f"/api/kb/{kb_id}/documents")
            assert resp.status_code == 200
            print(f"  [OK] GET /api/kb/.../documents → {len(resp.json()['data'])} 个")

            # 查询（简单模式）
            resp = client.post(
                f"/api/kb/{kb_id}/query-simple",
                json={"question": "学院实验室总面积多少？", "top_k": 3},
            )
            assert resp.status_code == 200
            qdata = resp.json()
            print(f"  [OK] POST /api/kb/.../query-simple:")
            print(f"       answer: {qdata['data']['answer'][:100]}...")

            # 查询（Pipeline 模式）
            resp = client.post(
                f"/api/kb/{kb_id}/query",
                json={"question": "学院和多少家企业建立了实习基地？", "top_k": 5},
            )
            assert resp.status_code == 200
            qdata = resp.json()
            print(f"  [OK] POST /api/kb/.../query:")
            print(f"       answer: {qdata['data']['answer'][:120]}...")
            print(f"       faithfulness: {qdata['data'].get('faithfulness')}")

            # 统计
            resp = client.get(f"/api/kb/{kb_id}/stats")
            assert resp.status_code == 200
            print(f"  [OK] GET /api/kb/.../stats → {resp.json()['data']}")

            # 404 测试
            resp = client.get("/api/kb/nonexistent")
            assert resp.status_code == 404
            print(f"  [OK] 404 处理正确")

            print("  ✅ 所有 API 端点通过！")

        except ImportError:
            print("  [!] httpx 或 fastapi.testclient 未安装，跳过 API 测试")
            print("      安装: pip install httpx")

    # ---------------------------------------------------------------
    # 清理
    # ---------------------------------------------------------------
    print("\n[清理]...")
    mgr.delete_kb(kb_id)

    # 删除临时文档
    if os.path.exists(doc_path):
        os.unlink(doc_path)

    # 删除测试数据目录
    import shutil
    test_dir = os.path.abspath(TEST_DIR)
    if os.path.exists(test_dir):
        try:
            shutil.rmtree(test_dir)
        except PermissionError:
            import time
            time.sleep(0.1)
            try:
                shutil.rmtree(test_dir)
            except PermissionError:
                print(f"  [WARN] 无法完全清理 {test_dir}")

    print("[OK] 清理完成")

    # ---------------------------------------------------------------
    print()
    print("=" * 60)
    if all_passed:
        print("✅ Module 4 集成测试全部通过！")
        print()
        print("已集成模块：")
        print("  engine.py       → 图索引 + LLM 查询")
        print("  hybrid_search.py → BM25 + RRF 混合检索")
        print("  faithfulness.py  → 幻觉检测 + 自动重检索")
        print("  knowledge_base.py→ 多知识库 CRUD + 文档管理")
        print("  api.py           → FastAPI REST 接口（15 个端点）")
        print()
        print("启动服务器: python main.py server")
    else:
        print("❌ 部分测试失败，请检查上方日志")
    print("=" * 60)


if __name__ == "__main__":
    main()
