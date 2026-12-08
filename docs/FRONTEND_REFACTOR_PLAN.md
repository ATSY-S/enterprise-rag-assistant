# 前端重构计划：面向 AI 对话形态的问答页改造

> 状态：待确认（确认后按 P0 → P1 → P2 逐页交付，每页交付后停下等验收）
> 生成时间：2026-12-06
> 前置事实核查已通过（npm registry 元数据，见 §1）

---

## 1. 一个必须先解决的事实冲突

需求写的是「前端聊天界面**必须基于 @ant-design/x**」。核查结果：

| 事实 | 证据 |
|------|------|
| `@ant-design/x@2.10.0` 是 React 库 | `peerDependencies`: `{"antd":"^6.1.1","react":">=18.0.0","react-dom":">=18.0.0"}` |
| 不存在 Vue 版 | npm 上 `@ant-design/x-vue` 返回 **404** |
| `ant-design-vue@4.2.6` 没有 AI 组件 | peer 仅 `vue>=3.2.0`；组件目录中无 Bubble / Sender / Conversations / ThoughtChain |
| 本项目技术栈 | Vue 3.5.40 + Element Plus 2.14.3 + Pinia + vue-router，共 87 个包，无 React 相关依赖 |

需求里其实已经预留了退路（「如果项目是 Vue 技术栈，参考 Yuxi 或 JeecgBoot」），但那两个项目是**参考实现**，不是组件库——它们同样是自己写对话界面，只是用 Ant Design Vue 做视觉底座。

因此只有两条真路：

### 方案 A：前端迁到 React 18 + antd 6 + @ant-design/x

**做什么**：删 Vue 层，重建 React 应用，重写 8 个页面（2212 行，其中问答页 825 行），重接全部 API，重建 CDP 验证脚本。

| | |
|---|---|
| 拿到什么 | Bubble.List / Sender / Conversations / ThoughtChain **开箱即用**；流式 Markdown 内置；设计规范天然对齐（antd 6 token） |
| 丢掉什么 | 已用 CDP 验证过的鉴权闭环、问答六态、高精度开关、引用去假分数、评测看板权限分流——全部需在新框架下重做并重新验证 |
| 改动面 | 全部（构建链、路由、状态管理、样式体系） |
| 风险 | 中高。业务逻辑搬迁过程中最容易丢的是「六态展示」和「拒答不显示 0%」这类细节，而这些恰好是面试要讲的东西 |

### 方案 B（推荐）：留在 Vue，自建 @ant-design/x 等价组件

**做什么**：不换框架、不换构建链。按 @ant-design/x 的**组件 API 与交互形态**，在 Vue 里实现 6 个组件；设计规范用 CSS 变量精确落地。

| | |
|---|---|
| 拿到什么 | 与需求描述一致的交互：Bubble.List 形态的流式对话、Sender（Ctrl+Enter / 粘贴上传 / 停止生成）、Conversations、ThoughtChain 步骤链、引用折叠面板 |
| 丢掉什么 | 组件不是官方包（无法在简历上写「用了 @ant-design/x」）；需自己维护 Markdown 增量渲染 |
| 改动面 | 新增 6 个组件 + 重写问答页 + 设计 token 全局覆盖 + 评测/知识库页小改 |
| 风险 | 低。每页可独立验证，不动已验证的业务逻辑 |

### 方案 C（最小）：只改问答页，不统一设计规范

只做 P0，保留 Element Plus 原生外观。半天级改动，但**不满足需求第四条「设计规范统一」**，两套控件混排会露馅。除非目标只是「问答页看起来像 AI 产品」。

**推荐 B**，四个理由：

1. 需求要的是**交互形态与感知**（流式、步骤链、可停止生成），不是「npm 包名」。B 全部能满足。
2. Vue 侧已有投资：鉴权、六态、高精度开关、评测权限分流都已验证通过，重写等于把已验证的东西推进不确定性。
3. 面试讲的是「召回 → 融合 → 重排 → 校验 → 拒答」这条链路为什么这么设计，不是「我用了哪个组件库」。
4. 需求第四条的设计规范（8px 网格 / 32px 控件 / 56px 行高 / antd 语义色）在 Element Plus 上通过 CSS 变量可以**精确**实现，视觉差异只剩圆角与阴影细节，可控。

