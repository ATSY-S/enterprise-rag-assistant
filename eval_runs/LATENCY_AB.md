# 答案先推 vs 校验后补（实测）

> 这份文件的存在目的：README 里「感知延迟 1.6s → 0.64s」这个数字有出处。
> 同时记录**没有拿质量换速度**的证据（可信度未下降）。

采集时间：2026-12-09 09:51~09:57（同一台机器、同一知识库 `kb_b83521d4`、同一模型）

## 一、改造前的问题

一次问答的后端分段耗时（`[step]` 日志实测）：

```
retrieve   21ms   混合检索（图 + BM25 + 向量 + RRF）
generate  762ms   LLM 生成
ground    813ms   LLM NLI 逐句校验
--------------------------------
合计     1596ms
```

旧时序是 `generate → ground → final`，**答案必须等 ground 跑完才下发**。
也就是说 1596ms 里，后 813ms（51%）用户盯着「逐句校验」的转圈，而正文其实早就写完了。

## 二、改造后的事件时序

```
event: step     retrieve / generate 进度
event: answer   kind=draft      ← 生成完成即发，带正文 + 引用片段
event: step     ground 进度
event: answer   kind=verified   ← 校验完成，带可信度 / 拒答 / 逐句判定
event: final    完整结果（含 attempts / trace）
```

前端收到 `draft` 立刻启动打字机，可信度位置显示「校验中」；
收到 `verified` 只更新结论，不动正文。

## 三、后端实测（`scripts/verify_latency.py --runs 5`）

3 道题 × 5 次 = 15 个样本：

| 题目 | 首答 P50 | 完成 P50 | 首答/完成 |
|---|---|---|---|
| 公司2024年度营收是多少？同比增长多少？ | 1.14s | 2.02s | 56% |
| 公司软件服务收入占比多少？ | 931ms | 1.36s | 42% |
| 公司目前有多少员工？技术人员占比多少？ | 610ms | 1.51s | 40% |
| **总体** | **638ms** | **1.53s** | **42%** |

- 提前 **~900ms**（绝对收益接近一整段 `ground` 的耗时，符合「校验占 51%」的分段数据）
- **平均可信度 1.000（15 个样本）**，与改造前一致 → 没有降质
- 事件顺序全部正确：`draft` 早于 `verified`，`verified` 早于 `final`

后端日志可以交叉核对（同一次请求两侧数字相差 5ms，属传输开销）：

```
[answer] draft#0 1051ms 60 字 5 个引用
[answer] verified#0 2028ms faithfulness=1.0 passed=True
[stream] kb_b83521d4 结束：completed 步骤 6 个 首答 1046ms 总耗时 2014ms
```

## 四、前端实测（`scripts/verify_progressive.py`）

后端早发不等于用户早看到——前端完全可能缓存住等 verified。所以用 CDP 40ms 粒度轮询真实 DOM：

| 观测点 | 时刻 |
|---|---|
| 正文出现（`.qa-answer` ≥10 字符） | **935ms** |
| 「校验中」中间态出现 | 1484ms |
| 可信度数字出现（`.qa-score` 含 %） | **1606ms** |
| 两者相差 | **671ms** |
| console 错误 | 0 条 |

**从「等 1596ms 看第一个字」变成「935ms 看第一个字，671ms 后出可信度」**，
且用户能看到明确的「校验中」状态，而不是一段没有判定的文字。

> 阈值设为「差值 ≥300ms」而不是死磕 671ms：机器负载会让绝对值漂，
> 但「正文先到、结论后到」这个**顺序**必须稳定成立。

## 五、为什么不影响评测里的平均耗时

`pipeline` 的 `query_time_ms` 仍在循环结束后计算（含 `ground`），
所以评测报告的 `avg_query_time_ms` **不会**因为这次改造变好看。

这是刻意的：
- 评测衡量的是「答案 + 校验真正完成」的成本，不是感知延迟；
- 把感知延迟混进质量指标，会让「先推后补」看起来像性能优化，
  从而掩盖它其实一分算力都没省的事实。

感知延迟由 `verify_latency.py` 单独度量，两条指标各管一件事。

## 六、复现

```bash
./dev.bat start -WithEdge

# 后端：事件顺序 + 首答/完成 P50、P95
python scripts/verify_latency.py --runs 5

# 存基线，之后比对（首答慢了 300ms 以上或可信度掉了会失败）
python scripts/verify_latency.py --runs 5 --save eval_runs/latency_baseline.json
python scripts/verify_latency.py --runs 5 --compare eval_runs/latency_baseline.json

# 前端：正文是否真的早于可信度出现
python scripts/verify_progressive.py
```
