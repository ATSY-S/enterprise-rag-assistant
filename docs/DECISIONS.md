# 架构决策记录 (ADR)

## ADR-001：选择 MiniRAG 而不是纯自研 RAG 管线

**日期**：2026-08-02
**状态**：已采纳

**背景**：需要文档解析、切片、索引、检索的底层能力。如果从零实现，需要处理 PDF 解析、docx 解析、embedding 管理、索引存储等一系列工程问题。这属于"轮子"范畴，不体现核心业务能力。

**决策**：使用 MiniRAG (HKUDS/MiniRAG, MIT 协议) 作为底层引擎。

**理由**：
- MiniRAG 提供图索引（非简单向量索引），对实体间关系检索更准确
- `pip install` 即可使用，不需要 fork 或修改源码
- MIT 协议，无商业使用限制
- 学术出品，代码质量有保障
- 我自研的 5 个模块（混合检索、幻觉抑制、管理后台、权限、评测）全部在 MiniRAG 之上构建，不修改 MiniRAG 一行代码

**替代方案**：
- LangChain RAG：更重，且定位不同（LangChain 是 Agent 框架，它的 RAG 是附属功能）
- LlamaIndex：封装太重，学不到底层原理
- 完全自研：时间成本极高，且 PDF/docx 解析的坑太多

---

## ADR-002：选择 RRF 而不是学 Train 的重排序器

**日期**：2026-08-02
**状态**：已采纳

**背景**：混合检索（图检索 + BM25）后需要融合两路结果。常见方案有：RRF（Reciprocal Rank Fusion）、学 Train 的重排序模型、简单的线性加权。

**决策**：使用 RRF 算法。

**理由**：
- RRF 不需要训练数据，开箱即用
- 学术界验证有效，在很多 RAG benchmark 上表现优于简单线性加权
- 实现简单（~30 行代码），面试时能讲清楚原理
- 后续如果效果不够，可以换成 Cross-Encoder 重排序（作为升级点）

**替代方案**：
- Cross-Encoder 重排序：效果可能更好，但需要额外部署模型，增加系统复杂度
- 简单线性加权：太 naive，面试时没东西可讲

---

## ADR-003：Faithfulness 校验做在应用层而非依赖 LLM

**日期**：2026-08-02
**状态**：已采纳

**背景**：RAG 系统的核心产品风险是"幻觉"——生成答案时编造原文没有的内容。常规做法是让 LLM 自己在 prompt 里说"不知道"，但这不可靠。

**决策**：在生成后加 Faithfulness 校验层，做"事后检查"。

**理由**：
- "信任但要验证"——不依赖 LLM 的自觉，而是做独立校验
- v1 用关键词/数字锚点做简化校验，v2 可换成 RAGAS faithfulness 指标
- 这是"产品思维"——用户不在乎你怎么实现，在乎答案对不对
- 面试时的加分点：体现了对 LLM 局限性的工程化应对

**替代方案**：
- 只在 prompt 里强调"不要编造"：不可靠，LLM 还是会编
- 人工审核：不可规模化

---

## ADR-004：先做后端骨架再做前端

**日期**：2026-08-02
**状态**：进行中

**背景**：完整项目需要 FastAPI 后端 + Vue 3 前端。开发顺序需要考虑简历展示效果。

**决策**：先完成 Python 后端（API + 模块），再搭建 Vue 3 前端。

**理由**：
- 后端 5 个模块是技术核心，面试时主要讲这些
- 后端完成就能跑评测、出数据
- 前端更多是"证明你有全栈能力"，不是 RAG 项目的核心竞争力
- API 设计先行，前端只做调用展示

---

## ADR-005：生成与校验必须共用同一批检索片段

**日期**：2026-12-05
**状态**：已采纳（替代 ADR-003 中的生成路径）

**背景**：原实现里，生成走 `engine.query()`（MiniRAG 内部自己检索、自己拼上下文），校验走 `hybrid_search.search()`（另一套检索、另一批片段）。这相当于"A 卷答题、B 卷判分"——faithfulness 分数再高，也没有验证到模型真正看到的内容。

**决策**：检索只做一次，把融合后的 chunks 显式传给生成器；生成器只把这批 chunks 拼进 prompt；校验器校验同一批 chunks。

**理由**：
- 校验才有意义：被验证的上下文 == 模型实际看到的上下文
- 引用可回溯：答案里的 [1] 能直接指回具体片段
- 上下文可控：可以限制总长度、可以控制片段顺序，不受库内部策略影响

**代价**：
- 放弃了 MiniRAG 内置的 answer 生成，需要自己维护 prompt
- 生成质量取决于我们的 prompt 质量（已用硬约束条款兜住）

**替代方案**：
- 用 `only_need_prompt=True` 拿 MiniRAG 拼好的 prompt 再自己调 LLM：上下文仍然不可控，且无法保证与校验片段一致
- 修改 MiniRAG 源码暴露内部上下文：违反 ADR-001 的"不改库"原则

---

## ADR-006：重检索靠"换路径"，不是"再问一次"

**日期**：2026-12-05
**状态**：已采纳

**背景**：原实现的重试是 `engine.query(question, mode="mini")` —— 问题没变、模式没变，MiniRAG 内部的检索上下文一模一样，重试只是把同一份材料重新校验了一遍。

**决策**：重试时同时改变三件事，保证召回集合真的变化：
1. LLM 改写检索关键词，注入 `QueryParam.hl_keywords / ll_keywords`（MiniRAG 原生字段）
2. 检索模式递进：`mini`（图拓扑）→ `light`（关系）→ `naive`（纯向量）
3. 扩大 `top_k`（1x → 2x → 3x）

同时给生成器追加"纠正指令"，点名上次没有依据的断言，让第二次生成的输入（上下文 + 指令）与第一次完全不同。

**理由**：
- 只改 top_k 不够：同一模式下调大 k 往往只是多塞进低相关片段，不改变头部结果
- 注入关键词能改变图检索的入口实体，这是 MiniRAG 真正"换路"的方式
- 纠正指令直接针对失败模式（幻觉/拒答），比单纯重采样有效

**代价**：
- 每次重试至少多一次 LLM 调用（关键词改写）+ 一次生成 + 一次校验，延迟上升
- 默认 `QUERY_MAX_RETRIES=1` 控制住成本，不适合无脑调大

---

## ADR-007：faithfulness 回归标准定义，规则只做兜底

**日期**：2026-12-05
**状态**：已采纳（替代 ADR-003 的评分公式）

**背景**：原实现的评分是"数字字面匹配 + 加权求和"：`forward*0.5 + completeness*0.3 + info_weight*0.2`，其中 `info_weight` 是 `if claims>=4: 1.0` 这类硬编码常数。它有两个问题：语义盲（"营收 500 亿"与"净利润 500 亿"都含 500 亿，判为有支撑）、公式无法解释（被追问系数来源时答不上来）。

**决策**：
- `faithfulness = (supported + 0.5×partial) / claim 总数`
- 判定由 LLM 做 NLI（逐条断言 + 上下文，输出 supported/partial/unsupported/contradicted）
- 规则层只做拒答检测、断言切分、以及 LLM 不可用时的兜底，并在 `method` 字段明确标注 `rule_fallback`

**理由**：
- 这是学术界与 RAGAS 通用的定义，面试时可对标
- contradicted 与 unsupported 分开，能区分"编造"和"搞混指标"两类错误
- 降级时诚实标注，而不是让规则分数伪装成 NLI 分数

**代价**：
- 每次查询多一次 LLM 调用（约 300~800 token）
- 可用 `GROUNDING_USE_LLM=false` 关闭，代价是校验能力降到字面级

**替代方案**：
- 引入 RAGAS：依赖重（需 ragas + datasets），且它面向离线评测而非在线校验；在线链路用轻量 NLI 更合适
- 纯规则：无法识别语义矛盾，已证明不够用

---

# 第二部分：真实运行暴露的问题（2026-12-05 实测后追加）

> 背景：单测全绿不代表系统能跑。第一次用真实语料 + 真实 LLM 端到端跑 10 题，
> 召回覆盖率只有 66.7%，且「每道题 6/6 都是双路命中」这种自相矛盾的信号同时出现。
> 顺着这条线挖下去，挖出 4 个只在真实运行时才暴露的问题，全部已在代码中修复，
> 修复前后用同一套题、同一批语料做了对照（见 eval_runs/COMPARISON.md）。

## ADR-008：检索通道用 naive，不用 mini

**状态**：已采纳

**背景**：`MiniRAG.query(mode="mini", only_need_context=True)` 返回的不是原文片段，
而是「LLM 抽关键词 → 查图谱 → 把实体/关系拼成 ```csv``` 块」的组装结果。
实测返回的第一条是：

```
```csv entity,score,description
"""深圳分公司""",0.7559993,"""深圳分公司是……""",
```

这类内容有三个致命问题：
1. **不可引用**：它不是原文，答案标注的"来源"无法回跳到文档
2. **不可校验**：NLI 要拿原文比对，喂进 CSV 会让"有依据/无依据"判断失真
3. **多花钱**：每次检索都要先调一次 LLM 抽关键词

**决策**：检索通道改用 `naive`（纯 chunk 向量检索），返回原文片段。
重试时切到 `light`（图谱），此时**真正换了召回路径**，不再是原地打转。

**收益（实测）**：
- 单次检索少一次 LLM 调用，平均查询耗时 2006ms → 1353ms
- 片段可回溯，faithfulness 校验用的是生成时同一批原文

**代价**：放弃首次检索的图增强。多跳问题靠"重试切 light"补，实测第 5 题
（分支机构 + 研发部负责人，跨两篇文档）修复后能完整答出。

---

## ADR-009：按模式解析上下文（旧解析器一个分隔符都不认识）

**状态**：已采纳

**背景**：旧 `_parse_context` 只会按空行 / `---` 切分，但 MiniRAG 的真实格式是：
- `naive`：`--New Chunk--` 分隔
- `light` / `mini`：`-----Entities-----` / `-----Relationships-----` / `-----Sources-----` 三段 ```csv```

结果：**一个 chunk 内部的小节被拆成多条**。实测 6 个 chunk 被拆成 57 条，
条数虚高近 10 倍，边界和顺序全失真，RRF 拿着错误的 rank 排序，第一位自然是噪音。

更隐蔽的是旧实现给每条打了 `score = 1.0 - i*0.05` 的**假分数**——
它既不是余弦相似度也不是 BM25 分，却会被下游当成相关性信号。

**决策**：
1. 解析器按 `--New Chunk--` / `-----Sources-----` 分别解析，`Sources` 的 `id,content` 用 csv 模块取原文
2. 删掉假分数，`score` 置 None，只保留 `rank`——RRF 本来就只看名次
3. 过滤 ```` ``` ```` 围栏残留与过短碎片

**收益（实测）**：同一次 naive 检索从"57 条虚高"变成"4~6 条真实片段"，
召回覆盖率 66.7% → 85.2%。

---

## ADR-010：中文场景必须用中文向量模型

**状态**：已采纳

**背景**：原配置 `sentence-transformers/all-MiniLM-L6-v2` 是英文模型。
单看几个例子的相似度似乎"还能用"（营收匹配 0.87、无关 0.26），
但**近义实体完全分不开**：`研发部负责人是谁` 对「李四」是 0.736，
对「运维部王五」是 0.789——错的反而更高。

于是做了控制变量的检索层 A/B：同一批 29 个片段、同一批 10 个问题，只换 embedding。

| 指标 | all-MiniLM-L6-v2（英文） | bge-small-zh-v1.5（中文） | 差值 |
| --- | --- | --- | --- |
| Recall@1 | 6.67% | 25.91% | +19.2pp |
| Recall@3 | 7.58% | 50.15% | +42.6pp |
| Recall@6 | 12.58% | 75.30% | +62.7pp |
| MRR | 0.2962 | 0.6917 | +0.40 |

**结论**：英文模型下正确片段平均排在第 12~17 名，**向量召回实质失效**，
线上质量全靠 BM25 中文分词兜底——这也解释了为什么"混合检索"看起来还行，
而一旦只用向量路就崩。

**决策**：默认 `EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5`，512 维，约 95MB，CPU 毫秒级。
国内拉取走 `HF_ENDPOINT=https://hf-mirror.com`。

**代价**：换模型必须重建索引（embedding 维度从 384 变 512，旧向量不可复用）。

---

## ADR-011：切片粒度 400 token，且小节边界硬隔离

**状态**：已采纳

**背景**：`CHUNK_TOKEN_SIZE=1200` 是照搬英文场景的默认值。中文 1 token ≈ 1.5 字，
1200 token ≈ 1800 字，实测 **3 篇共 7000 字的文档只切出 4 个 chunk**——
一个 chunk 就是半篇文档，"命中即全中"，粒度比 BM25 的 300 字粗一个数量级，
两路融合失去意义（融合的前提是两路粒度可比）。

另一个问题：BM25 的 `_pack` 贪心装桶不看小节边界，产出过
「上海、深圳两地设有联合测试机房……## 五、2023 年度对比数据」这种
一段话讲两件事的片段，既误导生成，也让 BM25 把两组关键词混在一起打分。

**决策**：
1. 默认 `CHUNK_TOKEN_SIZE=400`、`CHUNK_OVERLAP_TOKEN_SIZE=60`（≈600 字/片，中文经验值）
2. 切片器识别小节标题（Markdown `#`、`一、`、`2.1 `），命中则另起一桶，且不与上一节共享 overlap

**收益（实测）**：3 篇文档切片数 4 → 15；建库耗时 119s → 40s；无跨节超长片段。

---

## ADR-012：拒答判定要区分「纯拒答」与「澄清式回答」

**状态**：已采纳

**背景**：问「公司的 CEO 是谁」，文档里只有「总经理：陈志远」。
模型回答：「资料中未找到相关信息。（资料中仅提及总经理为陈志远，未出现"CEO"称谓。）」
——这其实是个**好答案**，但旧 `_detect_refusal` 只要匹配到「未找到」就判拒答，
faithfulness 直接归零，还触发了无意义的重检索。

**决策**：命中拒答模式后，把命中的片段剔除；若仍残留 ≥8 字实质内容，
视为「澄清式回答」，交后续 NLI 去核验那条实质断言，而不是判拒答。

**收益**：类似"资料没写 X，但写了 Y"的回答不再被误杀。

**遗留**：模型对「CEO」这类**称谓差异**仍然偏保守，有时直接答「未找到」而不做澄清
（temperature=0.2 下同一题两次结果不同）。这属于生成 prompt 的策略问题，
留到阶段 3 前端/prompt 调整时处理。

---

## 附：四轮评测口径

| 轮次 | 配置 | 通过 | 召回覆盖率 | 平均 faithfulness | 平均耗时 |
| --- | --- | --- | --- | --- | --- |
| 1 | mini 通道 + 旧解析 + 1200tok + MiniLM | 7/10 | 66.7% | 0.70 | 2006 ms |
| 2 | naive + 修解析 + 400tok + 边界隔离 | 8/10 | 85.2% | 0.80 | 1353 ms |
| 3 | 第二轮 + 拒答判定修复 | 9/10 | 100% | 0.867 | 1722 ms |
| 4 | 第三轮 + bge 中文向量 | 8/10 | 100% | 0.85 | 1212 ms |

注：第 3→4 轮的通过数波动来自 LLM 采样随机性（同一题两次答案不同），
**不能**用来判断 embedding 优劣；embedding 的结论只取 ADR-010 那张检索层 A/B 表。

---

## ADR-013：重排默认关闭，但保留为"高精度模式"（附实测）

**状态**：已采纳（默认 `RERANK_ENABLED=false`）

**背景**：之前一直没测出重排到底值不值——`bge-reranker-base` 走 hf-mirror
两次被 xet 中转拖到超时。这次改用 `curl -C -` 断点续传把 1.03GB 权重下到
`models/bge-reranker-base/`，终于能给出数据。

**测法**（`scripts/compare_rerank.py`）：同一知识库、同 10 题、同一 embedding、
同一份 RRF 融合候选，唯一变量是"融合后要不要过交叉编码器"。

**先说一个评测口径的坑**：最初按"命中的金标片段数"当分母算 Recall@k，
重排多召回几条金标后分母跟着变大，结果 Recall@3 显示"下降 6.5pp"——
那是分母在动，不是排序变差。改成**按事实（probe 分组）算名次**后：

| 指标 | 纯 RRF | RRF + 重排 | 差值 |
| --- | --- | --- | --- |
| Recall@1 | 35.19% | **74.07%** | +38.9pp |
| Recall@3 | 88.89% | **100.00%** | +11.1pp |
| Recall@6 | 100.00% | 100.00% | — |
| MRR | 0.6759 | **0.9444** | +0.269 |
| 候选池含金标 | 9/9 | 9/9 | — |
| 平均检索耗时 | **141 ms** | 4909 ms | **+4768 ms** |

逐题看更直观（数字是每条事实的名次）：

