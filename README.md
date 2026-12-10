# 企业私有知识库智能问答系统 — 基于 MiniRAG 图索引 + Vue 3 全栈 RAG 平台

![CI](https://github.com/ATSY-S/enterprise-rag-assistant/actions/workflows/ci.yml/badge.svg)

**Enterprise RAG Assistant** — 面向企业员工的私有知识库智能问答平台。上传 PDF/Word/PPT 文档后自动构建语义索引，支持自然语言问答、幻觉可信度评分、原文溯源、多租户权限隔离，内置 A/B 对比评测平台量化检索效果。

![Python](https://img.shields.io/badge/Python-3.12+-blue) ![FastAPI](https://img.shields.io/badge/FastAPI-0.115-green) ![Vue](https://img.shields.io/badge/Vue-3.5-brightgreen) ![TypeScript](https://img.shields.io/badge/TypeScript-5.7-blue) ![MiniRAG](https://img.shields.io/badge/MiniRAG-Graph_Index-orange) ![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-purple) ![License](https://img.shields.io/badge/License-MIT-lightgrey)

| 特性 | 说明 |
|------|------|
| 📄 多格式上传 | PDF / Word / PPT / TXT / Markdown 自动解析 |
| 🔍 混合检索 | MiniRAG 图拓扑检索 + BM25 关键词 + RRF 融合排序 |
| ✅ 幻觉校验 | 数字锚点策略，可信度 < 60% 自动重检索 |
| 📎 原文溯源 | 每条答案附引用片段，点击展开查看原文 |
| 👥 多租户 RBAC | admin / manager / viewer 三级角色，部门级数据隔离 |
| 📊 A/B 评测 | 多维度指标 + 失败分布饼图 + 历史对比 + 导出 CSV |
| 🎨 飞书 B 端设计 | 低饱和配色、克制动效、信息层级优先 |

**想快速判断这个项目**：[docs/DECISION_TABLE.md](docs/DECISION_TABLE.md) —— 11 条主线决策 + 8 条用户可见 bug 的修复证据，一页读完；被追问时看 [docs/INTERVIEW_QA.md](docs/INTERVIEW_QA.md)。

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
- [x] **答案缓存**：同问题 2 小时内复用已校验结果（1.5s → 3ms），带内容指纹自动失效
- [x] **引用 span 对齐**：生成时标的 `[n]` 直接当证据指针，断言逐条落在自己引用的片段上就跳过 LLM 校验（900ms → 6ms，实测 50%~62% 命中）

---

## 架构决策

三条最关键的（完整 19 条见 **[docs/DECISION_TABLE.md](docs/DECISION_TABLE.md)**，一页读完）：

| 决策 | 备选 | 决定它的数字 |
|---|---|---|
| 中文向量模型换 bge-small-zh-v1.5 | 英文默认 all-MiniLM-L6-v2 | Recall@1 **6.67% → 25.91%**，MRR 0.296 → 0.692 |
| 重排默认关闭，做成「高精度模式」 | 默认开启 CrossEncoder | Recall@1 +38.9pp，但耗时 **141ms → 4909ms**（35×）——取舍交给用户 |
| 幻觉校验做应用层且与生成共用片段 | 靠 prompt 自觉 / 两套检索 | 「A 卷答题 B 卷判分」时分数再高也没验证到模型真看到的上下文 |

其余方向性选择：MiniRAG 图索引（而非纯向量）、BM25 叠加精确匹配、RRF 无需训练即融合、
单镜像单端口（ADR-027）、liveness 与 readiness 分离（ADR-028）、
演示数据用预建索引快照（ADR-029）、平台按 675MB 实测内存选 HF Spaces（ADR-030）。

---

## 质量门禁

**每次提交自动跑**（`.github/workflows/ci.yml`）—— 不依赖 API Key，不联网调模型：

| job | 检查 |
|---|---|
| `backend` | `pytest tests/` —— 163 个单测（重依赖全 mock） |
| `frontend` | `npm test`（52 个纯函数单测）→ `npm ci && npm run build`（build 内含 `vue-tsc` 类型检查） |
| `e2e` | 用 `seed_kb_data/` 起真实服务 → `verify_deploy`（部署形态 11 项）+ `verify_tokens`（度量与空态，无头 Chrome 提供 CDP） |
| `dockerfile` | `verify_dockerfile` —— 镜像构建上下文离线审计（COPY 源/忽略规则/ENV 键/git+ 依赖） |
| `secret-scan` | 断言 `.env` / 私钥 / `kb_data/` 未入库 |

**演示数据随仓库走**：`seed_kb_data/` 是预建索引的只读快照（2.1MB / 15 文件），
clone 后无需任何 LLM 调用即可拉起一个有内容的库；`kb_data/` 是运行时目录，不入库。
两者分开，否则跑一次查询就会让 `git status` 变脏。

**本地手动跑**（需要真实问答，即 LLM Key 与本地模型缓存，故未进 CI —— 让门禁依赖
「境外 runner 能否连上 DeepSeek」的话，失败时分不清是代码坏了还是网络抖了）：

```bash
# 先起服务并等到就绪，再跑门禁。
# 不起实例直接跑 verify_* 会抛 httpx.ConnectError —— 那个报错长得像代码坏了，
# 实际只是没开机。dev.ps1 就是为了消掉这一类假失败。
./dev.bat start              # 默认 8099（对齐下面所有脚本），等到 /api/ready 才返回
./dev.bat start -WithEdge    # 顺带拉起无头 Edge 的 9222（CDP 脚本要用）
./dev.bat status             # pid / 端口 / ready / 该跑哪几个门禁
./dev.bat logs               # loguru 日志末 40 行
./dev.bat stop               # pid 文件 + 端口兜底两路清理

python -m pytest tests/ -q                      # 163 个单测
python scripts/verify_deploy.py                 # 部署形态 11 项（不需要 LLM）
python scripts/verify_stream.py                 # SSE 协议与断连
python scripts/verify_thought_chain.py          # 思考链耗时
python scripts/verify_citations.py              # 引用角标联动
python scripts/verify_eval_trend.py             # 评测趋势与抽屉
python scripts/verify_qa_states.py              # 问答六态
python scripts/verify_single_port.py            # 单端口托管 7 项
python scripts/verify_frontend.py               # 页面骨架与路由
python scripts/verify_precision_ui.py           # 高精度模式开关
python scripts/verify_high_precision.py         # 重排生效验证
python scripts/probe_sse_timing.py              # SSE 逐字节到达时序
python scripts/verify_latency.py --runs 5       # 首答 vs 完成耗时（P50/P95，会调 LLM）
python scripts/verify_progressive.py            # 前端正文是否真的早于可信度出现
python scripts/verify_cache.py                  # 答案缓存 23 项（命中/一致/指标未掺水）
python scripts/verify_cache_ui.py               # 前端缓存命中是否即时出字并如实标注
python scripts/verify_routing.py                # 校验分流 15 项（机制自检 + 快校不许放过坏答案）
python scripts/verify_cite_align.py             # 引用对齐 21 项（固定答案对照 NLI，不许放过坏断言）
```

这 12 个脚本多数通过 CDP 驱动真实浏览器，量 `getBoundingClientRect`
而不是查类名 —— 类名断言只能证明"代码写了"，尺寸断言才能证明"用户看得对"。
（`probe_sse_timing` 例外：它直接逐字节读 SSE 流，量的是到达时刻。）

`verify_latency` 与 `verify_progressive` 是「答案先推」改造的回归门禁：
前者量后端事件顺序与 P50/P95，后者用 40ms 粒度的 DOM 轮询证明**用户真的提前看到了字**。
两者都要真调 LLM，所以不进 CI —— 让门禁依赖上游模型可用性，失败时就分不清
是代码坏了还是网络抖了。

`verify_cache` / `verify_cache_ui` 是「答案缓存」的回归门禁（ADR-050）。
它们盯的不是「命中了没有」，而是**命中之后有没有把话说全**：
`query_time_ms` 必须仍是原始成本（缓存不许让指标变漂亮）、SSE 仍要推完整的
draft/verified（否则前端一直转圈）、页面要明说「缓存命中」并给出原始耗时。
注意：耗时与 UI 类门禁都显式绕过缓存或先清缓存 —— 命中时链路只剩一步，
拿它去验「首答早于完成」量的不是同一条路径。

`verify_routing` 是「校验分流」的门禁（ADR-051），它先做机制自检（合成样本必须
触发快校且不调 LLM），再对真实语料跑「全 LLM / 允许分流」两遍做对照——
快校一旦放过 LLM 会判不合格的答案就直接红。**它同时会报分流率**：
本项目语料的分流率是 0%，所以这个功能默认关闭，脚本不会因此失败。

`verify_cite_align` 是「引用对齐」的门禁（ADR-052）。它比上面那个严格一档：
对照用的两遍校验跑在**同一份 (answer, chunks)** 上（进程内固定输入），
所以「对齐说 supported、NLI 说不行」一定是放水，而不是两次答案不同造成的假象
（ADR-053 记录了第一次诊断就是被这件事骗的）。它同时报对齐率与校验耗时，
并要求「对齐必须比 NLI 快」——省不出时间的优化不值得留一条代码路径。

`dev.ps1` 与 `dev.bat` 是同一份逻辑：`.ps1` 带 BOM、可被 PowerShell 正确解析；
`.bat` 只是加了 `-ExecutionPolicy Bypass` 的包装（Windows 默认 Restricted，
直接敲 `.ps1` 会被拒），所以**用 `.bat` 那一份**。

---

## 目录结构

```
enterprise-rag-assistant/
├── README.md
├── requirements.txt
├── Dockerfile               # 多阶段：node 构建前端 → python 运行（单镜像单端口）
├── .dockerignore
├── render.yaml              # Render 备用清单（免费层内存不够，见 docs/DEPLOY.md）
├── deploy/
│   └── hf-space-README.md   # HF Spaces 的 frontmatter 模板
├── src/
│   ├── config.py            # 集中式强类型配置（pydantic-settings）
│   ├── security.py          # JWT / 密码哈希 / 文件名校验
│   ├── logging_config.py    # loguru 结构化日志 + request_id
│   ├── preflight.py         # 启动自检（数据目录/密钥/模型/前端产物）+ readiness
│   ├── bootstrap.py         # 工作目录引导（种子快照恢复 / 后台导入 / 演示密码）
│   ├── static_site.py       # 前端同域托管（SPA fallback + 分级缓存头）
│   ├── engine.py            # MiniRAG 引擎封装（检索内核 + LLM 客户端复用）
│   ├── rag/                 # 检索层
│   │   ├── chunking.py      #   切片（可复现 chunk_id）+ 中文分词降级
│   │   ├── bm25_store.py    #   关键词索引（落盘 + 缓存 + 线程安全）
│   │   ├── fusion.py        #   RRF 融合（跨通道去重）
│   │   ├── rerank.py        #   交叉编码器精排（可关闭 / 自动降级）
│   │   └── hybrid.py        #   召回编排：图/语义 + BM25 → 融合 → 精排
│   ├── generation.py        # 用固定片段生成答案（上下文可控）
│   ├── grounding.py         # 事实验证（LLM NLI + 规则兜底）
│   ├── pipeline.py          # 校验管道（真重检索 + 异步 + 降级）
│   ├── hybrid_search.py     # 兼容层（已废弃，转发到 src/rag）
│   ├── faithfulness.py      # 兼容层（已废弃，转发到 grounding/pipeline）
│   ├── knowledge_base.py    # 知识库 CRUD + 文档生命周期
│   ├── multi_tenant.py      # 多租户权限控制
│   ├── eval_platform.py     # A/B 对比评测平台
│   └── api.py               # FastAPI 接口层
├── frontend/                 # Vue 3 管理后台
├── scripts/                  # 评测 / 诊断 / 验收脚本
├── tests/
└── docs/
    ├── DECISIONS.md         # 架构决策记录
    └── DEPLOY.md            # 部署手册（平台选型、故障对照、安全清单）
```

---

## 快速开始

```bash
# 0. 前置：Python 3.12
python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # macOS / Linux

# 1. 安装依赖
#    注意 MiniRAG 的两个坑（详见 requirements.txt 注释）：
#    · PyPI 上的 minirag-hku 0.0.2 是旧快照，缺 llm/hf.py，import 会失败 → 必须走 GitHub 源码
#    · MiniRAG 自己不声明依赖 → 宿主必须补齐 nano-vectordb / tiktoken / json_repair / rouge 等
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

# 2. 配置
copy .env.example .env
# 必填 OPENAI_API_KEY（DeepSeek 兼容接口）
# 中文向量模型默认 BAAI/bge-small-zh-v1.5；国内下载可先设置：
# set HF_ENDPOINT=https://hf-mirror.com

# 3. 启动后端
python main.py server
# http://localhost:8000/docs
# 演示账号：admin / zhangsan / lisi
#   local 模式密码 demo1234；APP_ENV=production 时未设 DEMO_PASSWORD 会生成随机密码并打印到启动日志

# 3.1 启动前端（另开一个终端）
cd frontend
npm install
npm run dev
# http://127.0.0.1:5173 —— 未登录会自动跳 /login，登录后按角色显示菜单
# /api 已由 vite proxy 转发到 8000，无需配 CORS
#
# 或者不启 vite：先 npm run build，再直接访问后端的 8000 端口。
# 后端会自动托管 frontend/dist（单服务模式，与线上部署完全一致，见 docs/DEPLOY.md）

# 3.2 前端验收（CDP 驱动无头 Edge 做真操作，非编译检查）
#     前置：后端 + vite dev 均在跑，Edge 已开 --remote-debugging-port=9222
python scripts/verify_frontend.py      # 鉴权闭环：拦截 / 登录 / 持久化 / 角色隔离
python scripts/verify_qa_states.py     # 问答六态：拒答不显示 0%、引用不显示 NaN（会真调 LLM 提 2 问）
python scripts/verify_precision_ui.py  # 高精度开关：预热提示 / 已重排 / 刷新保留 / 关掉回退（真提 2 问）

# 3.3 高精度重排验收（接口层，不点界面）
python scripts/verify_high_precision.py
#   8 项检查：不开不重排、开了真重排、耗时被记录、两次排序确实不同、模型只加载一次

# 4. 真实端到端评测（真调 LLM：建图 → 检索 → 生成 → 校验，含 5 道陷阱题）
python scripts/run_real_eval.py
#   每题默认跑 3 次取中位数，并固定输入重复校验 3 次量「校验器翻转率」；
#   跑一次出的分不可复现（分母 2~6 在动 + NLI 自身会翻，见 ADR-053/055）。
#   赶时间用 --repeat 1 --verify-repeat 1，报告会显示极差 0 但 n=1，一眼看出不可复现。

# 5. 检索层 A/B（纯检索，不花钱）
python scripts/compare_embeddings.py          # 向量模型：MiniLM vs bge-small-zh
python scripts/compare_rerank.py              # 重排开关：纯 RRF vs RRF+CrossEncoder
#   重排需先把权重放到 models/bge-reranker-base/（1.1GB），否则脚本会明确报错退出

# 6. 回归测试
python -m pytest tests -q          # 163 个单测
python tests/test_rag_pipeline.py  # 53 条脚本式断言
python tests/test_kb_metadata.py   # 6 条元数据计数断言

# 7. 部署形态验收（单端口 + 生产模式，不需要 Docker）
cd frontend && npm run build && cd ..
WORKING_DIR=/tmp/demo_kb DEMO_SEED_DIR=./kb_data DEMO_PASSWORD=demo1234 \
PORT=8099 APP_ENV=production python main.py server
python scripts/verify_deploy.py --with-query   # 接口层 13 项
python scripts/verify_single_port.py           # 浏览器层 7 项（需 Edge 开 9222）
python scripts/measure_memory.py               # 内存预算实测，选平台用
```

> 部署完整步骤、平台选型（为什么不用 Render 免费层）、故障对照表见
> **[docs/DEPLOY.md](docs/DEPLOY.md)**。一句话版本：单镜像单端口，
> 推 HF Spaces（Docker SDK，免费 16GB）；本地实测常驻 675MB。
>
> **只想马上发个链接给人看**：本机起生产模式 + `scripts/expose_public.bat`
> （Cloudflare Quick Tunnel，零账号，5 分钟），见 DEPLOY.md 第零节。
> 代价是电脑必须开着、域名每次变——长期展示仍应走 HF Spaces。

---

## 实测指标（2026-12-05，真实语料 + 真实 LLM）

**评测口径**：3 篇企业文档（约 7,000 字）+ 10 道题
（5 道业务题 + 5 道陷阱题：缺信息 / 称谓差异 / 易混淆部门 / 易混淆金额 / 反事实）。

| 指标 | 修复前 | 修复后 | 说明 |
|------|--------|--------|------|
| 召回覆盖率 | 66.7% | **100%** | 期望关键串是否出现在召回片段里 |
| 平均 faithfulness | 0.70 | **0.85** | LLM NLI 逐条断言判定；**分母只含真正打分的题** |
| 平均查询耗时 | 2006 ms | **1212 ms** | 少掉一次关键词抽取 LLM 调用 |
| 建库耗时（3 篇） | 119 s | **42 s** | 切片粒度从 1200tok 调到 400tok |
| 陷阱题判断正确 | 3/5 | **4/5** | 唯一遗漏是「CEO 称谓差异」偏保守 |

> faithfulness 的口径（ADR-024）：拒答 / 抽不出断言 → `null`（不适用），不是 0 分。
> 把"拒答"记成"可信度 0%"会诱导调参往"更爱编"的方向走，均值也会被稀释。

**检索层 embedding A/B**（控制变量：同 29 个片段、同 10 个问题，只换向量模型；
原始输出与复现命令见 **[eval_runs/RETRIEVAL_AB.md](eval_runs/RETRIEVAL_AB.md)**）：

| embedding | Recall@1 | Recall@3 | Recall@6 | MRR |
|-----------|----------|----------|----------|-----|
| all-MiniLM-L6-v2（英文） | 6.67% | 7.58% | 12.58% | 0.296 |
| **bge-small-zh-v1.5（中文）** | **25.91%** | **50.15%** | **75.30%** | **0.692** |

> 英文向量模型下正确片段平均排在第 12~17 名，向量召回实质失效，线上质量全靠 BM25 兜底。

**检索层重排 A/B**（控制变量：同知识库、同问题、同一份融合候选，只比重排开关；
指标按「事实名次」算，分母恒定——`scripts/compare_rerank.py`）：

| 指标 | 纯 RRF | RRF + CrossEncoder | 差值 |
|------|--------|--------------------|------|
| Recall@1 | 35.19% | **74.07%** | +38.9pp |
| Recall@3 | 88.89% | **100.00%** | +11.1pp |
| Recall@6 | 100.00% | 100.00% | — |
| MRR | 0.6759 | **0.9444** | +0.269 |
| 候选池含金标 | 9/9 | 9/9 | — |
| 平均检索耗时 | **141 ms** | 4909 ms | +4768 ms |

> 结论：召回不是瓶颈（候选池 9/9、top-6 已 100%），瓶颈是「第一条对不对」。
> 重排把 9 题里 8 题的首条事实挪到第 1 位，代价是 35 倍延迟，
> 所以默认关闭、作为「高精度模式」保留（ADR-013 / ADR-025）。
>
> **怎么用这个能力**：问答页右上角有「高精度重排」开关（状态记在 localStorage）。
> 打开时前端先调 `POST /api/rerank/warmup` 预热模型（约 10 秒，趁用户还在打字），
> 提问后答案区显示「已重排 +5375ms」；模型装不下或加载失败时明确显示
> 「已退回融合排序」，不会假装生效。实测一次高精度查询总耗时 6.3s（重排占 5.4s）。
>
> 完整四轮对比见 `eval_runs/COMPARISON.md`，检索层原始输出见 `eval_runs/RETRIEVAL_AB.md`，
> 决策依据见 `docs/DECISIONS.md` ADR-008~014 与 `docs/DECISION_TABLE.md`。
>
> 不列「单轮通过率」作为指标：LLM 采样有随机性（temperature=0.2 下同一题两次答案就不同），
> 单轮通过数不稳定，只适合看趋势不适合当 SLA。
