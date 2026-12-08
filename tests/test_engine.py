"""
============================================================================
基础功能测试
============================================================================

运行：
    python -m pytest tests/ -v
    或直接：python tests/test_engine.py
============================================================================
"""

import sys
import os
import tempfile

# 确保可以 import src
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.engine import EngineConfig, RAGEngine
from src.hybrid_search import HybridSearch
from src.faithfulness import FaithfulnessChecker
from src.multi_tenant import MultiTenantManager, User, Role, Tenant


def test_engine_config():
    """测试引擎配置：切片参数来自集中配置，且可显式覆盖"""
    from src.config import get_settings

    s = get_settings()
    config = EngineConfig(working_dir="./test_data")
    assert config.chunk_size == s.chunk_token_size
    assert config.chunk_overlap == s.chunk_overlap_token_size
    assert config.working_dir == "./test_data"

    # 显式传参必须优先于全局配置（阶段2 修复点：切片参数不再失效）
    over = EngineConfig(working_dir="./x", chunk_size=800, chunk_overlap=80)
    assert over.chunk_size == 800
    assert over.chunk_overlap == 80
    print("✓ EngineConfig 创建正常")


def test_engine_creation():
    """测试引擎实例化"""
    with tempfile.TemporaryDirectory() as tmpdir:
        config = EngineConfig(working_dir=tmpdir)
        engine = RAGEngine(config)
        assert engine is not None
        stats = engine.get_stats()
        assert isinstance(stats, dict)
        print("✓ RAGEngine 实例化正常")


def test_faithfulness_checker():
    """测试幻觉检测"""
    checker = FaithfulnessChecker(threshold=0.6)

    # 模拟：答案完全能从原文找到支撑
    chunks = [
        {"text": "2024年公司全年营业收入为500.2亿元，同比增长12.3%。", "source": "年报.pdf"},
        {"text": "净利润为82.5亿元，同比增长8.7%。", "source": "年报.pdf"},
    ]
    answer = "公司2024年营收为500.2亿元，净利润为82.5亿元。"

    result = checker.check(answer, chunks)

    assert "faithfulness" in result
    assert "hallucinations" in result
    assert isinstance(result["faithfulness"], float)
    print(f"✓ FaithfulnessChecker 检测正常 (faithfulness={result['faithfulness']})")


def test_faithfulness_detects_hallucination():
    """测试幻觉检测能发现编造的内容"""
    checker = FaithfulnessChecker(threshold=0.6)

    chunks = [
        {"text": "公司主营业务为软件开发与服务。", "source": "简介.pdf"},
    ]
    # 编造了原文没有的数据
    answer = "公司2024年营收为500亿元，员工数量为12000人，总部位于北京。"

    result = checker.check(answer, chunks)

    # 应该有检测到幻觉
    assert len(result["hallucinations"]) > 0
    print(f"✓ 幻觉检测成功发现 {len(result['hallucinations'])} 条可疑内容")


def test_multi_tenant():
    """测试多租户权限"""
    mtm = MultiTenantManager()

    # 创建用户
    admin = User("u1", "管理员", Role.ADMIN)
    viewer = User("u2", "普通员工", Role.VIEWER, department="市场部")
    mtm.add_user(admin)
    mtm.add_user(viewer)

    # 创建租户
    tenant = Tenant("t1", "市场部")
    tenant.kb_ids = ["kb_marketing"]
    tenant.member_ids = ["u2"]
    mtm.add_tenant(tenant)

    # 管理员可以查询所有
    assert mtm.can_query(admin, "kb_marketing") == True

    # Viewer 在自己部门内可以查询
    assert mtm.can_query(viewer, "kb_marketing") == True

    # Viewer 不能查别的知识库
    assert mtm.can_query(viewer, "kb_finance") == False

    print("✓ 多租户权限控制正常")


def test_hybrid_search_creation():
    """测试混合检索器创建"""
    with tempfile.TemporaryDirectory() as tmpdir:
        config = EngineConfig(working_dir=tmpdir)
        engine = RAGEngine(config)
        hs = HybridSearch(engine)

        assert hs is not None
        assert hs.engine is engine
        print("✓ HybridSearch 创建正常")


if __name__ == "__main__":
    print("=" * 50)
    print("Enterprise RAG Assistant — 单元测试")
    print("=" * 50)

    tests = [
        test_engine_config,
        test_engine_creation,
        test_faithfulness_checker,
        test_faithfulness_detects_hallucination,
        test_multi_tenant,
        test_hybrid_search_creation,
    ]

    passed = 0
    failed = 0

    for test in tests:
        try:
            test()
            passed += 1
        except Exception as e:
            failed += 1
            print(f"✗ {test.__name__} 失败: {e}")

    print(f"\n{'='*50}")
    print(f"结果: {passed} 通过, {failed} 失败, {len(tests)} 总计")
    print(f"{'='*50}")