| 题目 | 纯 RRF | 重排后 |
| --- | --- | --- |
| eq_774953 营收/同比 | 1,1 | 1,1 |
| eq_388f67 净利润 | 1,1 | 1,2 |
| eq_96ee03 分支机构 | 2,2,2 | **2,1,1** |
| eq_ff1b36 研发部负责人 | 2,2 | **1,1** |
| eq_f0822e 员工数量 | 1,1,2 | **1,1,1** |
| trap_ceo 称谓差异 | 3 | **1** |
| trap_dept 部门混淆 | 3,1 | **1,3** |
| trap_contract 合同额≠营收 | 2 | **1** |
| trap_negation 反事实纠正 | 4 | **2** |

**结论（这条最关键）**：
- **召回不是瓶颈**：候选池 9/9 全命中，top-6 已经是 100%。所以本项目的
  问题从来不是"找不到"，而是"找不到第一条"。
- **重排解决的就是这个**：9 题里 8 题的第一条事实挪到了第 1 位。
- **代价是 35 倍延迟**（141ms → 4.9s，CPU 上 24 个候选对 × 1.1GB fp32 模型）。
  这个量级在聊天式交互里是不可接受的，但作为"我要一份严谨报告"的
  高精度模式完全可用。

**决策**：
1. 默认关闭，`RERANK_ENABLED=false`——**不是因为效果不好，是因为太慢**。
2. 代码保留完整链路（`NoopReranker` ↔ `CrossEncoderReranker`，加载失败自动降级），
   阶段 3 前端给一个"高精度模式"开关，用户自己选 4.9 秒换排序精度。
3. 免费 Render 512MB **不要开**：fp32 权重 1.1GB，加载后常驻约 2.2GB。
   真要上云走 ONNX int8 量化（约 280MB），本地已验证 fp32 路径可用。

---

## ADR-014：知识库元数据的 doc_count / chunk_count 必须校准

**状态**：已采纳

**背景**：`GET /api/kb/{id}/health` 的"索引完整度"评分是
`min(100, chunk_count * 5)`，而 `chunk_count` 建库时写 0 之后**再没被写过**，
于是这个分数永远是 0——看起来像索引没建成，实际检索一切正常。
同时 `doc_count += success` 是累加，同一份文档重复上传会被当成新增。

**决策**：新增 `KnowledgeBaseManager._refresh_counts()`：
- `doc_count` = `documents/` 目录下的真实文件数（覆盖上传不会翻倍）
- `chunk_count` = BM25 落盘索引的真实片段数（与检索侧同源，不会自欺）
- 取数失败时吞异常、保留旧值，不能因为元数据统计把请求打挂
- 在 `upload_documents()` 后和 `get_engine()` 首次建引擎时各校准一次
  （后者让历史库自愈，只做一次，不进热路径）

**收益（实测）**：`/api/kb/{id}/health` 的 `index` 从 0 → 100，
`details.chunk_count` 从 0 → 39（与 BM25 实际片段数一致）。
测试：`tests/test_kb_metadata.py` 6 条断言全过。

---

# 第三部分：前端鉴权闭环（阶段 3 批次 A）

> 背景：阶段 1 把后端从「信任 X-User-ID」改成「只认 JWT」，
> 但前端还在发 `X-User-ID: admin`，并把用户硬编码成管理员。
> 结果：改完后端的那一刻起，前端所有接口都是 401，且没有任何登录入口。
> 本批次只做「让前端能重新跑起来」，不碰 UI 信息架构。

## ADR-015：前端 token 存 localStorage，不用 cookie

**状态**：已采纳（附明确的取舍与上限）

**背景**：JWT 前端存哪儿有三条路：localStorage、内存 + refresh token、httpOnly cookie。

**取舍**：

| 方案 | 抗 XSS | 刷新不掉线 | 实现成本 | 跨域复杂度 |
| --- | --- | --- | --- | --- |
| localStorage（采用） | 弱（JS 可读） | 是 | 极低 | 低 |
| 内存 + refresh | 中 | 是 | 高（要 refresh 端点、轮转、并发去重） | 中 |
| httpOnly cookie | 强 | 是 | 中 | 高（SameSite/CSRF/跨站） |

**决策**：localStorage + `pinia-plugin-persistedstate`，理由是本项目定位为
「本地可跑 + 免费公网演示」，前后端同域（vite proxy / 同域反代）时 cookie 方案
还要额外处理 CSRF，收益不匹配成本。

**明确的上限**：这不是生产级方案。真实生产应改为 httpOnly + SameSite=Lax/Strict
下发，前端完全不接触 token，并用 CSRF token 兜底。此结论已写进 `stores/auth.ts`
注释，避免后来者误以为这是最佳实践。

---

## ADR-016：401 的处理要区分「密码错」和「会话过期」

**状态**：已采纳

**背景**：最初把所有 401 都当成会话过期处理。但登录接口密码错也是 401，
于是用户输错密码时会被弹一次「登录已过期」并跳转登录页 —— 而他就站在登录页上，
表现为「点了没反应，还多一条莫名其妙的提示」。

**决策**：
1. 拦截器按 `url.includes('/api/auth/login')` 分流：登录接口的 401 → 「用户名或密码错误」
2. 其余 401 → 清 token + 跳 `/login?redirect=<原地址>`
3. 用模块级 `redirecting` 标志，让并发请求只跳一次、只弹一条提示

**副产品**：跳转带 `redirect`，登录成功后回到用户原本想去的页面，而不是粗暴回首页。

---

## ADR-017：422 要按字段拆开显示

**状态**：已采纳

**背景**：`CreateUserRequest` 加上 password 字段后，表单漏填会触发 FastAPI 的
`RequestValidationError`，响应体是 `{"detail":[{"loc":["body","password"],"msg":"..."}]}`。
原来的拦截器一律 `data.detail || '请求失败'`，数组直接被当字符串用，
用户看到的是 `[object Object]`。

**决策**：识别数组形态，拼成「`字段: 原因`」，多条用「；」连接。
例：`password: 密码长度至少 8 位；role: 角色不合法`。

---

## ADR-018：越权不静默重定向，要告诉用户为什么

**状态**：已采纳

**背景**：原守卫直接把无权限的访问 `next('/knowledge')` 了事。用户点了「评测看板」
被弹回知识库，页面没有任何变化、也没有提示，看起来像「点了没反应」。

**决策**：越权时重定向带 `?denied=1`，由 `App.vue` 监听并弹一次
「当前角色无权访问该页面，已返回可访问的首页」，随后把这个 query 清掉
（避免刷新重复提示、也不污染地址栏）。

---

## ADR-019：前端验证不靠「编译通过」，靠无头浏览器真操作

**状态**：已采纳

**背景**：`npm run build` 通过只说明类型对得上，说明不了
「点登录能不能进」「刷新会不会掉线」「viewer 能不能看到评测入口」。
这三条恰好是批次 A 的验收标准。

**决策**：新增 `scripts/verify_frontend.py`，用 CDP 驱动无头 Edge 做 6 项真操作：

| # | 检查项 | 实测结果 |
| --- | --- | --- |
| 1 | 未登录访问 /knowledge | 停在 `/login?redirect=/knowledge` |
| 2 | 手工注入存储后放行 | `/knowledge`，验证 persist 的 key 与读取路径一致 |
| 3 | 带 token 调 /api/auth/me | HTTP 200 |
| 4 | CDP 真实输入 admin / demo1234 | 输入框值正确落到 v-model |
| 5 | 点击登录按钮 | 跳转 `/knowledge`，`localStorage['auth']` 已写入 |
| 5b | 刷新页面 | 仍停在 `/knowledge`，侧边栏正常（不掉线） |
| 6 | viewer 登录后的菜单 | 只剩「知识库管理 / 智能问答」 |
| 7 | viewer 直敲 /eval | 被弹回 `/knowledge`，denied 提示后 query 被清理 |

期间无 JS 异常、无 `console.error`。

**同时暴露一个真实行为（不是 bug）**：admin 有 1 个知识库（3 文档 / 39 片段），
viewer 李四看到「暂无知识库」——这是租户隔离生效（李四属于 tenant_rd，
该库不属于他）。已确认接口 `GET /api/kb` 对 lisi 返回 `[]`、对 admin 返回 1 条。
**遗留**：空列表没有解释「可能因为权限看不到」，属于批次 B 的体验优化。

---

# 第四部分：前端「说真话」（阶段 3 批次 B）

## ADR-020：答案状态用四态，不用一个百分比

**状态**：已采纳

**背景**：旧问答页只有一个 `faithfulness` 数字，渲染规则是
`>=0.8 绿 / >=0.6 黄 / 否则红`。于是出现一个荒唐场景：

问「公司 2025 年营收」，文档里根本没有 2025 年数据，系统正确回答
「资料中未找到相关信息」——**它做了最正确的事，UI 给它打了红色「可信度 0%」**。
面试官一眼看到就会问：「你的系统为什么答不出来还标红？」

根因是概念混用：**「0 条可验证断言」≠「100% 幻觉」**。
拒答是「我不知道」，低可信是「我说了但可能不准」，两者必须分开表达。

**决策**：前端按后端 `status` + `is_refusal` + 逐条断言判定，输出六态之一：

> 标题里的「四态」是初版划分（ok / low / refusal / error）。落地时又拆出两态：
> 「部分覆盖」（有支撑也有无依据，不等于低可信）和「知识库未覆盖」（拒答，不显示百分比）。
> 所以标题保留历史，实际是六态——这里写清楚，免得被问「你说四态怎么列了六个」。

| 状态 | 触发条件 | 展示 |
| --- | --- | --- |
| 高可信 | status=ok 且 faithfulness≥0.8 | 绿色条 + 「高可信」 |
| 基本可信 | status=ok 且 0.6≤f<0.8 | 黄色条 + 「基本可信」 |
| 部分覆盖 | 同时存在 supported/partial 与 unsupported/contradicted | 黄色条 + 「部分覆盖」+ 未支撑断言列表 |
| 低可信 | status=low_confidence 且不满足「部分覆盖」 | 黄色条 + 「低可信」 |
| 知识库未覆盖 | is_refusal 或 status=refusal_exhausted | 灰色说明块，**不显示任何百分比** |
| 查询异常 | status=error | 灰色说明块 + warning 原文 |

**「部分覆盖」是这次最有价值的一态**：实测问「2025 年营收」时，模型会答
「资料未找到 2025 数据，仅覆盖 2024/2023，其中 2024 为 12,000 万元」——
这既不是拒答也不是低可信，而是一个**有用的澄清式回答**。旧实现给 50% 低可信，
用户看到黄条不知道为什么；现在明确说「部分覆盖」+ 把那条无依据的断言列出来。

**实测证据**（`scripts/verify_qa_states.py`，两次运行恰好覆盖两态）：

- 第一次：status=low_confidence、claim_verdicts 含 supported+unsupported → 「部分覆盖 50%」
- 第二次：模型直接答「资料中未找到相关信息。」→ is_refusal → 灰色说明块，无百分比
- 两次都无 `NaN`、无独立 `0%`，浏览器 console 零错误

---

## ADR-021：把逐条断言的判定透给前端，而不是只给总分

**状态**：已采纳

**背景**：后端 `grounding.py` 早就算出了 `verdicts`（每条断言是
supported / partial / unsupported / contradicted），但 API 只返回一个聚合的
faithfulness，前端拿不到「哪句话没依据」，只能展示一个总分。

**决策**：
1. `GET /api/kb/{id}/query` 增加 `claim_verdicts`（claim + verdict，精简版）
   与 `hallucinations`（claim + reason + verdict，仅无依据与矛盾项）
2. 前端在答案下方加折叠面板「未获支撑的断言（N 条）」，
   contradicted 标红「与原文矛盾」、unsupported 标黄「无依据」

**收益**：从「答案可信度 72%」变成「这 3 句话有依据，这 1 句是推测」。
这才是可解释性，也是面试时最能讲的东西。

**代价**：响应体略大（每条约 100 字节），本项目单次查询 5~10 条断言，可忽略。

---

## ADR-022：引用不再显示假相似度，改显示「命中了哪几路」

**状态**：已采纳

**背景**：`chunk.score` 在 ADR-009 之后已是 `None`（RRF 只看名次，没有可比的
相似度）。但 API 用 `c.get("score", 0)` 兜底——**key 存在且值为 None 时不生效**，
于是前端 `(null * 100).toFixed(0)` 得到 `NaN%`，页面直接显示「相关性: NaN%」。

**决策**：
1. 后端两处（`pipeline.py` / `api.py`）改为 `c.get("score")`，null 原样透传
2. 前端类型改 `score: number | null`，只有非 null 才显示百分比
3. 主展示改为 `matched_by`：「图谱 + 关键词」= 双路命中（绿色），
   单路命中用灰色/橙色区分；这比一个假分数诚实，也更有信息量

**实测**：引用条目现在显示「图谱 + 关键词」标签，`textContent` 中不再出现
`NaN`，也不再出现已废弃的「相关性:」。

---

## ADR-023：旧版项目并行运行，只改两处连接配置

**状态**：已采纳

**背景**：需要把旧版与新版同时跑起来对比界面。旧版备份是扁平命名
（`frontend__src__views__qa__QAPage.vue`），不能直接运行。

**做法**（`scripts/restore_legacy.py`）：
1. 按显式映射表把 41 个扁平文件还原成 `A1_legacy/` 下的真实目录结构
2. 从新版补 5 个「源包里根本没有」的通用文件：`index.html`、三个 tsconfig、
   `EmptyState.vue`、`Skeleton.vue`、`utils/format.ts`、`NotFound.vue`
   —— 只补脚手架与纯展示组件，**不动旧版任何业务逻辑**
3. 只改两处连接配置避免端口/跨域冲突：
   - `vite.config.ts`：5173 → 5174，proxy target 8000 → 8001
   - `api/request.ts`：`baseURL` 由写死的 `http://localhost:8000` 改为相对路径

**为什么必须改 baseURL**：旧版写死直连 8000，绕过 proxy，会被新版后端的
CORS 白名单拦掉，页面报「网络连接失败」——这一步不改，旧版根本无法与新版共存。

**端口分配**：新版 8000/5173（JWT），旧版 8001/5174（X-User-ID）。

---

## 附：批次 B 的验收方式

不靠「构建通过」，靠真提问题看渲染：

```bash
python scripts/verify_qa_states.py
# [Q1] 知识库不覆盖的问题 → 状态块类型 note / 部分覆盖，无 NaN、无独立 0%
# [Q2] 知识库有的问题     → 100% 高可信，引用含「命中:」
# 浏览器 console 错误 0
```

后端回归：`pytest 17 passed`、`tests/test_rag_pipeline.py 53 断言全过`。

---

## ADR-024：faithfulness 用 `null` 表示「不适用」，不用 `0` 表示「很差」

**状态**：已采纳

**背景**：拒答（"资料中未找到相关信息"）和"抽不出事实性断言"这两类回答，
旧实现一律记 `faithfulness = 0.0`。这带来两个真实后果：

1. **指标语义错**：拒答是**正确**的安全行为，却被记成全场最低分。
   评测看板上它会显示成"可信度不足"，读报告的人会去放宽提示词，
   把系统往"更爱编"的方向推——指标反向激励，这是 RAG 评估里最常见的坑。
2. **均值被污染**：10 题里 3 题拒答，平均 faithfulness 会被硬拉低 0.3，
   于是"提高了覆盖率"这种真进步反而看不出来。

**决策**：
- `faithfulness: float | None`；拒答 / 无断言 / 异常 → `None`
- 同步返回 `faithfulness_applicable: bool`，避免下游写出 `faithfulness or 0`
- 聚合时**只对数值求均值**，分母是实际打分的题数；并单独给出
  `scored_questions / unscored_questions / unscored_rate`
- 两次实验对比时，任一侧为 `None` 就不给 delta（否则会造出"+0.8 大幅提升"的假信号）
- 前端：拒答仍走灰块"知识库未覆盖"，表格里显示"未打分"而不是 0 与红色

**代价**：所有消费方都要处理 `None`（评测平台、脚本、看板、CSV 导出）。
这恰恰是必要的复杂度——把"没测"和"测出差"混成一个数字，才是真的隐患。

**验证**：`tests/test_rag_pipeline.py` 新增「拒答不打分（None 而非 0）」三条断言；
实测接口返回 `faithfulness=None, applicable=False, is_refusal=True`。

---

## ADR-025：重排不是默认开，而是「用户显式买的高精度」

**状态**：已采纳

**背景**：ADR-013 实测交叉编码器重排让 MRR 从 0.676 升到 0.944，但 CPU 上
一次检索从 141ms 涨到 ~5.5s。两个选项都不好：默认开＝所有用户都吃这个延迟；
默认关＋藏在配置里＝这项能力等于不存在。

**决策**：
1. 配置拆成两个开关：
   - `RERANK_ALLOWED`（部署级，默认 true）：这台机器**允不允许**装载 1.1GB 模型
   - `RERANK_ENABLED`（默认 false）：**默认**是否每题都重排
