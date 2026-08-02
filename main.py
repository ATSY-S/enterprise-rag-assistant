"""
============================================================================
启动入口：多种运行模式
============================================================================

用法：
    # 启动 API 服务器
    python main.py server

    # 命令行交互式查询
    python main.py cli --kb-id kb_demo

    # 执行评测
    python main.py eval --experiment baseline_v1
============================================================================
"""

import sys
import os

# 确保 src 在 path 中
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.knowledge_base import KnowledgeBaseManager
from src.engine import create_engine


def mode_server():
    """启动 FastAPI 服务器"""
    from src.api import create_app, run_server
    print("启动 API 服务器: http://localhost:8000/docs")
    run_server()


def mode_cli():
    """命令行交互模式"""
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb-id", default="kb_default")
    args = parser.parse_args()

    kb_mgr = KnowledgeBaseManager("./kb_data")

    # 确保知识库存在
    kb = kb_mgr.get_kb(args.kb_id)
    if not kb:
        print(f"知识库 {args.kb_id} 不存在，自动创建...")
        result = kb_mgr.create_kb(
            name="默认知识库",
            description="命令行测试知识库",
        )
        kb_id = result["id"]
        print(f"已创建知识库: {kb_id}")
    else:
        kb_id = args.kb_id

    engine = kb_mgr.get_engine(kb_id)
    if not engine:
        print("引擎未初始化，请先上传文档。")
        return

    print(f"\n知识库 [{kb_id}] 就绪。输入 /exit 退出，/stats 查看统计。")
    print("输入 /pipeline 切换到带幻觉校验的管道查询\n")

    while True:
        try:
            question = input(">>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见！")
            break

        if not question:
            continue
        if question == "/exit":
            break
        if question == "/stats":
            stats = kb_mgr.get_usage_stats(kb_id)
            print(f"查询次数: {stats.get('query_count', 0)}")
            print(f"文档数: {stats.get('doc_count', 0)}")
            continue
        if question == "/pipeline":
            pipeline = kb_mgr.get_query_pipeline(kb_id)
            if pipeline:
                print("[OK] 已切换到 VerifiedQueryPipeline 模式")
                while True:
                    try:
                        q = input("pipeline> ").strip()
                    except (EOFError, KeyboardInterrupt):
                        break
                    if not q:
                        continue
                    if q == "/exit" or q == "/simple":
                        break
                    kb_mgr.record_query(kb_id)
                    result = pipeline.query(q)
                    print(f"\n{result['answer']}")
                    print(f"[faithfulness={result['faithfulness']}, retries={result['retries']}]\n")
                continue
            else:
                print("[!] 管道不可用")
                continue

        kb_mgr.record_query(kb_id)
        result = engine.query(question)
        print(f"\n{result['answer']}\n")


def mode_eval():
    """执行评测"""
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment", default="baseline")
    parser.add_argument("--kb-id")
    args = parser.parse_args()

    from src.faithfulness import FaithfulnessChecker
    from src.eval_platform import EvalPlatform

    kb_mgr = KnowledgeBaseManager("./kb_data")
    platform = EvalPlatform(kb_manager=kb_mgr, eval_dir="./eval_data")

    # 初始化演示题目
    if platform.get_question_count()["total"] == 0:
        ids = platform.seed_demo_questions()
        print(f"已初始化 {len(ids)} 道演示评测题")

    print(f"评测集题目数: {platform.get_question_count()['total']}")
    print(f"历史报告数: {len(platform.list_reports())}")
    print()

    # 如果指定了 kb_id，执行评测
    if args.kb_id:
        print(f"开始评测: {args.experiment}, KB: {args.kb_id}")
        report = platform.run_eval(
            experiment_name=args.experiment,
            kb_id=args.kb_id,
        )
        s = report.get("summary", {})
        print(f"  题目数: {s.get('total_questions')}")
        print(f"  通过率: {s.get('pass_rate')}")
        print(f"  平均 faithfulness: {s.get('avg_faithfulness')}")
        print(f"  平均查询耗时: {s.get('avg_query_time_ms')}ms")
    else:
        # 列出可用的 KB
        kbs = kb_mgr.list_kbs()
        if kbs:
            print("可用的知识库:")
            for kb in kbs:
                print(f"  - {kb['id']} ({kb['name']})")
        else:
            print("[!] 没有可用的知识库，请先 python main.py cli 创建并上传文档")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)

    mode = sys.argv[1]
    if mode == "server":
        mode_server()
    elif mode == "cli":
        mode_cli()
    elif mode == "eval":
        mode_eval()
    else:
        print(f"未知模式: {mode}")
        print(__doc__)