> 如果你的目标是简历上明确写「基于 @ant-design/x 重构」，那只能选 A。这是唯一无法用 B 替代的点，需要你拍板。

---

## 2. 页面改造优先级

| 优先级 | 页面 | 改动性质 | 依赖新组件 |
|--------|------|----------|------------|
| **P0** | 智能问答 `/qa` | 整体重构（825 行 → 拆分） | Bubble / BubbleList / Sender / Conversations / ThoughtChain / Markdown / Sources |
| **P1** | 评测看板 `/eval` | 指标卡加趋势 + 行内「查看详情」抽屉 | Drawer（Element Plus 自带）+ TrendCard |
| **P1** | 知识库列表 `/knowledge` | 操作列加「评测」入口 | 无（复用现有表格） |
| **P2** | 全局设计规范 | token 覆盖（间距/控件高/行高/语义色） | design-tokens.css |
| **P2** | 空态统一 | 三处空态加引导按钮 | EmptyState（改造为支持 action 插槽） |

P0 内部再拆三步，每步单独交付确认：

1. **P0-1：静态骨架** — 三栏布局 + Conversations + BubbleList（无流式）+ Sender 基础版。先保证「能看、能用」。
2. **P0-2：流式与步骤链** — 接 SSE，Bubble 打字机效果，ThoughtChain 实时步骤。
3. **P0-3：引用与校验呈现** — 引用折叠面板、六态徽标、未支撑断言折叠。

---

## 3. 三个架构冲突（必须先定，否则 P0-2 会返工）

### 冲突 1：流式生成 vs 逐句校验

当前 pipeline 是「检索 → 生成 → LLM NLI 逐句校验 → 判定 status/faithfulness → 一次性返回」。如果改成边生成边吐，会出现：**用户已经读完答案，系统才回来说这段是幻觉或应当拒答。**

三种处理方式：

| 方式 | 用户体验 | 与现有可信度体系一致性 |
|------|----------|------------------------|
| a. 流式吐原文，校验结论后置追加 | 可能先读到幻觉内容 | 冲突（校验形同虚设） |
| **b. 流式只用于步骤链 + 生成中状态，答案整段校验后渲染** | 有「正在生成」的实时感，答案一次性出现 | 完全一致 ✅ |
| c. 先流式再撤回/替换 | 内容跳变，拒答场景很怪 | 一致但体验差 |

**建议 b**：ThoughtChain 提供「实时感」，Bubble 只在 `final` 事件后渲染。这样既满足「动态展示检索过程」，又不破坏「先校验再交付」这个项目的核心卖点。如果一定要字级打字机，可以让 Bubble 在 final 后**本地播放**打字机动画——视觉上是流式，语义上是已校验内容。这是最优解，稍后详细说明。

### 冲突 2：ThoughtChain 的步骤从哪来

当前 API 只返回最终 `trace / retries / attempts`，没有实时阶段推送。两条路：

| 方式 | 代价 | 真实性 |
|------|------|--------|
| 前端本地计时模拟（检索 0.3s → 召回 → 重排 → 生成） | 零后端改动 | **假进度**，耗时与实际不符，面试被问会尴尬 |
| **后端加 SSE `/api/kb/{id}/query/stream`**，pipeline 加 `on_progress` 回调 | 后端约 100 行（事件源 + 回调埋点） | 真实，能报「召回 5 个片段 / 重排 12 候选用 4900ms」 |

**建议走后端 SSE**。这个项目已经在强调「不糊弄」，假进度条与整体调性冲突。

### 冲突 3：两套 UI 库并存

`ant-design-vue` 约 1.4MB（gzip 400KB+）。与 Element Plus 并存会让包体翻倍，且控件外观不一致。