2. 请求级 `high_precision: bool` 覆盖默认值；前端问答页放一个开关，状态存 localStorage
3. **懒加载**：`HybridRetriever` 构造时只拿 Noop，等到真有高精度请求才拉模型
4. **预热接口** `POST /api/rerank/warmup`：开关一打开就加载，把约 10 秒挪到
   "用户还在打字"的时间里，而不是让第一题静默等 15 秒
5. **降级必须可见**：`reranked / rerank_ms / rerank_degrade` 一起返回，
   页面显示"已重排 +5375ms"或"重排模型加载失败，已退回融合排序"——
   绝不允许假装高精度生效

**顺带修的真 bug**：`RERANK_MODEL=BAAI/bge-reranker-base` 在 `HF_HUB_OFFLINE=1`
环境下按仓库名加载必失败（虽然 `models/bge-reranker-base` 就在仓库里）。
新增 `resolve_model_path()`：先看显式路径，再看项目 `models/<basename>`，
最后才回落到仓库名。这才是"离线也能开高精度"的前提。

**验证**：`scripts/verify_high_precision.py`（8 项，含"两次排序真的不同"）、
`scripts/verify_precision_ui.py`（CDP 真点开关，查预热文案 / 已重排 / 刷新保留 /
关掉后不再显示），均全绿。

---

## ADR-026：空列表和 403 都要说清「是权限，不是没数据」

**状态**：已采纳

**背景**：两个容易让人误判的界面：
- 普通员工打开知识库列表看到空白，页面写"点击新建知识库开始使用"——
  他没有建库权限，看到的空白其实是"没有授权"。用户会以为自己弄丢了数据。
- 评测看板读不到报告时静默空白，一个 toast 一闪而过，看不出是权限问题。

**决策**：
1. 知识库空态按角色分支：无建库权限时说明"只能看到被授权的知识库，
   请联系管理员分配权限"，图标换成锁
2. 评测看板：非 admin/manager 显示常驻只读横幅；`reportsDenied` 时
   空态写"无权查看评测报告"而不是"暂无报告"；写操作按钮直接禁用
3. 路由拦截保持原样（ADR-018），这一层防的是"会话期间角色被降级"

**验证**：CDP 用 `lisi`（viewer）实测空态文案含"授权"，
`admin` 侧不受影响；viewer 直敲 `/eval` 仍被路由拦回并提示原因。

---
## ADR-027：前端由后端同域托管，放弃"前后端两个服务"

**状态**：已采纳（取代早期的 render.yaml 双服务方案）

**背景**：原方案把前端发到静态站点、后端发到 web 服务，靠 `VITE_API_BASE`
串起来。三个问题在本项目都真实发生过：

1. 基址漂移：dev 走 vite proxy、prod 走绝对 URL。把 baseURL 改成相对路径后，
   静态站点上的请求打到了自己的域名，整站 404。
2. 跨域：换域名要同步改 CORS 白名单，漏一次就白屏。
3. 版本错配：前端已发布、后端未发布，中间的窗口线上是坏的。

**决策**：`src/static_site.py` 把 `frontend/dist` 挂到同一个 FastAPI 应用。

- `/assets/*` 给 `max-age=31536000, immutable`（文件名带内容哈希，内容变则名变）
- `index.html` 给 `no-cache`（被 CDN 缓存住就再也发不出新版本）
- 通配兜底先找真实文件，找不到返回 index.html 交给前端路由
- **`/api/*` 未命中必须返回 JSON 404**，不能吐 HTML

**踩坑记录**：兜底路由的通配参数 `full_path` 不带前导斜杠（`"api/x"`），
拿它和 `"/api"` 比较永远不相等 → 接口 404 变成首页 200，
调用方拿到 `Unexpected token '<'`。改为先归一化 `"/" + full_path` 再比对。

**代价**：后端镜像变大（多 2MB 前端产物）；前端改动必须重新构建后端镜像。
对"单仓库、一个部署单元"的项目，这个代价远小于上面三个问题。

---

## ADR-028：liveness 与 readiness 分开，且 readiness 返回逐项结果

**状态**：已采纳

**背景**：只有一个 `/api/health` 时，平台用它判断进程死活。但这个项目有
三类失败是"启动不报错、用户点进来才炸"的：数据目录只读、LLM Key 没配、
前端产物没打进镜像。

**决策**：

1. `/api/health` = liveness：只要进程活着就 200，**绝不检查外部依赖**。
   理由：一个写错的 API Key 重启一万次也不会变好，把依赖故障当"进程死了"
   会让平台无限重启，反而更糟。
2. `/api/ready` = readiness：返回逐项检查结果与三态结论
   - `ready` → 200
   - `degraded` → 200（能服务但有降级，如 LLM 未配置：登录/上传/看板仍可用）
   - `not_ready` → 503（硬故障，如数据目录不可写）
   `degraded` 仍返回 200 是故意的：否则"没配 Key 的演示部署"会被平台反复杀。
3. 启动时把同样的检查打印成表（`src/preflight.py:format_report`）。

**踩坑记录**：可写性探测第一版用 `mkstemp` + `unlink`，本机安全策略把 unlink
转成回收站操作并失败，导致"目录明明是好的却报不可写"。改为只验证"能创建"，
删除失败不影响结论。

---

## ADR-029：演示数据用预建索引快照，生产环境的演示密码不用固定值

**状态**：已采纳

**背景**：两件事绑在一起：
- 免费平台没有持久磁盘，容器重启 `kb_data` 就空了，点开是空列表；
- 原代码 `seed_demo_data()` 无条件用 `demo1234`，而演示账号是 admin。
  一旦挂公网，任何拿到链接的人都能进管理后台。

**决策**：

1. 镜像里 `COPY kb_data ./seed_kb_data`，启动时若工作目录为空就复制。
   索引是纯 JSON（2.2MB）、不含任何本机绝对路径，零 LLM 调用、零等待。
   这才是"点开即有内容"的正确解法——现场导入要 40 秒，还要消耗 LLM 额度。
2. 没有快照才退回现场导入 `kb_samples`，且放在**后台线程**：
   建索引要调 LLM 抽取实体，阻塞启动会让平台健康检查超时判死。
3. 演示密码：`local` 默认 `demo1234`；`production` 未设置 `DEMO_PASSWORD`
   时生成随机密码并打印到启动日志（平台日志所有者可见，路人不可见）。

**验证**：
- 生产模式不设密码 → 日志打印 `admin 密码：4Tn27k636En7SLOr`，
  用 `demo1234` 登录返回 401，用日志里的密码登录返回 200
- 生产模式设 `DEMO_PASSWORD=demo1234` → 种子恢复 + 登录 + 问答全通

**遗留**：用户表仍在内存，重启后新增用户会丢。演示用途可接受，
生产化需要落库（与"无持久化"是同一个议题）。

---

## ADR-030：部署平台选 HF Spaces 而不是 Render 免费层

**状态**：已采纳

**背景**：`scripts/measure_memory.py` 实测（可复现）：

| 阶段 | 工作集 |
|------|-------|
| 空进程 | 23 MB |
| `import torch` | 201 MB |
| 加载 embedding | 414 MB |
| 加载索引 | 442 MB |
| 实际服务 | **675 MB** |

Render 免费 web 实例 512MB，在加载模型那一步必被 OOM kill，
表现为"部署成功但访问一直 502 / 反复重启"。

**决策**：主推 HF Spaces（Docker SDK，免费 2 vCPU / 16GB / 50GB）。
`render.yaml` 保留但改为 `plan: starter`，并在文件头写清原因。

**顺带结论**：重排模型的 1.1GB fp32 权重不进镜像（`RERANK_ALLOWED=false`），
高精度开关在容器里自动降级为纯 RRF，且界面上会明示"已退回融合排序"（ADR-025）。

---

## ADR-031：前端 AI 对话形态用「自建 X 等价组件」，不迁 React

**状态**：已采纳（用户确认走方案 B）

**背景**：需求要求「前端聊天界面必须基于 @ant-design/x」。核查 npm 元数据后确认该前提不成立：

```
@ant-design/x@2.10.0  peerDependencies:
  {"antd":"^6.1.1","react":">=18.0.0","react-dom":">=18.0.0"}
@ant-design/x-vue    → 404（不存在）
ant-design-vue@4.2.6 peer: {"vue":">=3.2.0"}，无 Bubble/Sender/Conversations/ThoughtChain
```

本项目是 Vue 3.5 + Element Plus。只有两条路：迁 React 重写 2212 行，或留在 Vue 自建等价组件。

**决策**：留在 Vue，按 @ant-design/x 的**组件 API 与交互形态**实现 6 个组件：

| 组件 | 对应 | 承担什么 |
|------|------|----------|
| `XBubble` | Bubble | 单条消息外观；`typing` 光标、`muted` 中性底色（拒答） |
| `XBubbleList` | Bubble.List | 滚动管理：贴底、用户上滑不打扰、回到最新 |
| `XSender` | Sender | Ctrl+Enter 发送、停止生成、粘贴/选择文档、自适应高度封顶 |
| `XConversations` | Conversations | 今天/昨天/更早分组、双击就地重命名、hover 删除 |
| `XThoughtChain` | ThoughtChain | P0-2 交付（需后端 SSE） |
| `XSourcePanel` | — | P0-3 交付（引用角标联动） |

**关键取舍**：
- 不引入 ant-design-vue（gzip 400KB+，与 Element Plus 并存会让包体翻倍且控件外观不一致）；
  设计规范改用 `design-tokens.css` 覆盖 Element Plus 变量（8px 网格 / 32px 控件 / 56px 行高 / antd 语义色）。
- 主色保留 `#3370FF`（品牌延续），语义色改用 antd 标准 `#52C41A / #FAAD14 / #FF4D4F`。

**取舍代价**：组件不是官方包，Markdown 增量渲染需自己维护；换来的是鉴权闭环、六态语义、
高精度开关这些已用 CDP 验证过的逻辑零搬迁。

**P0-1 已交付并验证**（CDP 真操作）：
- 点示例问题 → 思考中文案 → 答案 + 可信度 100% + 引用 5 条，0 溢出 0 console 异常
- 点「停止」→ 气泡显示「已停止生成」，输入区恢复可用（AbortController 真中断）
- 双击会话标题 → 内联改名成功
- 选择/粘贴文档 → 上传 → 索引 → 提示「已加入知识库（1 个片段）」，后端计数同步

---

## ADR-032：`upload-file` 索引成功但元数据计数不回写

**状态**：已修复

**现象**：前端提示「已加入知识库」，`indexed=true`、`bm25.chunk_count=1`，
但知识库详情的 `doc_count` 和 `chunk_count` 仍是 0，列表页看起来像没传上去。

**根因**：`/api/kb/{id}/upload-file` 走的是 `engine.index_file()` 单文件路径，
**不经过** `upload_documents()`，而 `_refresh_counts()` 只挂在后者里。
同一个知识库有两条上传路径，只有一条会校准计数——典型的「两条路径一套状态」。

**修复**：
- `KnowledgeBaseManager.refresh_counts(kb_id)` 提为公开方法，按磁盘文件数与
  `engine.bm25.chunk_count` 重算并落盘
- `upload-file` 成功后调用它，并在响应里返回 `doc_count / chunk_count`
  （前端提示因此能显示「1 个片段」，而不是只说「已加入」）
- `delete_document` 同时从「`doc_count - 1` 递减」改为按真实值重算：
  中间可能有覆盖上传、索引失败，递减会越走越偏

**验证**：临时库上传 1 篇 → 响应 `doc_count=1 chunk_count=1` → 详情一致 → 删库清理；
演示库仍为 `docs=3 chunks=39`，未被影响。

---

## ADR-033：SSE 推「步骤」而不推「token」，答案校验后才揭示

**状态**：已实施（P0-2）

**背景**：聊天界面要做流式。默认思路是 LLM 逐 token 直出——但那和本项目的核心主张
直接冲突：答案必须先过 NLI 校验，才能标可信度。若先吐字再给分数，用户会先读到
一段可能被判为幻觉的文字，然后被「可信度 40%」打脸；拒答场景更荒谬——先流完
一段话，再整段撤掉换成「知识库未覆盖」。

**决策**：
- 服务端推**阶段事件**（`step`）：混合检索 → 交叉编码器重排 → 生成 → 逐句校验，
  每个阶段有 running / success / error / skipped 与耗时
- 答案整块随 `final` 事件下发，前端用**本地打字机**补流式观感
- 最终结果与 `POST /query` **共用同一个整形函数** `_shape_query_payload`，
  避免「流式路径少一个字段」这类只在某条路上复现的 bug

**为什么不用 EventSource**：它只能 GET、不能带 Header，而本项目鉴权是
`Authorization: Bearer`。把 token 塞进 URL 会进日志与反代记录，等于自己泄漏凭据。
改用 `fetch` + ReadableStream 手工解析 SSE，代价是几十行解析代码。

**停止语义**：前端 abort → 连接断开 → 服务端 `event_gen` 的 finally 里
`task.cancel()`，管道被取消，而不是后台跑完再丢结果。已验证：断开后
`/api/ready` 仍 200、后续查询仍成功。

**代价**：思考链的事件顺序是「先慢后快」——小语料上检索只要 15ms、生成 0.4s，
四个阶段 1 秒内闪完，观感不如长链路明显。这是真实耗时，不做假延迟。

**验证**：`scripts/verify_stream.py`（协议/字段/断连，全通过）+
`scripts/verify_thought_chain.py`（0.5s 内出现思考链、摘要随阶段变化、
完成后收起、点开 3 步齐全、打字期间不出现可信度条、0 console 错误）。

---

## ADR-034：首次查询同步加载 embedding，把整个事件循环卡死

**状态**：已修复（P0-2 实施中暴露）

**现象**：重启后第一次提问，页面「点了发送毫无反应」长达 1 分钟以上；
期间连 `/api/ready` 都不响应。日志里刷的是 huggingface.co 的 HEAD 重试：

```
HEAD .../bge-small-zh-v1.5/resolve/main/tokenizer_config.json → Read timed out (10s)
Retrying in 1s / 2s / 4s / 8s / 8s   ← 每个文件 5 次，tokenizer_config / added_tokens ...
```

**根因**（两个叠加）：
1. `AutoTokenizer.from_pretrained(name)` 默认会联网校验，本地缓存已有时仍要 HEAD；
   无外网环境下 transformers 退避重试，单文件可达 50s
2. 这段加载是**同步**的，且发生在请求处理链里（`_get_rag` 惰性初始化），
   直接阻塞 uvicorn 的事件循环——健康检查、其他接口、SSE 首个事件全部一起卡住

**修复**：
- 缓存里已有该模型时按 `local_files_only=True` 加载（检查 `HF_HUB_CACHE/models--<org>--<name>`）
- 新增 `RAGEngine.warmup()`，启动后由 `bootstrap.warm_engines` 在后台线程预热所有知识库
- 实测预热 0.7s，重启后首次提问的检索从 3.4s 降到 15ms，「页面无反应」消失

**教训**：同步阻塞的初始化不能留在请求路径上。它不是「慢」，而是**把整个服务变慢**。

---
## ADR-035：引用面板里 source 与 score 都在撒谎

**状态**：已修复（P0-3）

**现象**（做角标联动时顺手体检发现的，不是新需求引入的）：
展开「引用来源」后，五条片段的「来源」一栏全是 `graph`，
分数一栏写着「相似度 100%」。也就是说：

- 用户看不出这段话出自哪份文档
- 那个 100% 不是相似度，第 1 名恒为 100%，第 2 名 91%，看起来又「都挺像」

**根因**：
1. `engine.py` 图谱通道构造 chunk 时写死 `"source": "graph"`——拿通道名冒充文件名。
   图谱召回的 text 是跨文档拼接的，确实回溯不到单一文件，但这不是写通道名的理由。
2. `fusion.py` 输出的 `score = rrf_score / best_rrf`，是**相对**融合分（归一化到 0~1），
   前端直接 `*100` 当余弦相似度显示。两个语义完全不同：RRF 只吃名次，不吃相关度。

**修复**：
- 图谱 chunk 的 `source` 置空；`rrf_fuse` 合并时会用 BM25 通道的真实文件名回填
  （`if not slot.get("source") and item.get("source")`），所以双路命中的片段仍能显示文件名
- 前端 `sourceLabel()`：遇到 `graph/bm25/vector/both` 这类通道名一律不显示，
  降级为「图谱关联片段（未标注文档）」
- 前端 `scoreText()`：改为 `RRF 0.91`，hover 提示「倒数排名融合归一化后的相对分数，非余弦相似度」

**教训**：展示层最容易在「有个字段、就把它显示出来」这一步撒谎。
字段名和它的实际语义不是一回事，尤其是排序中间产物。

---

## ADR-036：Markdown 正文用 scoped 样式会静默失效

**状态**：已修复（P0-3）

