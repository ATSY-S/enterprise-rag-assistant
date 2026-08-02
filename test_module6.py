"""
============================================================================
Module 6 集成测试：eval_platform 评测平台
============================================================================

运行：
    NLTK_DISABLE_IMPORT_SECURITY=1 HF_HUB_OFFLINE=1 python -X utf8 test_module6.py

测试流程：
  1. 评测集管理（CRUD + 演示数据）
  2. 准备知识库 + 索引文档
  3. 执行评测实验 → 查看指标
  4. A/B 对比实验（验证 comparison 功能）
  5. API 端点测试
  6. 清理
============================================================================
"""

import sys
import os
import json

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from src.knowledge_base import KnowledgeBaseManager
from src.eval_platform import EvalPlatform

SAMPLE_DOC = """
哈尔滨师范大学计算机科学与技术学院 2024 年度工作报告

一、教学成果
2024年，学院共开设专业课程 48 门，其中省级一流课程 6 门。
学生参加 ACM-ICPC 亚洲区域赛获得银奖 2 项、铜奖 3 项。
蓝桥杯全国总决赛获奖 15 人次，其中一等奖 3 人。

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


def main():
    print("=" * 60)
    print("Module 6 集成测试：eval_platform 评测平台")
    print("=" * 60)
    all_passed = True

    # ---------------------------------------------------------------
    # 1. 评测集管理
    # ---------------------------------------------------------------
    print("\n[1/5] 评测集管理...")

    TEST_DIR = "./test_eval_data"
    mgr = KnowledgeBaseManager("./test_eval_kb")

    platform = EvalPlatform(kb_manager=mgr, eval_dir=TEST_DIR)

    # 添加题目
    q1 = platform.add_question(
        "学院2024年新增了多少项国家自然科学基金项目？",
        expected_answer="3项，总经费240万元",
        category="factual",
        difficulty="easy",
        tags=["科研"],
    )
    q2 = platform.add_question(
        "学院SCI/EI论文发表情况如何？",
        expected_answer="SCI/EI论文42篇，JCR Q1论文15篇",
        category="factual",
        difficulty="medium",
        tags=["科研", "论文"],
    )
    q3 = platform.add_question(
        "学生就业与校企合作综合情况",
        expected_answer="就业率92.5%，互联网企业85人，实习基地6个",
        category="aggregation",
        difficulty="hard",
        tags=["就业", "合作"],
    )
    print(f"  [OK] 添加 3 道评测题: {q1}, {q2}, {q3}")

    # 列表
    questions = platform.list_questions()
    assert len(questions) == 3, f"应有 3 题，实际 {len(questions)}"
    print(f"  [OK] list_questions: {len(questions)} 题")

    # 筛选
    easy_qs = platform.list_questions(difficulty="easy")
    assert len(easy_qs) == 1
    print(f"  [OK] 筛选 difficulty=easy: {len(easy_qs)} 题")

    factual_qs = platform.list_questions(category="factual")
    assert len(factual_qs) == 2
    print(f"  [OK] 筛选 category=factual: {len(factual_qs)} 题")

    # 统计
    stats = platform.get_question_count()
    assert stats["total"] == 3
    print(f"  [OK] 统计: total={stats['total']}, by_diff={stats['by_difficulty']}")

    # 删除
    ok = platform.remove_question(q3)
    assert ok is True
    assert platform.get_question_count()["total"] == 2
    print(f"  [OK] 删除 1 题后剩余 {platform.get_question_count()['total']} 题")

    # ---------------------------------------------------------------
    # 2. 准备知识库
    # ---------------------------------------------------------------
    print("\n[2/5] 准备知识库...")

    r = mgr.create_kb("测试知识库", "用于评测实验")
    kb_id = r["id"]
    print(f"  [OK] 创建 KB: {kb_id}")

    # 写临时文档并上传
    doc_path = os.path.join("./test_eval_kb", "_test_doc.txt")
    os.makedirs(os.path.dirname(doc_path), exist_ok=True)
    with open(doc_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_DOC)

    r = mgr.upload_documents(kb_id, [doc_path])
    print(f"  [OK] 索引文档: success={r['success']}")

    # 确认引擎可用
    engine = mgr.get_engine(kb_id)
    assert engine is not None
    assert engine.get_stats()["indexed_count"] >= 1
    print(f"  [OK] 引擎就绪: {engine.get_stats()['indexed_count']} 篇文档")

    # ---------------------------------------------------------------
    # 3. 执行评测实验
    # ---------------------------------------------------------------
    print("\n[3/5] 执行评测实验...")

    report = platform.run_eval(
        experiment_name="baseline_v1",
        kb_id=kb_id,
    )

    if "error" in report:
        print(f"  [X] 评测失败: {report['error']}")
        all_passed = False
    else:
        s = report["summary"]
        print(f"  [OK] 实验: {report['experiment_name']}")
        print(f"       题目数: {s['total_questions']}")
        print(f"       通过数: {s['passed']}/{s['total_questions']} (pass_rate={s['pass_rate']})")
        print(f"       avg_faithfulness: {s['avg_faithfulness']}")
        print(f"       avg_relevancy:   {s['avg_relevancy']}")
        print(f"       avg_precision:   {s['avg_precision']}")
        print(f"       avg_recall:      {s['avg_recall']}")
        print(f"       avg_query_time:  {s['avg_query_time_ms']}ms")
        print(f"       total_time:      {s['total_time_ms']}ms")

        # 检查指标合理性
        assert 0 <= s['avg_faithfulness'] <= 1.0, f"faithfulness 超出范围: {s['avg_faithfulness']}"
        assert 0 <= s['avg_relevancy'] <= 1.0, f"relevancy 超出范围"

        # 验证详细结果
        assert len(report["results"]) == 2, f"应有 2 个结果"
        for r in report["results"]:
            print(f"       [{r['question_id']}] faithfulness={r['metrics']['faithfulness']} "
                  f"passed={r['passed']} time={r['query_time_ms']}ms")
            print(f"         Q: {r['question'][:80]}...")
            print(f"         A: {r['answer'][:100]}...")

        # 难度分组
        if report.get("by_difficulty"):
            for diff, stats_d in report["by_difficulty"].items():
                print(f"  [分组] {diff}: pass_rate={stats_d.get('pass_rate', 'N/A')}")

    # ---------------------------------------------------------------
    # 4. A/B 对比实验
    # ---------------------------------------------------------------
    print("\n[4/5] A/B 对比实验...")

    report2 = platform.run_eval(
        experiment_name="experiment_v2",
        kb_id=kb_id,
    )

    if "error" not in report2:
        comparison = report2.get("comparison")
        if comparison:
            print(f"  [OK] 对比对象: {comparison['compared_with']}")
            for metric, vals in comparison.get("changes", {}).items():
                delta = vals.get("delta", 0)
                sign = "+" if delta > 0 else ""
                print(f"       {metric}: {vals['previous']} → {vals['current']} ({sign}{delta})")
        else:
            print(f"  [OK] 第二次实验完成（无历史对比）")

    # 历史报告
    reports = platform.list_reports()
    print(f"  [OK] 历史报告: {len(reports)} 份")
    for rp in reports:
        print(f"       - {rp['name']} ({rp['created_at'][:16]})")

    # ---------------------------------------------------------------
    # 5. API 端点测试
    # ---------------------------------------------------------------
    print("\n[5/5] API 端点测试...")

    try:
        from fastapi.testclient import TestClient
        from src.api import create_app

        app = create_app(kb_manager=mgr, eval_platform=platform)
        client = TestClient(app)

        # 列出题目
        resp = client.get("/api/eval/questions")
        assert resp.status_code == 200
        assert len(resp.json()["data"]) == 2
        print(f"  [OK] GET /api/eval/questions → {len(resp.json()['data'])} 题")

        # 统计
        resp = client.get("/api/eval/questions/stats")
        assert resp.status_code == 200
        print(f"  [OK] GET /api/eval/questions/stats → {resp.json()['data']}")

        # 新增题目
        resp = client.post("/api/eval/questions", json={
            "question": "测试题目",
            "expected_answer": "测试答案",
            "category": "general",
            "difficulty": "easy",
        })
        assert resp.status_code == 200
        new_qid = resp.json()["data"]["id"]
        print(f"  [OK] POST /api/eval/questions → {new_qid}")

        # 删除题目
        resp = client.delete(f"/api/eval/questions/{new_qid}")
        assert resp.status_code == 200
        print(f"  [OK] DELETE /api/eval/questions/{new_qid} → 已删除")

        # 执行评测
        resp = client.post("/api/eval/run", json={
            "experiment_name": "api_test",
            "kb_id": kb_id,
        })
        assert resp.status_code == 200
        api_report = resp.json()["data"]
        print(f"  [OK] POST /api/eval/run → {api_report['summary']['total_questions']} 题, "
              f"avg_faithfulness={api_report['summary']['avg_faithfulness']}")

        # 历史报告
        resp = client.get("/api/eval/reports")
        assert resp.status_code == 200
        print(f"  [OK] GET /api/eval/reports → {len(resp.json()['data'])} 份")

        # 报告详情
        resp = client.get("/api/eval/reports/api_test")
        assert resp.status_code == 200
        print(f"  [OK] GET /api/eval/reports/api_test → 有数据")

        print("  ✅ 评测 API 端点全部通过！")

    except ImportError:
        print("  [!] fastapi.testclient 未安装，跳过 API 测试")

    # ---------------------------------------------------------------
    # 清理
    # ---------------------------------------------------------------
    print("\n[清理]...")
    import shutil

    mgr.delete_kb(kb_id)

    for d in [TEST_DIR, "./test_eval_kb"]:
        dpath = os.path.abspath(d)
        if os.path.exists(dpath):
            try:
                shutil.rmtree(dpath)
            except PermissionError:
                import time
                time.sleep(0.2)
                try:
                    shutil.rmtree(dpath)
                except PermissionError:
                    print(f"  [WARN] 无法完全清理 {dpath}")

    print("[OK] 清理完成")

    # ---------------------------------------------------------------
    print()
    print("=" * 60)
    if all_passed:
        print("✅ Module 6 评测平台集成测试全部通过！")
        print()
        print("评测功能：")
        print("  - 评测集管理（新增/删除/筛选/统计）")
        print("  - 4 项指标（Faithfulness/Relevancy/Precision/Recall）")
        print("  - A/B 对比实验（与历史实验对比）")
        print("  - 难度/类别分组统计")
        print()
        print("全部 6 个模块就绪：")
        print("  engine.py        → MiniRAG 图索引 + DeepSeek LLM")
        print("  hybrid_search.py  → BM25 + RRF 混合检索")
        print("  faithfulness.py   → 幻觉检测 + 自动重检索")
        print("  knowledge_base.py → 多知识库 CRUD + 文档管理")
        print("  multi_tenant.py   → 三角色 + 租户隔离 + 权限矩阵")
        print("  eval_platform.py  → A/B 对比评测 + 4 项指标")
        print(f"  api.py            → FastAPI REST 接口（22 个端点）")
        print()
        print("启动服务器: python main.py server")
    else:
        print("❌ 部分测试失败，请检查上方日志")
    print("=" * 60)


if __name__ == "__main__":
    main()