**建议**：不引入 ant-design-vue。用 `design-tokens.css` 把 Element Plus 的 CSS 变量改造成 Ant Design 的度量体系（8px 网格、32px 控件、56px 行高、antd 语义色），视觉统一由 token 保证，避免双库。

> 需求第四条「品牌色保持现有蓝色系，但语义色用 Ant Design 标准色板」存在一个小矛盾：现有主色 `#3370FF` 不在 antd 色板内。**建议**：主色保留 `#3370FF`，语义色改用 antd 标准（成功 `#52C41A` / 警告 `#FAAD14` / 错误 `#FF4D4F` / 信息 `#1677FF`）。

---

## 4. 待建组件清单（方案 B）

| 组件 | 对应 @ant-design/x | 关键 API | 复杂度 |
|------|--------------------|----------|--------|
| `XBubble.vue` | Bubble | `role` / `avatar` / `typing` / 默认插槽（正文）/ `#footer`（引用、可信度、反馈） | 低 |
| `XBubbleList.vue` | Bubble.List | `items` / 自动贴底 / 用户上滑时暂停自动滚动 / 回到最新按钮 | 中 |
| `XSender.vue` | Sender | 自适应高度 / `Ctrl+Enter` / 粘贴图片触发上传 / `loading` 时切换为「停止生成」/ 附件预览 | 中高 |
| `XConversations.vue` | Conversations | 列表项 / 新建 / 重命名 / 删除 / 当前项高亮 / 时间分组（今天/昨天/更早） | 中 |
| `XThoughtChain.vue` | ThoughtChain | `steps[]`（`title` / `status: pending\|running\|success\|error` / `detail` / `elapsed`）/ 可折叠 / 结束后默认收起 | 中 |
| `XMarkdown.vue` | Bubble 内置 Markdown | markdown-it / 代码高亮 / 引用角标 `[1]` 可点击跳转到对应片段 / **增量渲染**（流式时不重复解析全文） | 中高 |
| `XSourcePanel.vue` | — | 引用折叠面板：片段序号 / 来源文件 / 命中通道（图谱/关键词/向量）/ 可信度 / 原文展开 | 低（复用现有 chunk 卡片） |

引用角标必须与片段序号**真正联动**（点 `[1]` 滚到第 1 个片段并高亮），否则只是装饰。

---

## 5. 设计规范落地表

| 需求 | 现状 | 落地方式 |
|------|------|----------|
| 间距基准 8px | 已有 `--spacing-*` 但取值混杂 | 重定义为 4/8/16/24/32/48 六档，全局替换硬编码 px |
| 按钮高 32px | Element Plus 默认 32（default）/ 40（large 被大量使用） | 移除所有 `size="large"`，统一 default；`--el-component-size: 32px` |
| 输入框高 32px | 同上一处 `size="large"` | 同上 |
| 表格行高 56px | Element Plus 默认 48 | `--el-table-row-height: 56px` + cell padding |
| 语义色 antd 标准 | 自定义 `--color-success` 等 | 覆盖为 `#52C41A` / `#FAAD14` / `#FF4D4F` |
| 空态有引导按钮 | 部分只有文案 | `EmptyState` 增加 `#action` 插槽，三处（无对话/无报告/无知识库）各给主按钮 |

---

## 6. 逐页交付与验收标准

每页交付后停下，验收不靠「构建通过」，靠可复现证据。

| 阶段 | 交付物 | 验收标准（我会实际执行） |
|------|--------|--------------------------|
| **P0-1** | 问答页静态骨架（新三栏 + Conversations + BubbleList + Sender） | CDP 截图 + 点击示例问题得到答案 + 会话重命名成功 + console 0 错误 |
| **P0-2** | SSE 后端 + ThoughtChain + 打字机 | 步骤链出现真实耗时（与后端日志数值一致）；停止生成能中断请求；网络面板可见 `text/event-stream` |
| **P0-3** | 引用面板 + 六态徽标 + 未支撑断言 | 点 `[1]` 能定位到片段；拒答题不显示百分比；低可信与拒答视觉可区分 |
| **P1-1** | 评测看板趋势 + 详情抽屉 | 抽屉内逐题得分与失败归因可读；趋势为 null 时不画箭头（沿用 ADR-024 语义） |
| **P1-2** | 知识库「评测」入口 | 点击直达该库评测页并自动选中 |
| **P2** | 设计 token + 空态 | 全部页面横向溢出 0；控件高度实测 32px；表格行高实测 56px |