**现象**：引用角标本该是浅蓝胶囊、两侧留 3px，实际渲染成三个紧贴的字符，
正文里读作「增长 15.0% 134」。CSS 写了、类名也在，就是不生效。

**根因**：`<style scoped>` 把 `.markdown-body p` 编译成 `.markdown-body[data-v-hash] p`。
而正文是 `paintAnswer()` 用 `innerHTML` 生成的——**动态创建的节点上没有 `data-v-hash`**，
于是后代选择器全部匹配失败。父容器 `.qa-answer` 是模板里的，有 `data-v`，
所以字体、行高这类作用在容器自身的样式正常，只有子元素样式静默丢掉——最容易漏判。

**修复**：所有正文子元素选择器套 `:deep()`（`.markdown-body :deep(p)`），
编译成 `.markdown-body[data-v] p`，不再要求子节点带 hash。

**验证**：`verify_citations.py` 不只查类名，直接量 `getBoundingClientRect`——
相邻角标间距必须 ≥4px（实测从 0px 变成 6px）。

**顺带修的排版问题**：中文可以在任意字符处断行，`[1][3][4]。` 会被拆成
「上行留 [1] / 下行 [3][4]。」。改成把连续角标与紧随标点包进
`<span class="cite-group">` + `white-space: nowrap`，并用
`getClientRects().length > 1` 断言它没跨行。

---

## ADR-037：指标趋势的「方向语义」与「持平不画线」

**状态**：已实施（P1-1）

**背景**：评测看板的指标卡片原本只有一行 `↑0.021 vs 上次`，而且 `comparison`
只在「跑完一次评测」或「点开某份报告」之后才被赋值——首屏 `loadReports()` 结束时它是 null，
用户进来看到的是四个孤零零的数字，没有任何对比。

**决策**：
- 趋势从历史报告自算（按 `created_at` 升序，取最近 8 次），不再依赖后端 comparison
- 每张卡片 = 当前值 + 与上一份报告的差值 + 迷你走势
- **方向按「好坏」上色，不按「正负」**：`avg_query_time_ms` 越低越好。
  统一 `delta > 0 → 绿` 会让「耗时涨了」显示成绿色，那是骗人。
  实测数据：耗时 2.3s → 2.5s 必须显示红色 `+191ms`。
- **完全持平时不画走势线**：一条横贯卡片的直线只是装饰，看起来像下边框。
  「持平」这个事实由 delta 文案表达就够了。第一版没做这个判断，
  三张卡的线糊成三条下划线，比没有更难看。
- 缺失值不补 0：`null`（未打分）在走势里留空，补 0 会让曲线凭空掉到底（ADR-024 同类语义）。

**代价**：当前演示数据里通过率与可信度都是 100%，所以只有耗时卡有走势线。
这是真实结果，不为了好看造波动数据。

---

## ADR-038：历史报告按文件名排序，「最近一份」是错的

**状态**：已修复（P1-1）

**现象**：评测看板的历史报告列表顺序诡异——
`rerank_retry(14:04)` 排在 `rerank_on_2024Q4(13:59)` 上面，但
`baseline_retry(14:03)` 又排在两者之间。用户会默认第一行是最近一次，直接拿错数据下结论。

**根因**：`list_reports()` 用 `sorted(glob("*.json"), reverse=True)`。
报告文件名是 `{实验名}_{时间戳}.json`，排序键的**前缀是实验名**，
于是 `baseline_*` 永远排在 `rerank_*` 之前，时间顺序被打乱。
`_compare_with_previous()` 也有同一个 bug——它按文件名倒序找「上一次」，
找出来的可能是很久以前的实验，导致 A/B 对比的基准本身是错的。

**修复**：新增 `_load_reports()` 按 `created_at` 排序后统一供两处使用。
顺带把 `if not prev: return None` 补回去——文件重排时这行被删掉，
只有一份报告时会走到 `prev.get(...)` 直接 AttributeError。

**验证**：`verify_eval_trend.py` 断言列表时间必须非递增，且
抽屉里「与上一份报告对比」的名字必须等于列表下一行（不能靠文件名排序蒙对）。

---


## ADR-039：思考链的耗时是「真」的，但对不上体感——客户端构造函数堵在事件循环里

**状态**：已修复（P0-2 验收补齐）

**现象**：第一次提问（进程冷启动后）时，思考链上「混合检索」显示
`743ms`，但用户盯着那一行转圈接近 **2 秒**；紧接着「生成回答」只转了
0.6 秒，却写着 `1814ms`。第二次提问开始，两者又完全对得上。

**定位过程**（关键是不信任何单方数字，只看两边的时刻是否同一坐标系）：
1. `[step]` 日志补毫秒时间戳 → 后端确认 retrieve=743ms、generate=1814ms，
   后端自己的账是平的。
2. 写 `scripts/probe_sse_timing.py`：`iter_content(chunk_size=1)` 逐字节读，
   记录每个事件**真正到达客户端**的时刻（不用 `iter_lines`，行缓冲会掩盖时序）。
3. 结果：检索成功事件晚了 **+1.15s** 到达，而它后面的事件全部准时。
   → 说明不是网络慢，是服务端在「检索成功已入队、还没发出」的窗口里被卡住了。
4. 临时插桩（已全部清除）逐个打点，锁到一行：
   `_get_async_client()` 里 `AsyncOpenAI(...)` 构造耗时 **1114ms**，
   且它是**同步函数**，执行位置正好在上一步的窗口里。

**根因**：SDK 构造（首次导入子模块 + 建 httpx 传输层 + SSL context）是同步
CPU/IO 工作，却跑在事件循环上。一秒多的时间里 SSE 生成器没法被调度，
已入队的事件发不出去，前端只能看着上一个步骤继续转圈。
这类问题的共性：**同步代码出现在 async 路径上，挡住的是整个服务的所有协程**，
不只是当前请求（心跳、健康检查、停止按钮全都会被一起冻住）。

**修复**：
- `_build_async_client()` 只负责构造；`_aget_async_client()` 用
  `asyncio.to_thread` 把它挪出事件循环（首次成本变成「生成步骤的耗时」，诚实计入）。
- `awarm_llm_client()` 在启动阶段、且**在 serve() 用的同一个循环里**预热
  （按循环缓存，换个循环建等于白建）；没配 Key 时失败只告警不拦启动。
- `openai` 改成模块级导入：那 1 秒挪到 import 期，不再出现在请求路径上。
- 步骤日志（`[step] key status elapsed` + `[stream] 结束 步骤 N 总耗时`）
  与前端展示的 `elapsedMs` **同源**——同一份 payload，任何时候都能两栏对照。

**验证**：`scripts/probe_sse_timing.py` 冷启动首次提问，三项全部 OK：
retrieve 实测 814ms / 自报 782ms（+32ms 为排队抖动）、generate 620/620、
ground 629/632。协议层 `verify_stream.py` 仍全通过。

**顺带修掉的真问题**：插桩时把 `time` 写漏在 `engine.py`，导致 LLM 路径抛
`NameError`。结果不是报错，而是回答「生成失败：NameError」→ 校验判不通过 →
自动重检索 → 最终以 `refusal_exhausted`（资料不足）返回给用户。
**真实异常被伪装成「资料里没有」**，比崩溃更难发现。
下一步应让生成/校验的异常路径至少 `logger.exception` 落一条堆栈，别只回一句文案。

## ADR-040：设计 token 不是「配色表」，是把「手调值」从版式里赶出去

**状态**：已落地（P2）

**背景**：此前 style.css 只有 9 个颜色变量，
间距写的是 `--spacing-sm: 12px`——既不是 4 的倍数也不是 8 的倍数，
于是各处开始出现 `padding: 10px`、`gap: 6px`、`margin-bottom: 8px` 混着写。
看得见的症状：表头「文档数」被挤成竖排三行、行高随内容忽高忽低、
同一种绿在自定义 CSS 和 el-tag 里是两个色号。

**决定**：
1. **间距只留 4/8/16/24/32/48**。4px 是给图标与文字对齐留的半格，其余一律 8 的倍数。
   旧变量名（sm/md/lg）保留但指向新刻度，避免一次性改几百处调用点反而引入错位。
2. **控件高度 32px、表格行高 56px**，与 antd 默认度量对齐。
   EP 的 `size="small"` 自带 24px，直接覆盖成 32px——只保留字号差异，
   因为在 56px 的行里放 24px 按钮，视觉上是「表格长了小痘痘」。
3. **语义色用 antd 色板**（#52C41A / #FAAD14 / #FF4D4F / #1677FF），
   品牌色仍用飞书蓝 #3370FF：一个负责识别（这是谁的界面），一个负责传达（这是什么状态）。
   同时用 `--el-color-*` 覆盖 Element Plus 的同名变量——
   不覆盖就会出现「自定义的绿」和「el-tag 的绿」并排，两种绿。
4. **表头不许折行**：`th .cell { white-space: nowrap }` + 按实测内容宽度给列宽。
   只加 nowrap 不加宽，结果是 `文档…` 省略号，比竖排更糟——
   两条都要，缺一条就是把问题从 A 挪到 B。

**验证**（`scripts/verify_tokens.py`，全部实测 `getBoundingClientRect`，不查类名）：
按钮高度集合 = `[32]`、输入框 = `[32]`、表格 td = `56`、
`--space-2/3/4/5 = 8/16/24/32`、语义色 = antd 色板、EP 变量已同步、
1440 与 1024 视口横向溢出 = 0、三处空态均有文案 + 可点按钮、console 0 错误。

**顺带修掉的行为 bug**：评测页表格绑的是 `reports`（全量），
而顶部卡片与趋势线按所选知识库过滤——同一屏两套口径，
且「这个库还没跑过评测」永远显示不出来（空态永远不触发）。
改为 `listedReports`（同一条过滤规则，但保留缺 summary 的坏报告）。
区分依据：**列表回答「有哪些报告」，趋势回答「哪些能画」**。

## ADR-041：临时公网演示走 Cloudflare Quick Tunnel，长期才用 HF Spaces

**状态**：已采纳（演示链路已上线验证）

**背景**：需要一个「发给面试官点开就能用」的链接。三条路都试过：

| 方案 | 实测结果 |
|---|---|
| localhost.run（免费 ssh 隧道） | 连得上，但免费层把请求**延迟到 59 秒**，1 分钟后 `tunnel activity timeout` 自动断开 |
| ngrok | 延迟正常，但需要 authtoken；免费层 40 连接/分钟，页面资源一多就 429 |
| HF Spaces | 最稳，但需要账号 + 首次构建 8~15 分钟，不适合「现在就要」 |

**决策**：演示用 `cloudflared tunnel --url`（Quick Tunnel），HF Spaces 作为长期形态保留。

**理由**：
- 零账号：不阻塞在「注册 / 拿 token / 等构建」上；
- 本机已有模型与索引，不需要再传 5.6MB 代码 + 95MB 模型；
- 容器化验证（`verify_deploy` / `verify_single_port`）早已通过，隧道只是换了入口，不改应用。

**实测（公网域名，非 localhost）**：
- `/api/health` 200 @1.6s、`/api/ready` 200 @2.3s、SPA 首页 200 @2.2s
- SSE 全流程 4.3s：首事件 0.97s → 检索 2.55s → 生成 → 校验 100% → final；字段 REST/SSE 对齐 20/20；中途断连后 `/api/ready` 仍 200、可继续提问
- 静态资源 gzip 386KB @~100KB/s（约 5s）——**瓶颈是本机上行带宽，不是隧道**

**代价（必须在交付时说清）**：
- 域名随机且每次启动都变 → 不能印在简历上，只能现发；
- 本机休眠/断网即失效；
- `--protocol http2` 必须加：QUIC 的 UDP 7844 在国内常被 QoS，不加会「连上但一直 loading」。

**安全红线**：暴露公网前 `APP_ENV=production` + 强 `DEMO_PASSWORD`，
并验证旧密码 `demo1234` 返回 401——演示账号是 admin，默认密码上网等于送后台。
演示结束关掉隧道进程即可，链接立即失效。

**顺带**：`scripts/publish_hf_space.py` 已就绪（dry-run 可离线校验清单），
拿到 HF token 后一条命令完成建仓 + 上传 + 配 secrets；上传前有硬断言拦截 `.env`/`*.pem` 泄漏。

## ADR-042：质量门禁从「我记得跑」变成「每次提交都跑」

**状态**：已落地（CI 已就绪，仓库已初始化）

**背景**：项目有 17 个后端单测 + 12 个 CDP 验收脚本，但它们全靠人手敲命令。
被问「改了 A 怎么保证没弄坏 B」时，答案只能是"我跑过"——
这是**置信度**，不是**证据**。而且实际已经吃过亏：
8099 实例没起，`verify_deploy` / `verify_single_port` 直接抛 `ConnectError`，
看起来像代码挂了，实际只是没启动服务。

**决策**：加 `.github/workflows/ci.yml`，三个 job：

| job | 做什么 | 为什么 |
|---|---|---|
| `backend` | 装 CPU 版 torch → 装 requirements → `pytest tests/` | 17 个测试全 mock 掉 minirag/transformers，不碰网络、不要 API Key |
| `frontend` | `npm ci` → `npm run build` | build 脚本本身含 `vue-tsc -b`，类型错误会让构建失败，不必单独跑 tsc |
| `secret-scan` | 断言 `.env` / 私钥 / `kb_data/` 未入库 | `.gitignore` 能被 `git add -f` 绕过，需要最后一道断言 |

**三个实际踩到的坑**：

1. **Linux 上 `pip install -r requirements.txt` 会拉 CUDA 版 torch（2.5GB）**，
   CI 会从 ~3 分钟涨到十几分钟。解法是先 `pip install torch --index-url
   https://download.pytorch.org/whl/cpu` 占位（约 200MB），后续解析就不再重装。
2. **`minirag/utils.py` 顶层 `from sentence_transformers import SentenceTransformer`**，
   所以即使测试把 transformers mock 了，`minirag` 本身仍要装 —— 依赖删不掉。
   这是上游结构决定的，不能靠"测试不需要模型"来省。
3. **密钥扫描正则一开始写成 `(^|/)\.env(\.|$)`，会把应当入库的 `.env.example`
   判成泄漏**。第一次本地实测就红了。改成精确匹配 `.env` / `.env.local` 等真实配置名，
   并把 `.env.example` 明确留作模板。**门禁的第一版通常有假阳性**，
   必须双向验证：正常仓库要通过，真泄漏要被拦住。

**验证（本地实测，不是推演）**：
- `yaml.safe_load` 解析通过，3 个 job 结构正确
- 密钥扫描**双向**：当前仓库 `PASS`（`.env.example` 未误伤）；
  手动 `git add -f .env` 后能检出并报错，随后 `git rm --cached` 恢复
- `npm ci --dry-run` → lock 一致；`npm run build` → 1.70s 通过
- `pip install --dry-run -r requirements.txt` → 依赖可解，无冲突
- `.venv-ci`（干净环境）实测：17 个测试通过，与 `.venv` 结果一致

**代价**：首次 CI 约 8~12 分钟（torch 与 graspologic 编包），
之后命中 pip/npm 缓存约 2~3 分钟。

**遗留**：`verify_*.py` 那 12 个端到端脚本没有进 CI ——
它们需要真实服务 + 真实 LLM Key + `kb_data` 种子快照，
而 `kb_data/` 按设计不入库。要进 CI 得先解决"种子数据怎么随仓库走"，
这是独立议题（也是 HF Spaces 部署的前置条件）。

## ADR-043：种子快照入库，运行时目录不入库——两者必须分开

**状态**：已落地

**背景**：CI 只有 17 个单测，12 个 `verify_*.py` 一个都没进。
表面原因是"需要真实服务"，往下一查，真正卡住的是数据：

- `bootstrap._copy_seed` 靠 `DEMO_SEED_DIR=./seed_kb_data` 恢复演示数据；
- `Dockerfile` 里写的是 `COPY kb_data ./seed_kb_data`；
- 而 `.gitignore` 排除了 `kb_data/`。

三者合起来意味着：**任何人 clone 这个仓库，`docker build` 都会在 COPY 那一步失败**，
CI 也永远起不来一个"有内容"的服务。这是 P1 议题底下埋着的一个真缺陷，
和 CI 无关，但被 CI 逼出来了。

**决策**：把"运行时数据"和"只读种子"拆成两个目录。

| 目录 | 用途 | 是否入库 | 理由 |
|---|---|---|---|
| `kb_data/` | 运行时工作目录 | 否 | 用户上传/查询会持续改动它，入库后每次运行 `git status` 都是脏的 |
| `seed_kb_data/` | 只读快照 | **是**（15 文件 2.1MB） | 零 LLM 调用、零等待就能起一个有内容的库 |

生成快照时剔除了三类不该入库的东西：`minirag.log`（74KB 运行日志）、
`.write_probe_*`（启动探针留下的 0 字节文件）、空的 LLM 缓存。
`Dockerfile` 的 COPY 源随之改为 `seed_kb_data`，`.dockerignore` 反过来排除 `kb_data/`。

