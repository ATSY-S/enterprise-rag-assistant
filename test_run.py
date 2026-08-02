"""
============================================================================
首次启动验证脚本
============================================================================

运行：
    python test_run.py

这个脚本会：
  1. 加载 .env 中的 API Key
  2. 初始化 MiniRAG + DeepSeek LLM + HuggingFace Embedding
  3. 索引 sample_doc.txt
  4. 执行一次查询
  5. 打印结果

首次运行会下载 HuggingFace 模型（~80MB），请耐心等待。
============================================================================
"""

import sys
import os

# Windows 终端 GBK 编码修复（tqdm 进度条用了 unicode 字符）
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 确保在项目根目录
os.chdir(os.path.dirname(os.path.abspath(__file__)))

from src.engine import EngineConfig, RAGEngine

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


def main():
    print("=" * 50)
    print("Enterprise RAG Assistant — 首次启动验证")
    print("=" * 50)
    print()

    # 1. 检查 .env
    if not os.path.exists(".env"):
        print("[!] 未找到 .env 文件，请先配置 API Key")
        print("    参考: cp .env.example .env 然后填入你的 DeepSeek Key")
        return

    from dotenv import load_dotenv
    load_dotenv()

    api_key = os.getenv("OPENAI_API_KEY", "")
    if not api_key or "你的key" in api_key:
        print("[!] 请先在 .env 中填入你的 DeepSeek API Key")
        return

    print(f"[OK] API Key 已配置")
    print(f"[OK] LLM: {os.getenv('LLM_MODEL', 'deepseek-chat')}")
    print(f"[OK] API Base: {os.getenv('OPENAI_API_BASE', 'https://api.deepseek.com/v1')}")
    print()

    # 2. 创建引擎
    print("[...] 正在初始化引擎（首次会下载 Embedding 模型 ~80MB）...")
    try:
        config = EngineConfig(working_dir="./test_kb_data")
        engine = RAGEngine(config)
        # 触发初始化
        engine._get_rag()
        print("[OK] 引擎初始化完成")
    except Exception as e:
        print(f"[X] 引擎初始化失败: {e}")
        print()
        print("常见问题：")
        print("  1. 网络问题导致 HuggingFace 模型下载失败 → 设置 HF_ENDPOINT=https://hf-mirror.com")
        print("  2. DeepSeek API Key 无效 → 检查 .env 中的 OPENAI_API_KEY")
        return

    print()

    # 3. 索引文档
    print("[...] 正在索引示例文档...")
    result = engine.index_text(SAMPLE_DOC, "sample_report.txt")
    if result["success"]:
        print(f"[OK] 文档索引成功 (共 {result['indexed_count']} 篇)")
    else:
        print(f"[X] 索引失败: {result.get('error')}")
        return

    print()

    # 4. 查询测试（LLM 生成答案）
    questions = [
        "学院2024年新增了多少项国家自然科学基金项目？总经费多少？",
        "2024届毕业生就业率是多少？有多少人去了字节跳动？",
    ]

    for q in questions:
        print(f"[Query] {q}")
        print("[...] 查询中...")
        result = engine.query(q, mode="mini")
        if result["status"] == "ok":
            answer_preview = result["answer"][:120].replace("\n", " ")
            print(f"[Answer] {answer_preview}...")
        else:
            print(f"[X] {result['answer']}")
        print(f"[Time]  {result['query_time_ms']}ms")
        print()

    # 5. 混合检索测试
    print("=" * 30)
    print("混合检索测试（图检索 + BM25 + RRF）")
    print("=" * 30)
    from src.hybrid_search import HybridSearch

    hs = HybridSearch()
    chunk_count = hs.build_from_documents(engine.get_documents_for_bm25())
    print(f"[OK] BM25 索引已构建 ({chunk_count} chunks)")

    # 仅检索（不生成答案）
    retrieved = hs.search(engine, "字节跳动 就业 毕业生", top_k=5)
    if retrieved:
        print(f"[OK] 混合检索返回 {len(retrieved)} 条结果")
        for i, item in enumerate(retrieved[:3]):
            source = item.get("source", "?")
            score = item.get("score", 0)
            frm = item.get("from", "?")
            text_preview = item.get("text", "")[:60].replace("\n", " ")
            print(f"  #{i+1} [{frm}] score={score:.4f} src={source}")
            print(f"      \"{text_preview}...\"")
    else:
        print("[X] 未检索到结果")

    print()

    # 6. Faithfulness 幻觉检测测试
    print("=" * 30)
    print("幻觉检测测试（Faithfulness Checker）")
    print("=" * 30)
    from src.faithfulness import FaithfulnessChecker, VerifiedQueryPipeline

    # 模拟一个包含"幻觉"的答案做对比
    checker = FaithfulnessChecker(threshold=0.6)

    # 正常答案
    good_answer = "学院新增3项国家自然科学基金项目，总经费240万元。2024届毕业生就业率92.5%，其中15人进入字节跳动。"
    chunks_for_check = [
        {"text": "新增国家自然科学基金项目 3 项，总经费 240 万元", "source": "报告.txt"},
        {"text": "2024届毕业生共计 320 人，初次就业率 92.5%", "source": "报告.txt"},
        {"text": "字节跳动 15 人", "source": "报告.txt"},
    ]
    result_good = checker.check(good_answer, chunks_for_check)
    print(f"[正常答案] faithfulness={result_good['faithfulness']} passed={result_good['passed']}")
    print(f"  事实数={result_good['details']['total_claims']} 支撑={result_good['details']['supported_claims']} 可疑={result_good['details']['unsupported_claims']}")
    if result_good["hallucinations"]:
        for h in result_good["hallucinations"]:
            print(f"  [可疑] \"{h['claim'][:50]}...\" → {h['reason']}")

    # 包含编造数据的答案
    bad_answer = "学院新增5项国家自然科学基金项目，总经费500万元。毕业生就业率100%，其中50人进入字节跳动。"
    result_bad = checker.check(bad_answer, chunks_for_check)
    print(f"[含幻觉答案] faithfulness={result_bad['faithfulness']} passed={result_bad['passed']}")
    print(f"  事实数={result_bad['details']['total_claims']} 支撑={result_bad['details']['supported_claims']} 可疑={result_bad['details']['unsupported_claims']}")
    if result_bad["hallucinations"]:
        for h in result_bad["hallucinations"]:
            print(f"  [可疑] \"{h['claim'][:50]}...\" → {h['reason']}")

    # 实测：从 engine 拿真实答案做校验
    print()
    print("[实测] 真实答案校验...")
    last_answer = engine.query("2024届毕业生就业率是多少？", mode="mini")
    chunks_for_real = hs.search(engine, "毕业生 就业率 字节跳动", top_k=5)
    if last_answer["status"] == "ok" and chunks_for_real:
        real_check = checker.check(last_answer["answer"], chunks_for_real)
        print(f"  faithfulness={real_check['faithfulness']} passed={real_check['passed']}")
        print(f"  事实数={real_check['details']['total_claims']} 支撑={real_check['details']['supported_claims']} 可疑={real_check['details']['unsupported_claims']}")

    print()

    # 7. 清理
    print("[...] 清理测试数据...")
    engine.clear()
    print("[OK] 测试数据已清理")

    print()
    print("=" * 50)
    print("验证完成！引擎可以正常工作。")
    print("下一步: python main.py server 启动 API 服务")
    print("=" * 50)


if __name__ == "__main__":
    main()
