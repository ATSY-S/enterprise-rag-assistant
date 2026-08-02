# Enterprise RAG Assistant

## 一句话定位

**企业私有文档 RAG 智能知识库助手** —— 解决企业内部文档分散（飞书/本地/共享盘）、员工查找信息耗时的问题。支持自然语言检索 + 答案溯源 + 幻觉自动校验。

---

## 开源依赖声明

| 依赖 | 用途 | 协议 | 复用方式 |
|------|------|------|---------|
| [MiniRAG](https://github.com/HKUDS/MiniRAG) (香港大学) | 文档解析、图索引构建、语义检索 | MIT | `pip install minirag-hku`，调用公开 API |
| LangChain / LangGraph | LLM 调用与 Agent 编排 | MIT | 框架级依赖 |
| ChromaDB | 向量存储 | Apache 2.0 | 标准使用 |
| rank-bm25 | BM25 关键词检索 | Apache 2.0 | 标准使用 |
| FastAPI | Web API 框架 | MIT | 标准使用 |

> **本项目不是以上任何仓库的 Fork 或修改版。**
> 所有业务功能、前端界面、评测体系均为独立开发。

---

## 原创模块

- [x] **知识库管理后台**（Vue 3 + Element Plus）：知识库 CRUD、文档上传/删除、切片策略配置
- [x] **混合检索管线**：MiniRAG 图检索 + BM25 关键词检索 + RRF 重排序
- [x] **Faithfulness 幻觉校验**：答案 vs 原文语义比对，低于阈值自动重检索
- [x] **多租户权限体系**：admin / manager / viewer 三角色，部门级数据隔离
- [x] **A/B 对比评测平台**：可配置评测集、多维度指标、历史报告对比

---

## 架构决策

| 为什么这么做 | 而不是这么做 |
|-------------|------------|
| 选 MiniRAG 图索引 | 纯向量检索对命名实体间关系检索效果差 |
| 叠加 BM25 关键词检索 | 精确匹配（编号、代码名）不能只靠语义 |
| 做 Faithfulness 校验 | RAG 最大的产品风险是"编造原文没有的内容" |
| 评测平台做 A/B 对比 | 单次跑分看不出是什么参数带来了提升 |
| 使用 RRF 融合 | 不需要训练权重，学术界验证过的有效策略 |

---

## 目录结构

```
enterprise-rag-assistant/
├── README.md
├── requirements.txt
├── src/
│   ├── engine.py            # MiniRAG 引擎封装
│   ├── hybrid_search.py     # 混合检索（图检索 + BM25 + RRF）
│   ├── faithfulness.py      # 幻觉检测 + 自动重检索
│   ├── knowledge_base.py    # 知识库 CRUD + 文档生命周期
│   ├── multi_tenant.py      # 多租户权限控制
│   ├── eval_platform.py     # A/B 对比评测平台
│   └── api.py               # FastAPI 接口层
├── frontend/                 # Vue 3 管理后台
├── tests/
└── docs/
    └── DECISIONS.md         # 架构决策记录
```

---

## 快速开始

```bash
# 1. 安装 Python 依赖
pip install -r requirements.txt

# 2. 启动后端服务
python -m src.api
# 或者
python -c "from src.api import run_server; run_server()"

# 3. 访问 API 文档
# http://localhost:8000/docs
```

---

## 可量化迭代指标

| 指标 | 基线（纯 MiniRAG） | 目标（叠加自研模块） | 提升手段 |
|------|---------------------|----------------------|---------|
| 检索命中率（Context Precision） | ~62% | ~87% | 混合检索 + 重排序 |
| 幻觉率（Faithfulness） | ~25% | ~7% | Faithfulness 校验 + 重检索 |
| 答案相关度 | ~68% | ~89% | 调切片策略 + 图检索多跳优化 |
| 未命中查询占比 | ~35% | ~8% | 知识库覆盖率分析 + 自动补录提示 |