**踩到的坑（这条最值得记）**：
`.gitattributes` 里原本有 `*.json text eol=lf`，于是种子里的索引 JSON
在入库时被规范化换行。**索引文件不是源码**——`kv_store_text_chunks.json` 里
存的是 chunk 原文，字符串内的 `\r\n` 被换成 `\n` 后，切分与向量都没变，
但用于展示与校验的文本变了。症状会是"本地能答对的题换台机器答不上来"，
而且几乎不可能靠读 diff 发现（diff 里只显示换行符变化）。

修法：在 `.gitattributes` 末尾加 `seed_kb_data/** -text`，
让种子整体按二进制处理。**规则写在文件末尾才能覆盖前面的 `*.json`**，
gitattributes 是后者优先。

**验证**：`git show :seed_kb_data/<file> | sha256sum`（索引内版本）
与 `sha256sum seed_kb_data/<file>`（工作区）逐字节一致，抽查 3 个关键文件全部相同。

**CI 里的 e2e job**：
用种子起真实服务（`WORKING_DIR` 指向临时目录，避免污染仓库），
断言日志出现 `seed_copy`，然后跑两组不依赖 LLM 的验收：
`verify_deploy`（部署形态 11 项）、`verify_tokens`（度量与空态，靠无头 Chrome 提供 CDP）。
失败时打印服务日志、始终上传截图。

**明确不进 CI 的 10 个脚本**：`verify_stream` / `verify_thought_chain` /
`verify_citations` / `verify_qa_states` / `verify_eval_trend` / `verify_single_port` /
`verify_frontend` / `verify_precision_ui` / `verify_high_precision` / `probe_sse_timing`。
它们要真实问答，意味着需要 `OPENAI_API_KEY` 与本地模型缓存。
把密钥塞进 CI 会让门禁依赖"境外 runner 能连上 DeepSeek"，
失败时无法区分是代码坏了还是网络抖了——**这种门禁比没有更糟**。
它们仍在本地手动跑，README 里列了完整清单。

---

## ADR-044：统一启停脚本——把「门禁假失败」从流程里删掉

**日期**：2026-12-08
**状态**：已采纳

**背景**：`verify_deploy` / `verify_single_port` / `verify_tokens` 三个门禁都默认打
`http://127.0.0.1:8099`。实例没起时它们抛的是 `httpx.ConnectError`，
而这个报错**长得像代码坏了**——实际只是没开机。这种事一天里发生了两次，
第二次浪费的时间比写这个脚本还多。

**决策**：新增 `dev.ps1`（+ `dev.bat` 包装），`start` / `stop` / `status` / `restart` / `logs`
五个子命令，`start` 会轮询 `/api/ready` 直到就绪才返回。

**为什么一定要 `.bat` 包装**：Windows 默认执行策略是 `Restricted`，
直接敲 `.\dev.ps1` 会被拒（`UnauthorizedAccess`）。`.bat` 里只对本次调用加
`-ExecutionPolicy Bypass`，不改系统设置。另外 `.bat` 必须**纯 ASCII**：
cmd 按当前代码页（cp936）逐行解析批处理，UTF-8 中文会让它的字节偏移错位，
把后面的行整个吞掉。中文说明留在带 BOM 的 `.ps1` 里——PS 5.1 读无 BOM 的
UTF-8 脚本会按 ANSI 解析，同样乱码。

**三个踩进去就不容易出来的坑**：

1. **不能用 `-RedirectStandardOutput`**。PS 5.1 在重定向路径上会把 `$env:`
   重建成大小写敏感的字典；本机代理软件同时设了 `HTTPS_PROXY` 和 `https_proxy`，
   直接抛 `Item has already been added`。不带重定向的路径不受影响（实测）。
   更麻烦的是重定向走匿名管道：父脚本一退出读端就没了，服务下次往 stdout 写
   会拿到 `ERROR_BROKEN_PIPE` 然后静默死掉——比起不起来，这种死法更难查。

2. **所以默认开真实控制台窗口**。不只是为了看日志：启动横幅里的
   **随机演示密码**是 `print()` 到 stdout 的，不进 loguru 的文件 sink。
   藏了窗口就等于藏了密码，登录直接卡住。`-Hidden` 保留，但会提示这个后果。

3. **venv 的 `python.exe` 是个重定向器**，它把真正的解释器
   （`Programs\Python\Python312\python.exe`）当子进程拉起。
   于是「我起的 PID」和「占端口的 PID」是两个进程：`start` 报 39600、
   netstat 说 32292。只杀外层会留孤儿继续占端口。修法是把两个 PID 都写进
   文件，`stop` 再叠加「按端口查占用者」作为兜底。

**代价**：冷启动 26s、热启动 14s 才返回（等 embedding 模型加载）。
这是刻意的——返回即代表「门禁现在跑不会假失败」。

**验证**：`dev.bat start` → 14s ready → `verify_deploy` 11 通过 / 0 警告 / 0 失败；
`dev.bat stop` 一次清掉父子两个进程、端口释放；重复 `start` 走「复用已有实例」分支，不重起。

---

## ADR-045：指标对比逻辑抽成纯函数再测，而不是测组件内部

**日期**：2026-12-08
**状态**：已采纳

**背景**：`EvalDashboard.vue` 里「与上一份报告对比」被写了两份——指标卡片一份
（`metricCards`）、详情抽屉一份（`detailCompare`），逐字重复。改一处忘另一处，
就是「卡片说 +5.0pp、抽屉说 +4.9pp」这类对不上账的来源。

**决策**：把这套口径抽到 `src/utils/evalMetrics.ts`（纯函数），组件只负责取值和渲染；
再配 vitest 单测（40 个，jsdom 环境，`npm test`）。

**为什么不直接测组件**：这三个函数的价值全在**语义**上，不在渲染上。
要断言的是「耗时从 5076ms 降到 157ms 算变好（cls=up）」，
而不是「那个 span 有没有 background-color」。测组件要挂载、要 mock 路由和 store，
测一个 `compareWithPrevious(ms, 157, 5076)` 只要一行——**测的粒度跟风险对齐**。

**三条被钉住的语义**（都是真实踩过的坑）：
1. `cls` 表达的是「变好/变差」，不是「变大/变小」。统一按 `diff > 0` 上色，
   会把「耗时涨了」显示成绿色。
2. 任一侧 `null` 就返回 `null`（不给对比）。没打分 ≠ 0 分（ADR-024），
   画一排「--」会被读成 0。
3. 持平单独一档，阈值 `1e-9`。否则浮点噪声会画出「+0.0pp ↑」。

**顺手修掉的小 bug**：`fmtDelta` 的耗时分支直接 `formatMs(a)` 再拼字符串，
而 `formatMs` 对 1000 以下就是拼 `${ms}ms`——传 123.456 会得到「123.456ms」。
改成先取整。

**为什么 test 文件放在 `src/` 里**：`tsconfig.app.json` 的 include 是 `src/**/*.ts`，
放进去就自动被 `vue-tsc` 一起做类型检查（免费多一层）。vitest 用单独的
`vitest.config.ts`，不往 `vite.config.ts` 里塞 `test` 字段（`vue-tsc -b` 不认它）。

---

## ADR-046：镜像用「离线审计」进 CI，而不是真跑 build

**日期**：2026-12-08
**状态**：已采纳

**背景**：本机没有 Docker Desktop，WSL 被安全策略拦着，`docker build` 真跑不起来。
但「没验证过」和「验证过了」在交付上完全是两回事。

**决策**：写 `scripts/verify_dockerfile.py`，纯标准库、不到 1 秒，
断言 `docker build` **构建前就能算出来**的那几类失败：

- COPY/ADD 的源在构建上下文里是否存在（改了目录名忘改 Dockerfile）
- 源存在但被 `.dockerignore` 排除（上下文里根本没有它）
- `COPY --from=` 指向未定义的阶段
- `ENV` 的键是否是 `src/config.py` 里真实存在的字段——**这条最阴**：
  拼错的开关不会让构建失败，容器照样起来，只是那个配置从没生效
- `requirements` 有 `git+` 依赖却没装 git；有 `sentence-transformers`
  却没预装 CPU 版 torch（不失败，但会拉 2.5GB CUDA，构建从 30 秒变成十几分钟）
- 种子快照里是否混进 `.log` / `.write_probe_*`

**为什么不在 CI 里真 build**：一轮要装 torch、预下载 95MB 模型，
十几分钟起步，塞进每次 push 的门禁不划算。真 build 留给发版前手动跑一次。

**反向验证**（和密钥扫描一样，必须双向）：把 `COPY seed_kb_data` 改回
历史错误的 `COPY kb_data`，脚本以 exit 1 报出
「COPY kb_data：被 .dockerignore 排除，构建时会报 'not found'」——精准命中当初那个 bug。

**明确说清它不能替代什么**：不解析 apt/pip 可用性、不校验基础镜像标签是否存在、
不验证 `COPY --from` 产物的实际内容、不验证容器起来的运行时行为。

---

## ADR-047：项目目录迁移——venv 可以搬，但 launcher 必须修

**日期**：2026-12-08
**状态**：已采纳

**背景**：项目从 `C:\Users\photographer\WorkBuddy\<会话ID>\enterprise-rag-assistant`
搬到 `D:\web课程\企业私有知识库智能问答系统`（3.1GB / 50986 文件）。