回归门禁每阶段都要跑：`vue-tsc --noEmit`、`npm run build`、`scripts/verify_qa_states.py`、`scripts/verify_deploy.py`。

### 实际进度

| 阶段 | 状态 | 证据 |
|------|------|------|
| P0-1 骨架 | 完成 | `scripts/verify_qa_states.py` 全通过；`docs/screenshots/qa-new-states.png` |
| P0-2 流式 + 思考链 | 完成 | `scripts/verify_stream.py`（协议/字段/断连）；`scripts/verify_thought_chain.py`（首事件 0.5s、摘要随阶段变化、完成后收起、3 步齐全、0 console）；`docs/screenshots/qa-thought-chain.png`、`qa-stream-final.png`；决策见 ADR-033/034 |
| P0-2 验收补齐：步骤耗时可核对 | 完成 | 后端 `[step]`/`[stream]` 日志与前端 `elapsedMs` 同源；`scripts/probe_sse_timing.py` 逐字节测到达时刻——冷启动首次提问 retrieve 814/782ms、generate 620/620ms、ground 629/632ms 三项对齐（修前 retrieve 偏 +1150ms、generate 偏 −1117ms）；决策见 ADR-039 |
| P0-3 引用与校验呈现 | 完成 | `scripts/verify_citations.py`（角标 3 个全部可点、点击后展开并定位到第 N 条（在视口内）、相邻角标间距 6px、角标组不跨行、截断实测 66px→展开 287px、来源显示真实文件名而非通道名、分数标 RRF 而非相似度、0 console）；`docs/screenshots/qa-citations.png`；决策见 ADR-035/036 |
| P1-1 评测趋势 + 详情抽屉 | 完成 | `scripts/verify_eval_trend.py`（列表时间非递增、抽屉 760px、逐题 5 条、对比项 4 个、耗时 +191ms 判为「变差=红」、5 份真实评测报告）；`docs/screenshots/eval-trend.png`、`eval-drawer.png`；决策见 ADR-037/038 |
| P1-2 知识库「评测」入口 | 完成 | 同一脚本断言：点操作列「评测」→ `/eval?kb=kb_xxx`，落地下拉自动选中该库 |
| P2 设计 token + 空态 | 完成 | `scripts/verify_tokens.py`（按钮 `[32]`、输入框 `[32]`、表格 td=56、`--space-2/3/4/5`=8/16/24/32、语义色=antd 且 EP 变量同步、1440/1024 横向溢出 0、三处空态文案+按钮（清空搜索 / 示例问题 4 个 / 新建评测 primary）、console 0）；`docs/screenshots/empty-knowledge.png`、`empty-qa.png`、`empty-eval.png`；决策见 ADR-040 |
| 工程化 P0：CI 门禁 | 完成 | `.github/workflows/ci.yml` 三 job（backend 17 单测 / frontend npm ci+build / secret-scan 拦 .env 与私钥）；密钥扫描双向验证（`.env.example` 不误伤、真 `.env` 被拦）；`npm ci --dry-run` lock 一致、`build` 1.70s、`pip --dry-run` 依赖可解；决策见 ADR-042 |

---

## 7. 需要你拍板的三个问题

1. **路线**：B（留 Vue 自建等价组件，推荐）还是 A（迁 React 用官方 @ant-design/x）？
2. **流式**：接受「答案校验后一次性渲染 + 本地打字机」吗？还是坚持真字级流式（那会牺牲校验前置）？
3. **后端**：允许为 ThoughtChain 加 SSE 接口（约 100 行，含进度回调埋点）吗？

确认后我从 P0-1 开始，改完停下等你看截图和实际操作结果。