**一个必须说清的事实**：这些路径不是主动选的。`WorkBuddy\<时间戳>\` 是客户端创建
会话时自动建的默认工作区，项目在里面长起来之后就一直没搬。搬到 D 盘是补课。

**决策**：整目录 robocopy 复制（含 `.venv` / `models` / `node_modules`），
**不重建环境**——重建要重下 2.5GB torch，而移动 + 修复只要 2 分钟。
代价是必须做下面这件事，否则环境看着能用、实际是坏的。

### 核心问题：`python.exe` 能跑，40 个 `Scripts/*.exe` 全指旧路径

- `python.exe` 靠**自身所在位置**推算 `sys.prefix`，所以搬完自动正确。
- 但 `pip.exe` / `uvicorn.exe` / `pytest.exe` 这些是 distlib launcher，
  exe 内部**嵌了一行绝对路径 shebang**：

  ```
  exe 本体（108032 字节） + "#!C:\...\python.exe\n" + PK\x03\x04 ...
  ```

  它**不会报错**。只要旧 venv 还在，`pip --version` 输出
  `pip 26.3 from C:\...\旧路径\site-packages\pip`，命令 exit 0，
  于是 `pip install` 把包装进了旧环境，新环境纹丝不动。这类"成功但没生效"
  比直接报错危险得多。

**修法**：`scripts/fix_venv_launchers.py`，从 exe 尾部 8KB 内定位 shebang，
校验其后紧跟 `PK\x03\x04`，替换成新路径，再校验一次偏移。

**为什么缩短路径是安全的**：launcher 的解析是顺序的——读到换行即 shebang 结束，
剩下全部当 zip 加载；zip 内部偏移相对 zip 起点，整体前移不影响。
实测 104B → 80B，40 个 exe 全部一次通过，`pip/uvicorn/pytest/torchrun` 均正常。

**中文路径不是障碍**：新目录含中文，先单独在 `D:\web课程\_venv_cn_probe`
新建了一个 venv 做验证——`pip.exe` 正常，shebang 按 UTF-8 写入。
不先验证就动手，是在赌 launcher 的编码处理，赌输了就是 40 个 exe 全废。

### 第一轮只在源码里搜了旧路径，漏了 `.venv` 内部

先修完 40 个 exe 后，准备删 C 盘副本前做了一次全量扫描
（`.venv` / `node_modules` / `kb_data`，32605 个文件），又捞出 5 处：

| 文件 | 内容 |
|---|---|
| `Scripts\activate.bat` | `set "VIRTUAL_ENV=C:\...\旧\.venv"` |
| `Scripts\activate` | bash 版两处 VIRTUAL_ENV |
| `Scripts\numba`、`Scripts\vba_extract.py` | shebang 指旧 python |
| `pyvenv.cfg` | `command = ... -m venv C:\...\旧\.venv`（仅记录） |

`activate.bat` 比 exe 更危险：用户激活后 `pip install` 会装进旧环境，
而**旧目录一删就变成"activate 成功但 python 找不到"**。
所以工具脚本扩成三类一起修，`pyvenv.cfg` 的 `command` 行同时被用作
「旧路径自动推断」的来源，改完再跑一遍即幂等。

修完复扫 32698 个文件，残留 0。

### 顺带修掉的第二个 bug：`clear()` 只捕 `PermissionError`

删临时知识库时 `rmtree` 抛的是 `OSError`（沙箱包装返回 `exit 5`），
而 `engine.clear()` 只 `except PermissionError` —— 兜底分支根本没执行，
异常一路冒到 API 层变成 500，用户看到"删除失败"、目录还在。

`PermissionError` 只是 `OSError` 的子类。Windows 上杀软扫描、
索引服务、日志句柄造成的 `WinError 32/5` 全是 `OSError`。
改成捕 `OSError`，重试一次再改成名兜底。

**这个 500 的来源要说清**：不是项目代码、也不是迁移造成的。
当前会话的 shell 注入了 `PYTHONPATH=<…>\sandbox-center-runtime-kit\shim`，
里面的 `sitecustomize.py` 把 `shutil.rmtree` 换成了 `_safe_shutil_rmtree`。
用 `Remove-Item Env:PYTHONPATH` 清掉后重启实例，同一个 `DELETE` 返回 200、
目录真的消失。用户双击 `dev.bat` 继承的是系统环境，不会有这层包装。

### 顺带修掉的真 bug

`scripts/restore_legacy.py` 里三处硬编码 `C:\Users\...`（SRC / DST / frontend shell）。
搬盘后直接失效。改成：`shell` 走 `__file__` 相对推导，`SRC`/`DST` 支持
`LEGACY_SRC`/`LEGACY_DST` 环境变量、默认取项目同级目录。

### 验证（四道，缺一不算搬成功）

| 检查 | 结果 |
|---|---|
| 文件双向比对 | 50986 / 50986，0 缺 0 多 0 大小不符；13 个关键文件 sha256 全等 |
| `pytest tests/` | 17 passed |
| `npx vitest run`（前端） | 40 passed |
| `dev.bat start` + `verify_deploy` | 34s ready；11 通过 / 0 警告 / 0 失败；`/api/ready` 里 dataDir、前端托管均显示 D 盘 |

`git fsck` 无实质问题（仅 3 个 dangling blob，是历史 amend 的残留）；
两个未推送的 commit（`6829df6` / `3463057`）随 `.git` 完整搬过去。

---

## ADR-048：答案先推、校验后补——感知延迟砍一半，但一分算力都没省

**日期**：2026-12-09
**状态**：已采纳

**背景**：一次问答的分段实测是 `retrieve 21ms / generate 762ms / ground 813ms`。
旧时序把答案压在 `final` 里，而 `final` 在 `ground` 之后才发——于是
**51% 的时间用户在看「逐句校验」转圈，而正文其实早在 762ms 就写完了**。

这不是检索慢，也不是模型慢，是**发送时机错了**。

**决策**：SSE 增加 `event: answer`，用 `kind` 区分两个阶段：

- `draft`：生成完成即发，带正文与引用片段。前端立刻打字机渲染，
  可信度位置显示「校验中」
- `verified`：校验完成再发，带可信度 / 拒答 / 逐句判定。前端只更新结论，**不动正文**

`on_answer` 与 `on_step` 同一套约束：不传零开销、同步异步都收、异常一律吞掉。
不传时事件时序与改造前完全一致（旧脚本、旧调用方零改动）。

**三条不能妥协的约束**：

1. **不撤回正文**。校验不通过时由 `verified` 回填警示文案，而不是把字撤掉。
   文字突然消失比「可信度 40%」更让人怀疑系统坏了。
2. **draft 与 final 用同一份 `_shape_chunks`**。否则用户在 draft 阶段点开引用、
   到 final 之后排版变了，会以为是两批数据。
3. **「校验中」必须与「未校验」分开显示**。可信度为 `null` 有两种完全不同的含义：
   「还没算完」和「不适用（拒答 / 无可校验断言）」（ADR-024）。
   混成一个「未校验」，用户会把正在校验读成校验没通过。

**实测**（3 题 × 5 次，见 `eval_runs/LATENCY_AB.md`）：

| 指标 | 改造前 | 改造后 |
|---|---|---|
| 首答可见（后端 P50） | 1596ms（= final） | **638ms** |
| 完成时刻（后端 P50） | 1596ms | 1530ms |
| 首答可见（前端 DOM 实测） | — | **935ms** |
| 可信度出现 | 1596ms | 1606ms |
| 平均可信度 | 1.000 | **1.000（未降）** |

前端那行是 `verify_progressive.py` 用 40ms 粒度轮询真实 DOM 得到的。
必须单独量：后端早发不等于用户早看到，前端完全可能缓存住等 verified，
后端日志一样漂亮。

**为什么评测的平均耗时没有变好看**：`query_time_ms` 仍在循环结束后算（含 ground）。
这是刻意的——评测衡量「答案 + 校验真正完成」的成本，感知延迟由
`verify_latency.py` 单独度量。把两者混成一个数，会让这次改造看起来像性能优化，
从而掩盖「一分算力都没省」的事实。

**代价**：用户在拿到答案的瞬间，还不知道它是否被资料支撑。这是明确的取舍——
演示语料下 15/15 样本可信度 1.0，风险很低；真的不通过时，`verified` 会给出
「低可信度 + 具体哪几条断言缺依据」的警示，而不是让用户误以为已经验证过。

**没有做的事**（留待后续，按 ROI 排序）：
缓存（同问题重复提问）、校验分流（只让含数字的断言走 LLM）、
合并生成与校验（用引用 span 匹配代替 NLI）。前两条能再省 400~800ms，
第三条是改造级方案，需要监控引用标注的接受率。

> 2026-12-09 补：第一条已落地，见 ADR-050（答案是 1.5s → 3ms，不是 400ms——
> 缓存省的不是时间，是整段链路）。第二、三条仍在待办里。

---

## ADR-049：耗时对比加噪声门限，别把 LLM 抖动当回归

**日期**：2026-12-09
**状态**：已采纳

**背景**：评测页把「平均查询耗时 +150ms」标成了变差（红色）。
查下来同一份代码、同一份语料连跑 5 次，平均耗时是：

```
2338ms → 2529ms → 2488ms → 2727ms → 2877ms
```

**跨度 539ms，比被标红的 150ms 大 3.6 倍**。来源是 LLM 服务端的排队与网络抖动。

于是这条提示做了两件坏事：一是天天闪红绿，久了就被无视；二是会诱导人去优化
一个不存在的问题——这次差点就先去调检索了（而检索只占 21ms）。

**决策**：分两层修。

**① 后端补分位数**：`eval_platform` 的 summary 增加
`p50_query_time_ms / p95_query_time_ms / min / max`。
只看 avg 会被长尾骗：5 道题里 4 道 800ms、1 道 9s，平均 2.5s 看着正常，
但那一题的用户体验是「卡住了」。P50 是多数人的体验，P95 是要盯的上限。

**② 前端加噪声门限**：耗时差值同时小于「绝对门限 300ms」和「相对门限 15%」
时不判好坏，标为持平并注明「（波动范围内）」。

- 取 `max` 而不是 `min`：小基数看绝对量、大基数看百分比。
  否则 200ms 的差异在 5s 的报告上算噪声、在 500ms 的报告上又算回归，口径不一致。
- **数值照常显示**，只是不染色。直接吞掉会让用户以为「没变」，
  染成红绿又是在撒谎。
- 门限只作用于耗时。通过率、可信度是离散指标，0.1pp 的变化就是真的变化，
  不能套同一个阈值。

**没改的东西**：抽屉里「与上一份对比」的整表逻辑复用同一个
`compareWithPrevious`，所以自动继承门限——留一份实现的好处在这里第二次兑现
（第一次见 ADR-045）。

**验证**：`verify_eval_trend` 的断言从「+150ms → down」变成
「+150ms（波动范围内）→ flat」，脚本里能看到这条变化；
单测新增 5 个用例覆盖门限边界（+150ms 判持平、400ms 判变差、
2877→783 判变好、非耗时指标不受影响）。

---

## ADR-050：答案缓存——省的是整条链路，但不许把指标做漂亮

**日期**：2026-12-09
**状态**：已采纳

**背景**：`ADR-048` 把感知延迟从 1.6s 压到 0.8s，但真实成本一分没省：
每次提问仍然要跑 检索 21ms + 生成 760ms + 校验 800ms、两次 LLM 调用。

企业问答的真实使用模式是**重复**：同一批人反复问同一件事（薪资怎么算、
报销标准、年假几天）。冷答案算一次就够，第二次开始没有任何新信息需要计算。

实测（本机，演示语料，`scripts/verify_cache.py`）：

```
首次提问  3248ms（LLM 抖动偏高）      命中 3ms
首次提问  1496ms → 3130ms（页面口径）  命中 48ms（含 SSE + Vue 渲染）
```

**决策**：进程内 LRU + TTL 的答案缓存，命中直接复用**已校验的最终结果**。

**只缓存「校验通过 + 非拒答 + 有分数」的答案。**
低可信与拒答是「这一次没答好」的结论，缓存它等于把一次坏运气放大成两小时的
坏运气；而重跑一次是有机会翻盘的（LLM 有随机性，重检索还会换召回路径）。
这条规则让缓存只服务于「已经答好的问题」，不会掩盖「答不好的问题」。

**为什么缓存最终结果，而不是检索片段**：检索只占 21ms。缓存片段能省 2%，
却要多一个失效点；而最终结果（答案 + 校验结论 + 逐句判定 + 引用）正好是
一次查询的完整返回体，缓存它省的是 98%。

**key 的六个维度**（漏一个就串答案）：

| 维度 | 漏了会怎样 |
|---|---|
| `kb_id` | A 库的答案发给 B 库——租户隔离直接破 |
| 内容指纹 | 传了新文档还答旧答案 |
| `top_k` | 取 3 条却拿到取 6 条的答案 |
| 重排开关 | 开了高精度拿到未重排的顺序（MRR 0.68 vs 0.94） |
| 问题（归一化） | 不同问题共用一份答案 |
| 历史指纹 | 追问拿到上一轮的答案 |

问题归一化只做「同一个问题的两种写法」：全角标点折半角、去零宽字符、
折叠空白与大小写、去掉句尾标点。「营收多少」与「营收多少？」是同一个问题；
而「营收」与「收入」是不是同一个问题，只有语义模型知道——缓存不猜。

**失效靠指纹，不靠「记得调」。**
指纹 = 文档数 | 片段数 | updated_at | `documents/` 目录 mtime。
前两个覆盖 API 增删、第三个覆盖同名文档重传（数量不变）、
第四个兜住「绕过 API 直接往目录里丢文件」。
写入路径的显式失效收口在 `refresh_counts()`——所有上传/删除最终都会走到它，
在每个 handler 里各调一次，漏一个就是最难解释的那类 bug。
`delete_kb` 与 `POST /api/cache/clear` 是另外两条显式路径（回收内存 / 制造
确定性起点）。

**最关键的一条：`query_time_ms` 不因缓存而变小。**
命中时它仍是**原始计算成本**，本次实际耗时放在 `cache_served_ms`。
理由与 ADR-048 完全一致——如果缓存让评测页的耗时曲线变成 3ms，
下次就没人分得清「系统真的变快了」还是「都被缓存接住了」。
这条直接决定了三件事：

- 评测走 `pipeline.query()`，同步入口 `use_cache` 默认 **False**；
- `verify_latency.py` / `verify_stream.py` / `verify_high_precision.py` /
  `probe_sse_timing.py` 的请求体显式带 `use_cache: false`；
- UI 门禁（思考链 / 四种状态 / 引用 / 渐进式渲染）开跑前先清缓存，
  因为命中时链路只剩一步，那些断言量的不是同一条路径。

**协议不变。** 命中时仍然推 `step(cache) → answer:draft → answer:verified → final`，
只是全部在同一毫秒到齐。省的是算力，不是事件——省掉事件会让前端一直转圈。
`trace` 会被替换成单条 `{"stage": "cache"}`：原样回放旧 trace 会让回看的人
以为检索/生成/校验刚刚都跑过，那是另一种假账。

**前端不演打字机。** 冷答案按 40 帧揭示，是为了让 1.5s 的等待有反馈；
缓存答案没有等待需要填充，再演 700ms 动画就是**用动画冒充计算**。
同时底栏必须明说：`查询 <5ms` + 「缓存命中」标签，tooltip 里交代
「答案生成于 N 分钟前，原始耗时 2.3s，知识库变更后自动失效」。
看到 3ms 不说清楚，用户只会怀疑系统没真跑。

**没有做的事**：

- **single-flight**（同问题并发只算一次）：需要 per-key 等待队列，
  取消语义容易出「等的人永远不返回」，收益只在「同一秒内两个人问同一句」，
  这场景在企业问答里罕见。宁可算两遍。
- **Redis / 跨进程共享**：单实例部署（本项目目标形态）用不上；
  多实例时缓存该往上提一层，那时换 Redis 是顺理成章的（接口就这几个方法）。
- **语义缓存**（embedding 相近即命中）：风险等级完全不同——
  「营收多少」与「净利润多少」向量很近，答案却必须不同。
  要做得先有一层「答案是否等价」的判定，那是另一个项目。

**代价**：内存约 1~2MB（256 条 × 3~8KB）；`deploy` 侧多两个 admin 接口；
门禁脚本多了一步「清缓存」，这一步是必须的——它换来的是「门禁量的是完整链路」。

**验证**：

- `tests/test_answer_cache.py`：14 个用例（归一化、六个 key 维度、TTL、
  LRU、深拷贝隔离、指纹变化失效、低可信不缓存、`use_cache=False` 真绕过、
  同步入口默认不缓存、API 字段契约）。后端单测 17 → 31。
- `scripts/verify_cache.py`：23 项（REST 冷/热、内容与可信度一致、
  `query_time_ms` 未变、`use_cache=false` 绕过、换 top_k 不串、
  SSE 命中带 cache 步骤且仍推 draft/verified、统计可观测、清空后不命中）。
- `scripts/verify_cache_ui.py`：9 项（CDP 真实页面，冷 1496ms → 热 48ms，
  页面有「缓存命中」、tooltip 有原始成本、正文一致、console 无错误）。

---

## ADR-051：校验分流——机制做对了，但这套语料用不上，所以默认关闭

**日期**：2026-12-09
**状态**：已采纳（默认关闭；关闭理由已修订，两条校验路径的强度约束见 ADR-056）

**背景**：`ADR-048` 把感知延迟压到 0.8s 之后，真实成本仍在那里：
每次提问都要跑一次 LLM 的 NLI 校验（~800ms），它只做一件事——判断每句断言是否被原文支持。

对**一类答案**这件事可以不做：答案如果只是把原文换个说法重述，字面覆盖率就能说明问题。

**决策**：加一个「校验分流」，整段答案满足条件时用规则快校替代 NLI。
**但默认关闭**（`VERIFY_ROUTING_ENABLED=false`）。原因见下面的实测。

### 为什么是「整段跳过」而不是「逐条跳过」

直觉方案是「含数字/专名的断言走 LLM，其余走规则」。它有两个问题：

1. 校验是一次批处理调用。4 条断言减到 2 条，延迟几乎不变
   （800ms 里绝大部分是首字延迟，不是 token 计算）——**省不出时间**；
2. 更糟的是它把 faithfulness 变成两把尺子量出来的数：同一份报告里
   一半断言的 1.0 来自关键词重合、一半来自 NLI，这份分数跨题跨版本就不可比了。
   与 `ADR-050`「不许把指标做漂亮」是同一个原则。

所以分流只有两种结果：整段走 LLM，或整段走规则快校。

### 判据（任一条命中就去 LLM）

| 触发器 | 为什么规则看不住 |
|---|---|
| 数字 / 数量词 | 数字对得上不代表指标对得上（"营收 500 亿" vs "净利润 500 亿"） |
| 方向词（不/未/仅/最/超过/必须） | 关键词重合看不出方向：「提供远程办公」与「不提供」覆盖率一样高 |
| 书名号内容 / 英文缩写 | 标识符，错一个字符就是另一个东西 |
| 二元组覆盖率 < 0.8 | 兜住专名：「员工…需陈志远审批」对原文只有 0.71，正常重述在 0.90 以上。**不需要 NER 也能发现「没见过的片段」** |
| 方向不对称 | 断言没有否定词，但它最像的那句原文里有——答案把否定抄丢了 |

两个实现细节都吃过亏：

- **覆盖率按字符二元组，不按分词**。最初用 jieba 分词覆盖率：它把「年假为天」切成
  「年 / 假为 / 天」，凭空造出原文不存在的词，把正常答案打到 0 分；更根本的是
  jieba 在本项目里是可选依赖（`chunking.tokenize` 有降级），同一答案在不同环境
  会得到不同判定。分流是「决定要不要校验」的逻辑，不能依赖环境。
- **单字「都/均/非」不作为方向词**。「成都分公司」的「都」曾让纯陈述被判成方向性断言，
  这种误伤不会报错，只会让分流永远不触发——门禁看到 0% 却找不到原因。

### 实测：本语料 0 触发

`scripts/verify_routing.py`（6 题，每题跑「全 LLM」与「允许分流」两遍）：

```
机制自检（合成样本） 逐字重述 → rule_fast，LLM 调用 0 次   ✓
机制自检（合成样本） 换成人名 → llm_nli                    ✓
真实语料 6 题        分流触发 0 次，全 LLM 与允许分流的结论完全一致
```

为什么一次都没触发——把答案摊开看就很清楚：

```
「产品体系包含哪几条产品线」→ 三条产品线…星图平台 V3.2、星链 V2.6、星云 E5   → 数字
「成都研发分中心的定位」    → 但不计入研发部 25 人编制，单独核算 31 人        → 数字
「研发部和运维部的汇报关系」→ 平台组（8 人）、算法组（7 人）…三级汇报         → 数字
```

本项目的语料是年报、组织架构、产品版本号，**答案几乎必然带数字**，而数字正是
规则层最不该独当一面的地方。这不是判据写错了，是这套语料本来就不适用。

**所以默认关闭**：一个实测收益为 0 的开关，开着只是多一条代码路径和不必要的风险。
要提速就得放宽覆盖率门槛，而门槛放到 0.7 就会放过「6 个词里换掉 1 个人名」——
那恰好是 RAG 最典型的错误类型。宁可承认这条路在本语料上没用。

### 保留它的理由

判据本身是对的，换成员工手册、制度问答这类「定性描述为主」的语料就会触发。
代价很小（`ClaimRouter` 是纯函数，约 2ms，无依赖），所以留着而不是删掉；
打开只需要一个环境变量。同时它是 `⑤ 引用 span 对齐` 的前置探索：
两者都在回答同一个问题——「哪部分校验可以不做」。

### 顺带修掉的一件事

`verify_thought_chain` / `verify_qa_states` 的默认端口是 8000，而 `dev.bat` 用的是 8099，
直接跑必然连不上。已统一到 8099。

**验证**：

- `tests/test_claim_router.py`：24 个用例（数字/中文数量词/标识符/方向词/覆盖率/
  方向不对称/门槛可调/短断言/带硬事实时跳过覆盖率 + 5 个校验器集成用例：
  快校不调 LLM、带数字必走 LLM、关开关回到旧行为、LLM 失败改标 fallback、
  拒答与无断言标 skipped）。后端单测 31 → 55。
- `scripts/verify_routing.py`：15 项（3 项机制自检 + 每题「method 与 route 自洽」
  「显式分流的请求不进缓存」+ 快校时必须与全 LLM 结论一致）。
- `frontend/src/utils/format.test.ts`：6 个用例（method 的中文名、未知 method 原样返回、
  快校提示必须写明「未调用 LLM」）。前端 45 → 51。

---

## ADR-052：引用 span 对齐——用生成时的 `[n]` 当证据指针

**日期**：2026-12-09
**状态**：已采纳（默认开启；块头污染与无引用分支的实体检查见 ADR-056 第 3、6 节）

**背景**：`ADR-051` 的整段快校在本语料上 0 触发。复盘根因不是判据保守，
而是**它不知道该去哪里找证据**：只有整段上下文（6 条片段、3000+ 字）可用，
「3000 字里某处有这个数」不足以判 supported，所以只能送 LLM。

而生成时模型已经标了来源：`营收 12.4 亿元[1]`。`[1]` 就是它自己声明的证据指针。
把它用起来，校验范围从「3000 字」缩到「这一条 600 字的片段」，
数字命中就从弱信号变成强信号。

**决策**：逐条断言对齐到**它自己引用的那条片段**；每条都通过才跳过 LLM
（`method=cite_align`），任何一条不通过就整段回 NLI，不做混合打分。

| 判据 | 为什么 |
|---|---|
| 引用编号有效（`[n]`，n 在片段范围内） | 编号错位等于没指针，直接回 NLI |
| 覆盖率 ≥ 0.85（**内容二元组**） | 见下面两个实现细节 |
| 每个数字都出现在引用片段里，且**绑在同一个名词上** | 「净利润 500 亿」的片段里当然有 500，不足以支撑「营收 500 亿」 |
| 断言漏抄了原文的否定/排他词 | 覆盖率看不出方向（「可带出」对「不得带出」一样高） |

### 四个实测踩出来的细节

1. **换行不能当句界**。原文在「不设办公场所，⏎不计入分支机构数量」处折行，
   按 `\n` 切句会把它拆成两句，覆盖率从 1.0 掉到 0.7，正确断言被拦。
   对齐用的句子切分只认句末标点。
2. **表格被口述成句子是正常改写**。原文 `| 省级电网项目 | 860.00 | 万元 |`，
   答案说「…项目的合同金额为 860.00 万元」——「的合同金额为」原文没有。
   所以覆盖率只数**内容二元组**（含「的/为/占/共」这类功能字的二元组不计入分母），
   量的才是「说的是不是同一件事」。
3. **枚举压缩要逐段判**。把「一句话 + 一张表」压成「A：x、y、z」时，
   项与项之间的相邻二元组（「京上」「海深」）原文里必然不存在。
   整句不达标时按 `、，：；` 逐段再判一次，每段独立达标才算过。
4. **方向不对称只看「长度相当的句子」**。原文一块 bullet 被合并成一句时，
   块里随便一个「不」都会误伤——实测「合同金额为 860 万元」引的那段里
   有一句「不是公司年度营业收入」，断言完全正确却判成抄丢否定。

### 门槛是实测出来的，不是拍的

| 门槛 | 触发率 | 与 NLI 一致 | 说明 |
|---|---|---|---|
| 0.90 | 22% | 100% | 表格口述型断言覆盖率约 0.84，被误拦 |
| **0.85** | **50%~62%**（三次运行） | **100%** | 采用 |
| 0.80 | 未测（串指标已到 0.79） | — | 会放过「营收 500 亿 / 净利润 500 亿」 |

改数字（「6 个」对「5 个」）不靠覆盖率拦，靠数字硬门槛——
这条比调门槛可靠：覆盖率只掉 3 个点，数字是精确匹配。

**收益**：命中的题校验 900~1030ms → 6~12ms，整次问答省掉一次 LLM 调用。
`scripts/verify_cite_align.py` 实测 8 个可比样本里 4~5 个命中（答案每次生成不同，对齐率随之波动），校验环节合计省 2.8~3.9s。

**边界与局限**：

- 长断言里错一个**非数字**名词（「产品部」写成「商品部」），覆盖率只掉几个点，
  仍可能放过。NLI 对这类同样不擅长，所以这不是对齐独有的事；
  真要解决得做实体级比对（NER + 别名表），不在本期范围。
- 引用是「段落级」的：模型引 `[1]` 时并不知道 `[1]` 里哪一句是证据。
  所以要求「片段整体覆盖 + 数字绑名词」，而不是「指到某个 span」。
  真正的 span 级引用要求模型输出字符偏移，那是另一个量级的改造。
- 失败原因全部落 `details.align_failed`（哪条断言、为什么、缺哪些片段），
  否则线上只会看到「怎么有时快有时慢」。

**验证**：

- `tests/test_cite_align.py`：30 个用例（引用解析、孤儿引用归属、旧接口一致、
  逐字/枚举/多引用/折行通过；改数字、数字缺席、串指标、抄丢否定、无引用带硬事实、
  非法编号拦住；校验器集成：命中不调 LLM、任一失败回 NLI、开关关掉回 NLI、
  单次覆盖优先于配置）。后端单测 55 → 85。
- `scripts/verify_cite_align.py`：21 项（4 项机制自检 + REST 接线 3 项 +
  逐题「对齐与 NLI 结论一致」「没对齐时不冒称 cite_align」「对齐必须比 NLI 快」）。
  核心断言用**同一份 (answer, chunks)** 跑两遍校验——见 ADR-053。

---

## ADR-053：faithfulness 的「抖动」——主因是分母在动，校验器本身也会翻

**日期**：2026-12-09
**状态**：已采纳（诊断结论 + 门禁方法）；2026-12-10 复验后修正标题与第 3 条结论

**现象**：同一个问题跑两次，faithfulness 一次 1.0、一次 0.333。

**先修正测量方法，再谈原因。**
第一版诊断脚本是「重新检索一次，拿新片段去复跑校验」——测出来的不是抖动，
是**证据换了**：答案引的是 `[1][3]`，新上下文里没有那两条，判定当然不同。
正确做法是先跑一次管道，把 `answer` 与**它自己用过的 chunks** 一起拿住，
再对同一份输入反复跑。

`scripts/diag_nli_jitter.py` 以此为口径，三段实测：

### 1. 固定输入重跑 NLI：判定稳定，措辞不稳

```
A. 固定答案 + 固定完整上下文
   6 次 / 8 次运行：verdict 组合 1 种，faithfulness 恒定
   原始返回串：2~4 种（why 字段的措辞每次都不一样）
```

也就是说 temperature=0 下模型仍会换措辞，但**判定不翻**。
边界断言（数字改错、汇报对象改错、语义偏差）各跑 6 次也全部一致——
它不是随机猜。0.333 不是模型「偶尔判错」。

### 2. 0.333 是 `1/3`，分母是 claim 数

`faithfulness = 得分和 / claim 数`，而 claim 数由答案文本决定；
生成走 `temperature=0.2`，同一个问题每次的答案都不同：

```
C. 同一问题连跑 4~6 次
   答案指纹 2/6 ~ 3/4 种，claim 数在 1~3 之间变，faithfulness 随答案变
```

「1.0 与 0.333」= 一次答案被切成 1 条断言全支持、另一次切成 3 条只支持 1 条。
两条都可能是「答对了」，分数却差 3 倍。**首先是指标的可比性问题**——
但复验（见 2.2）证明校验器自己也会翻，所以两条都要修，不能只归因于分母。

### 2.1 复验：把「分母在动」和「校验器在抖」拆成两个可判定的量

第一版诊断只做到「claim 数在变」。要确认分数差异真的来自分母，还需要两个对照：

- **同分母对照**：claim 数相同的两次运行，faithfulness 必须相同。不同就是分子在动；
- **同 claim 对照**：同一条断言（抹掉标点后逐字相同）在不同运行里的 verdict 必须一致。
  不一致就是校验器真的在翻。

`scripts/diag_nli_jitter.py` 为此加了 D 段与同分母对照，4 题 × 7 次（28 次整链路，绕过缓存）：

```
A 固定输入 6 次 ：verdict 组合 1/6 种，原始返回 1 种，faithfulness [1.0]
C 整条链路 28 次：答案 13 种
   分母(claim 数): [2,2,2,2,2,2,2, 5,5,4,6,5,4,5, 2,2,...]   ← 2~6 都在动
   分子(得分和)  : 与分母同值（每次都是全部 supported）
D 跨运行重复的 claim 13 条 → 判定翻转 0 条
   同分母对照：claim=2 出现 14 次 → [1.0]；claim=4 出现 8 次 → [1.0]；claim=5 出现 4 次 → [1.0]
```

三条结论：

1. 分母从 2 变到 6（同一个问题、同一套检索）；
2. 分母相同的运行，分数**完全一致**；
3. 同一条断言跨运行判定**一次都没翻**。

所以这一轮分数只由「答案被切成几条断言、其中几条被支持」决定。**但这不足以断言
校验器不贡献随机性**——28 次里一条 partial 都没出现，「判定没翻」是样本不够，
下一节用定向实验把它按出来。
本轮 28 次全部判 supported，因此**没有复现 0.333**——但只要某次有一条判 partial，
就会出现 `1/3`、`2/5` 这类分数，和另一次的 `3/3` 不可比。

顺带一个观察：`temperature=0.2` 下不是每道题都散。「分支机构」题 7 次都是 2 条断言，
「2024 年度经营情况」题在 4~6 条之间摆。**分母的稳定性取决于题目的开放性**——
评测集里的开放题必须单独看分母，否则跨题平均没有意义。

### 2.2 反向实验：固定输入下，校验器自己也会翻

2.1 的 28 次里一条 partial 都没出现，所以那轮「判定未翻」是**样本不够**，不是结论。
要证伪「校验器不贡献随机性」，得让翻转先出现：把一个带序号的枚举答案连同同一批
6 条片段（3676 字）固定住，`cite_align=False` 走 NLI，连跑 12 次：

```
run 1  faith=1.0   supported, supported, supported, supported
run 4  faith=0.75  supported, supported, supported, unsupported
run 7  faith=0.75  supported, supported, supported, unsupported
run10  faith=0.75  supported, supported, supported, unsupported
run11  faith=0.75  supported, supported, supported, unsupported
→ 12 次只有 2 种 verdict 组合，第 4 条断言翻 4/12 ≈ 33%
```

第 4 条是 `3. 某大型制造集团设备运维知识库：215.00 万元`，引用 `[2]`。
逐字核对过：片段 2（630 字）里确有「合同金额：215.00 万元」。
**这条断言是对的，4/12 是误判**——不是两个都正确的答案在摇摆，是同一条正确答案
被同一种输入判出两种结果。

三条结论，第一条要改口：

1. **分母在动**（2~6）是主因，但**不是唯一原因**；
2. NLI 调用本来就是 `temperature=0.0`（`src/grounding.py`），**照样翻**——
   上游模型的不确定性不由温度参数兜住，"降温度"这条路对校验侧无效；
3. 翻转专挑「无谓语的枚举片段」：`名称：金额` 这种从表格抄下来的一行，
   没有谓语可依，NLI 只能猜「合同金额为」这层关系。

所以两条口径要并行，不能二选一：

- **分母问题**：报告 faithfulness 必须带 claim 数，跨版本比之前先确认切分规则没变；
- **判定问题**：这类断言不该交给 NLI。引用对齐（ADR-052）判它只看三件事——
  数字在片段里、数字绑在同一个名词上、覆盖率够，纯函数、可重复，同一输入 3/3 稳定判过。

顺带修掉一个由此暴露的误伤：`_unbound_numbers` 原本要求「名词+数字」原样相连，
表格排版下两者被列名隔开（`…知识库` 换行 `- 合同金额：215.00 万元`），
一条正确断言被判 `number_not_in_span` 打回 NLI——正好落进那 33%。
现已放宽成「数字前 8 字内出现该名词」，窗口**不放整句**
（`净利润 500 亿元，营收 480 亿元` 里「营收」与 500 同句，放整句等于放过串指标，
`test_metric_swap_stays_below_default_threshold` 立刻红），并补了
`test_table_row_number_binding_passes` 把这一档钉住。

### 3. 证据被截断时，判定会系统性偏移

```
B. 同一答案，只给 REST 返回的 200 字预览
   分支机构题：1.0 → 0.75（列表被截断）
   汇报关系题：1.0 → 0.5 （第二条断言的证据被截掉）
```

这时确实会出现 partial↔unsupported 的边缘翻转——模型面对半截证据本来就在猜。
线上不会走这条路，但它解释了我最初观察到的「0.0/0.5 乱跳」：
那一版诊断喂的就是 200 字预览。

顺带修掉一个真实的不一致：`POST /api/kb/{id}/query` 把 `chunks[].text` 截到 200 字，
而 SSE 的 draft/final 发的是全文（`_shape_chunks`）。同一个字段两条通路口径不同，
任何「拿 REST 片段复核答案」的工具都会得出不同结论。已统一为全文。

**结论（也是门禁规则）**：

1. **A/B 必须固定答案**。两次各自重新生成的运行，比出来的是答案差异。
   `verify_cite_align.py` 因此在进程内固定 `(answer, chunks)` 跑两遍校验；
   `verify_routing.py` 的对照只能当参考，它的两路是各自重新生成的。
2. **报告要带分母**。`details.total_claims` 已在，看分数时必须一起看；
   跨版本比 faithfulness 时，claim 切分规则变了就等于换了尺子。
3. **评测侧必须能重复**：校验侧确实有随机性（2.2 实测 33%），单次打分不可复现。
   固定 `(answer, chunks)` 后重复 3 次取多数，或直接报出翻转率，
   不能拿「跑一次得到 1.0」当结论。

**没有做的事**：把生成温度降到 0。答案的自然度会下降，而分母抖动的主因是
「同一个问题有多个都正确的答案」——降温度只是把分母固定住，代价是回答变得机械。
评估口径要稳，该在评估侧解决（见上面第 1、2、3 条）。校验侧的随机性同理：
NLI 已经是 0.0，再降没有空间，只能靠「把这类断言交给确定性路径」来解决。

## ADR-054：实体级比对——覆盖率量不出「主语还是不是同一个」

**日期**：2026-12-09
**状态**：已采纳；2026-12-10 补齐无引用分支与分流阻断（ADR-056 第 2、3 节）

### 1. 覆盖率有个几何弱点

ADR-052 的判据是字符二元组覆盖率。断言越长，换掉一个两字名词的占比越小：

```
原文：研发部负责人为李四，编制 25 人，办公地点在北京总部 5 层
答案：研发部负责人为王五，编制 25 人，办公地点在北京总部 5 层
```

27 个二元组错 2 个 → 覆盖率 0.926 ≥ 0.85 → **放过**。数字门槛也拦不住：
25 和 5 都真的在原文里。这不是调参能解决的——0.95 能挡住这句，但同一套语料里
「表格口述成句子」的正确断言覆盖率只有 0.84，阈值往上提，先被拦下的是对的那批。

年报场景最致命的错恰好是主语错位：净利润写成营收、李四写成王五、
上海分公司写成杭州分公司。**问题不在覆盖率算得准不准，而在它压根不是在量
「主语还是不是同一个」。**

### 2. 两条路抽实体，都不引入模型依赖

1. **后缀实体**（`extract_entities`）：中文机构/组织名的收尾词很固定
   （部/组/中心/分公司/委员会/实验室/平台/系统），用后缀定位，向前最多扩 6 个汉字。
   命中判定是抹掉标点后的**子串**，所以「上海（分公司）」与「上海分公司」等价。
   纯后缀（`设有分公司`、`该委员会`）和泛称（公司/集团/总部/平台/实验室）不算实体。
2. **槽位差分**（`slot_swaps`）：人名、地名没有后缀，规则抽不出来，但它们不需要被
   「认出来」——只需知道「这个位置换了东西」。把断言和原文**同一句**做序列对齐，
   取 `replace` 出来且剔掉功能字后 ≥2 个实字的块。只能单句上做：整条片段上差分会把
   表格行的排版差异全算成替换，误报率高到不能用。

**为什么不用 NER**：HanLP / bert-base-chinese-NER 200~400MB、单句 30~100ms，
这个模块的意义是替代 800ms 的 NLI，引模型等于把「规则层零成本」变回「规则层有模型」；
而且本项目已经因为 jieba 是可选依赖吃过一次亏（同一答案在不同环境得到不同判定，
见 claim_router 顶部），实体判定决定「要不要校验」，绝不能依赖可选依赖。

**别名只放宽不收紧**：`build_alias_map` 把全称/简称/「本公司」放进同一组，
命中任一写法即通过；`VERIFY_ENTITY_ALIAS_FILE` 可外挂 JSON 覆盖内置表。
加别名永远不会把一条本来能过的断言变成不过。

### 3. 方向与落盘

判据是「**必须命中**」：没命中就回 NLI。误报的代价是一次 800ms 的 NLI，
漏判的代价是一条错答案被判 supported——方向不能反。
`method` 仍是 `cite_align`，`details.align[].entity` 写明哪条断言、哪个实体对不上
（`entity_swap` 给 `李四→王五`，`entity_not_in_span` 给缺的实体名）。

### 4. 实测

```
scripts/verify_cite_align.py   24/24 通过
  触发对齐 6 题，与 NLI 结论一致 6/6
  实体检查在真实语料上触发 0 次 —— 因为那些答案都是对的
  篡改探针（把负责人换成另一个人名）→ method 回到 llm_nli，reasons=['entity_swap']
      missing=[['赵敏→李四']]
tests/test_entity_align.py     15 条：该拦的拦住，换说法/表格口述不误伤
```

真实语料上零触发不是「没生效」，是**没有可拦的东西**；证明它有效的是篡改探针。
这一点必须写在论文/演示里，否则「0 次触发」会被读成「这个检查是摆设」。

### 5. 边界

- 只做「不通过就回 NLI」，不产出实体级分数——混一把新尺子会让 faithfulness 跨题不可比（同 ADR-051）；
- 后缀驱动在本类语料覆盖机构与部门；人名/地名靠差分，差分的召回取决于「同一句」找得准不准，
  所以调用方先用覆盖率选出最佳匹配句，再决定差不动；
- `entity_swap` 只报 `replace`，`insert`（多写「该公司」「在」）和 `delete`（压缩重述）
  不报：前者是正常改写，后者覆盖率已经在管。

## ADR-055：评测口径——重复取中位数，翻转率单列，装配只留一处

### 1. 两个问题一起处理

**问题一：跑一次出的分不可复现。** 分母（claim 数）随答案在 2~6 之间摆，
NLI 在固定输入下也会翻（ADR-053 复验 33%）。所以「这一版 0.94、上一版 0.91」
很可能只是两次抽签。

**问题二：评测量的不是线上策略。** `run_real_eval.py` 自己 new 了一遍
retriever / generator / checker，只传了 threshold、use_llm、max_claims 三个参数。
后面加的开关——分流、引用对齐、实体比对——配在 `settings` 里，进不了评测。
报告写着「当前系统」，量的却是三版之前的校验路径。

### 2. 决定

1. **装配收口到 `knowledge_base.build_pipeline`**。线上、评测、脚本都调它，
   开关只在一处读取；评测把 LLM 换成计数包装传进去（`llm_call=`），
   其余一概相同，且不传 cache——评测必须吃真实成本（同 ADR-050 的理由）。
2. **每题重复 N=3 次完整链路**，报中位数、极差、claim 数列表、答案种数。
   总览保留 `avg_faithfulness`（首轮口径，向后兼容历史报告），
   新增 `avg_faithfulness_median`（每题中位数再平均）。
3. **固定 `(answer, chunks)` 再校验 M=3 次**，按**位置**对齐算翻转率
   （`src/eval_stability.py`）。只按位置对齐是刻意的：按内容对齐会把
   「切分变了」混进来，那是分母问题，不是校验器问题。
4. **拒答/无断言不记 0**：`None` 不进分子也不进分母（同 ADR-024）。
5. **平票不猜**：一个位置 supported/unsupported 各半时 `majority_verdict` 返回 `None`，
   取哪边都会让报告显得比实际确定。

### 3. 为什么不取平均、不取多数票当最终分

- **不取平均**：分母只有 3~6，一题从 1.0 掉到 0.75 就能把均值拖歪 0.03；
  奇数次重复下中位数就是「最常见那次」，读起来不骗人。
- **不把多数票做进线上**：投票要求同一份输入校验 3 次，NLI 一次 700ms，
  等于把校验成本乘 3；线上该做的是「别把这类断言交给 NLI」（引用对齐 + 实体比对），
  投票只留在评测侧当度量。

### 4. 实测

```
python scripts/run_real_eval.py --keep --repeat 3 --verify-repeat 3    (10 题)
  avg_faithfulness 0.9444   中位数口径 0.9444
  分数不可复现 0/10（最大极差 0.0）   校验器翻转 0/9 题
  LLM 调用 67 次 / 30 次查询 = 2.23 次/题
```

这一轮全部稳定，恰恰因为它不再是「跑一次」：上一轮（同代码、只差首轮抽到的答案）
`trap_year` 出现过翻转位置 `[1]`、翻转率 `0.5`。**翻转率是输入的属性，不是系统的常数**，
所以报告只给「这次这一题翻了没有」，不给跨题平均了事——真要一个数，就是
`verifier_flip_questions / verifier_checked_questions`，且注明每题只校验 3 次。

顺带发现一个一直没人碰到的 bug：`summary` 里的 `ok`（通过题列表）被陷阱题循环里的
局部变量 `ok=True/False` 覆盖，`len(ok)` 在收尾时抛 `TypeError`。也就是说这份评测
一直在跑到第 10 题才崩、报告从没写出来过——**「脚本能跑」和「脚本写出了报告」是两件事**。
已改名 `passed` / `trap_pass`。

### 5. 边界

- `--repeat 1` 仍可用：报告会显示 `n=1`、`spread=0`，一眼看出不可复现，不会伪装成稳定；
- 翻转率只覆盖「校验器」，覆盖不到「同一问题不同答案都正确」的那种不确定性——
  后者由 `answer` 种数和 claim 数列表体现，两个都要看；
- 评测集只有 10 题，`avg_verifier_flip_rate` 的置信区间很宽，别拿它做小数点后的比较。

## ADR-056：两条校验路径的强度必须一致（`VERIFY_ROUTING_ENABLED` 审计）

**日期**：2026-12-10
**状态**：已采纳（开关仍默认关闭，但关闭理由改写）

### 1. 先回答「它到底开没开」

三处对齐，**确实没开**：

```
进程环境变量 VERIFY_*        无
settings.verify_routing_enabled   False
生产装配出的 checker.routing_enabled   False
```

生产路径只有 `knowledge_base.build_pipeline` 一处构造校验器，且显式传了配置值；
前端不覆盖这个开关（`verify_routing` 是 `bool | None`，None = 跟随配置）。

但顺着这条线审下去，发现四个真问题——其中一个会让**打开开关后错答案被判满分**。

### 2. 问题一：分流会覆盖引用对齐的结论

同一条错答案（把负责人「李四」写成「赵敏」，带 `[1]` 引用），两个开关的组合：

```
routing=False（当前生产）  method=llm_nli    faith=0.0  unsupported   ← 正确拦住
routing=True               method=rule_fast  faith=1.0  supported，LLM 调用 0 次  ← 放过
```

原因：`cite_align` 先跑，判出 `entity_swap`（`赵敏→李四`，覆盖率 0.931 只掉 0.07），
但 `align_failed` 只被写进 `details`，**没有阻断分流**。分流看到「无数字、cov≥0.8」
就判 `fast`，`_rule_verify` 只看关键词重合（阈值 0.5），于是把一条已被更强判据
否掉的断言判成 supported。

这不是「两个开关互斥」的问题，是**判决顺序错了**：先跑的判据更强，后跑的却覆盖了它。

**修复**：`align_failed` 里只要有一条不是 `no_citation_with_hard_fact`，就不许快校。
只放过 `no_citation_with_hard_fact`（「没标引用」不是「证据不支持」，而分流本来就是
为无引用的定性答案设计的），否则阻断条件会把分流打到永不触发。
`details.route_reason = "cite_align_blocked"` 落盘，线上能看到「为什么没走快校」。

### 3. 问题二：无引用分支漏查实体

`align_claim` 有两条出口：有引用（比 `[n]` 片段）、无引用但纯定性（比整个上下文）。
实体比对原来**只挂在有引用那条路上**。于是：

```
claim（无引用）：研发部负责人为赵敏，办公地点在北京总部，全面负责研发体系的日常管理与技术规划工作。
> method=cite_align  faith=1.0   ← 放过，因为 cov=0.931 ≥ 0.85
```

覆盖率对「长句换一个名字」天然不敏感：28 个二元组错 2 个就是 0.93。
ADR-054 引入实体比对正是为了补这个，但它只装了一扇门。

**修复**：抽出 `_entity_fail(claim, span, best_sent, best_cov, entity_map)`，
两条路共用。验证：换人名 → `entity_swap`；换城市 → `entity_not_in_span`；
正常改写（「研发部由李四负责」）→ 仍放行，不误伤。

### 4. 问题三：同一个门槛，三处取值

| 位置 | 值 |
|---|---|
| `claim_router.DEFAULT_MIN_COVERAGE` | 0.8（注释写着实测依据：正常重述 0.90~1.00、换人名 0.71） |
| `config.verify_router_min_coverage` | **1.0** |
| `.env.example` | 0.8 |

两者都由 `df180ab` 引入，**从第一天起就没对齐**。后果是：`scripts/verify_routing.py`
直接调 `route()` 吃 0.8，线上经 `settings` 装配吃 1.0 —— 门禁测的和线上跑的不是一回事。

1.0 还有一层实际含义：`cov < min_coverage` 才回 NLI，取 1.0 等于要求「逐字覆盖率满分
才准走快校」。中文答案只要改写一个词、加一个连接词就会掉到 1.0 以下，
**等于把这条路径配成永不触发**。

**修复**：配置默认改 0.8，与模块一致；`test_config_matches_module_default` 锁住。

**这里要说清一件事**：我原本怀疑「6 题 0 触发」的旧结论是参数配错导致的，
于是拿 10 道评测题在两条门槛下各算了一遍——

```
0.8 门槛：快校 0 题 / 回 NLI 10 题
1.0 门槛：快校 0 题 / 回 NLI 10 题
所有断言的 cov 全是 None
```

所有断言在 `classify_claim` 阶段就被数字拦下了，**压根没走到覆盖率那一步**。
所以旧结论是对的，与阈值无关。参数不一致仍是必须修的缺陷（换语料就会分叉），
但不能拿它解释「0 触发」。**推理得出的因果，必须用实验证伪一次再写进结论。**

### 5. 问题四：构造函数的默认值与生产配置相反

`GroundingChecker` 原来 `routing_enabled: bool = True`，而生产配置是 `false`。
任何新调用点忘了传参数，就静默走快校——结合问题一、二，等于静默降低校验强度。

方向必须是 fail-safe：**忘了传参应该退回最严格的 NLI，而不是悄悄走快校**。
已改默认 `False`，`tests/test_claim_router.py` 与 `scripts/verify_routing.py`
里真正要测快校的 5 处改为显式 `routing_enabled=True`（让「开启」可 grep 到）。

### 6. 顺带：块头污染方向检测

`format_context` 给每个片段拼 `[n] 来源：xxx` 块头。缺 `source` 时是「未知来源」，
而 `cite_align` 的段级切分按逗号走，会把「未知来源\n员工可申请…」并成一段，
其中的「未」被方向检测当成否定词 → 正确断言判 `direction_asymmetry` → 白回 NLI。

**修复**：`strip_block_headers()` 在判定入口剥掉块头（块头是给 LLM 看的排版，不是证据）。

**诚实标注**：真实语料的两份评测产物里 `direction_asymmetry` 出现 0 次——
真实 chunk 都带 `source`，块头是 `来源：2024年报.md`，不含方向词。
这条修复是消除「source 缺失时才暴露」的隐患，**没有实测收益**。
不写成「提升命中率」，因为它不是。

### 7. 结论：仍然默认关闭，但理由换了

旧理由：本语料 0 触发，打开没收益。
新理由更硬：**`rule_fast` 路径不经过引用对齐，也不经过实体比对**。
即使加了问题一的阻断，它保护的也只是「align 已经判过的断言」；align 没跑
（对不上片段、或 cite_align 被关）时，fast 路径没有任何实体级判据。

所以打开的前提写清楚：**语料以定性描述为主（数字稀少）+ 接受快校路径不做实体比对**。
本项目的语料是年报/组织架构/产品版本，两个条件都不满足。

### 8. 实测

```
pytest                          133 passed（+9：交互阻断 2、无引用实体 3、块头 2、参数一致性 2）
verify_cite_align               25/25，回 NLI 原因全部是 low_coverage（无 direction_asymmetry）
verify_routing                  15/15（机制自检 3 项仍通过：逐字重述→rule_fast 且 0 次 LLM、
                                换人名→llm_nli；真实 6 题无 rule_fast，显式分流不进缓存）
真实语料 10 题两门槛对比         0.8 → 快校 0 题；1.0 → 快校 0 题；cov 全为 None
```

### 9. 边界

- 阻断只在「align 跑过且失败」时生效；`cite_align_enabled=false` 时 fast 路径仍无实体判据，
  这是打开开关的既有代价，配置层不做隐式联动（显式比魔法好排查）；
- `no_citation_with_hard_fact` 不阻断是刻意放宽，它为「带数字但没标引用」服务——
  这类断言分流自己就会因 `number` 判 NLI，不需要阻断条件重复兜底；
- 无引用分支的实体比对拿整个上下文当 span，长上下文里 `missing_entities` 的召回
  依赖后缀匹配，抽不出的实体仍靠 `slot_swaps`，而后者要求最佳句相似度 ≥ `SLOT_MIN_SIM`，
  改写太大的断言会跳过差分（此时已由覆盖率判 NLI）。

---

## ADR-057：短答案不再被「≤20 字」判成拒答（拒答判定与断言抽取共用一把尺子）

**日期**：2026-12-10
**状态**：已采纳

### 1. 背景：一条规则把正确答案判成了拒答

旧 `_detect_refusal` 末尾有一条兜底：

```python
if len(stripped) <= 20 and not _NUMBER.search(stripped):
    return True, f"答案过短（{len(stripped)} 字）且无实质内容"
```

它的本意是拦住「好的」「收到」这类模型不答题的回应。但它按**长度 + 有没有数字**
判，不看**有没有内容**，于是把一问一答的正确答案一起判掉了：

```
问：研发部负责人是谁？
答：陈志远。          → 3 字、无数字 → 判拒答
```

代价是三层叠加的：

1. `faithfulness` 记 `None`（不适用）——这条答案**根本没被校验**；
2. 状态落 `refusal_exhausted`，前端显示「经 2 次重检索，知识库中仍未找到可支撑答案的内容」
   ——答案是**对的**，用户看到的结论是反的；
3. 触发一次无意义的重检索，白烧一次生成。

而短答案恰恰是最容易出事实错误的形态：只换一个名字、只改一个数字，长答案里
占 1/6 的分母，短答案里就是 100%。**它比长答案更需要过校验，而不是跳过校验。**

### 2. 决策：判「有没有内容」，不判「够不够长」

新增 `_has_content()`，两条判据，都不依赖分词（理由同 ADR-051：jieba 是可选依赖，
「要不要校验」不能因为环境不同而不同）：

| 判据 | 例 |
|---|---|
| 出现数字 | `12.4%`、`2023 年`、`第三季度` |
| 去掉客套语与功能字后仍剩 ≥2 个实字 | `陈志远`、`北京、上海`、`没有分支机构` |

都不满足 → 判拒答（`好的`、`谢谢`、`以上`、`收到`）。

**「有没有内容」和「有没有校验」必须共用同一把尺子。** 只改拒答判定会掉进更糟的坑：
判拒答这边放行了、`extract_claims_with_cites` 那边又按 8 字下限把整段丢掉，
`acheck` 落到 `NO_CLAIMS_EXTRACTED`，`faithfulness` 还是 `None`——
**不判拒答也不校验，答案被静默跳过**。所以 8 字下限加了一条豁免：
**整段答案只有一句**时，该句只要有内容就算一条断言。多句答案里的碎片照样丢
（它们是排版残留，不是独立事实）。

### 3. 顺带补一条「光秃秃的拒答」

短答案不再被一刀切之后，`未找到。`/`不知道。`/`没有相关信息。` 会变成一条断言送进
NLI，判 `unsupported` → `faithfulness = 0.0`——正好踩回 ADR-024 的坑
（「宁可拒答也不编」被指标记成最差答案）。所以补一条**锚定整句**的模式：

```python
r"^(?:资料|文档|知识库|上下文)?(?:中|里)?[，,]?"
r"(?:未找到|没有找到|找不到|未提及|未涉及|未收录|未提供"
r"|(?:没有|无|暂无)(?:相关)?(?:信息|内容|资料|数据|记录)"
r"|不知道|不清楚|不详)\s*[。！？.!?，,；;]*$"
```

**必须 `^…$` 锚定。** 放开成「含未找到」会把 `没有分支机构。`（0 个，是事实）
判成拒答——两者在文本上只差一个词，在语义上是相反的结论。这条有单测锁着。

### 4. 客套话按「句/小句」剥，不按词剥

只删「感谢」两个字不够：残留的「关注」「支持」能凑够 2 个实字，
一句纯客套话就被当成有内容送去 NLI 判 0 分。所以剥法以逗号/句号为界：

```
感谢您的关注与支持！        → 整段剥光 → 拒答（不记 0 分）
感谢您，总经理是陈志远。     → 只剥「感谢您」，后半段是答案 → 放行
祝您工作顺利，生活愉快。     → 剥光 → 拒答
祝您工作顺利，总经理是陈志远。→ 只剥前半句 → 放行
```

`顺利` 不进「句尾祝愿」模式：`项目进展顺利。` 是实打实的定性答案，不能被误杀。

### 5. 实测

```
pytest tests/                    163 passed（+30：判定表 23、抽取/联动 3、端到端 4）
pytest（含根目录 test_module4）   164 passed
真实语料 10 题规则回放            旧规则 vs 新规则：拒答判定与断言数 0 题变化
verify_cite_align                25/25（对齐率 5/8，回 NLI 原因仍全是 low_coverage）
verify_routing                   15/15（分流率 0/4，预期：数字密集语料）
verify_cache                     全过（命中/一致/指标未掺水）
```

**「0 题变化」要写清楚**：上一轮评测的 10 条答案最短 11 字（`trap_ceo`，
是一条真拒答），本语料没有短答案，所以这次改动对 `avg_faithfulness` / 翻转率
**没有影响**。它是边界修复，不是提分手段——不写成「校验覆盖提升 X%」。

### 6. 边界

- 多句短答案（每句都 <8 字，如「陈志远。总经理。」）仍抽不出断言，如实标
  `NO_CLAIMS_EXTRACTED` + `faithfulness=None`，前端提示「未能抽取出可校验的断言，
  请人工确认」。不假装校验过——这条有单测锁着；
- 「20 字」这个界还在，但它现在只决定「要不要走内容判定」，不再直接决定拒答；
- 客套话表是封闭集合（`_PLEASANTRY_COMPILED`）。遇到没收录的新话术，
  代价是「被当成有内容 → 送 NLI → 判 0 分」而不是「被静默跳过」。
  两个方向的代价不对等，所以宁可严（与 ADR-051 的取舍一致）；
- 短答案走引用对齐时仍然不调 LLM（`陈志远[1]。` → `method=cite_align`），
  但换名字的短答案（`赵敏[1]。`）覆盖率可能蒙对，所以这类断言靠实体级比对
  （ADR-054）拦，单测里锁了「不支持」的结论。
