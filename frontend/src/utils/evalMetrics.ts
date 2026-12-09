/**
 * 评测指标的口径、格式化与「与上一份对比」（纯函数，可单测）
 *
 * 为什么从 EvalDashboard.vue 里搬出来：
 *   原先这套逻辑在同一个文件里出现了两份——指标卡片一份、详情抽屉一份，
 *   逐字重复。改一处忘另一处，就是「卡片说 +5.0pp、抽屉说 +4.9pp」这类
 *   对不上账的来源。抽成纯函数后只剩一份实现，且能脱离 Vue 直接断言。
 *
 * 三条不能丢的语义（都踩过坑）：
 *  1. 方向不是「数值变大就好」。耗时越低越好，按数值上色会把变慢显示成绿色。
 *     所以 cls 表达的是「变好/变差」，不是「变大/变小」。
 *  2. 任一侧缺值就不给对比。没打分 ≠ 0 分（ADR-024），画一排「--」会被读成 0。
 *  3. 持平单独一档。差 1e-9 也算持平，否则浮点噪声会画出「+0.0pp ↑」。
 */
import { formatMs } from './format'

export type MetricKey = 'total_questions' | 'pass_rate_pct' | 'avg_faithfulness' | 'avg_query_time_ms'
export type MetricKind = 'int' | 'pct' | 'score' | 'ms'

export interface MetricDef {
  key: MetricKey
  label: string
  kind: MetricKind
}

export const METRIC_DEFS: MetricDef[] = [
  { key: 'total_questions', label: '题目总数', kind: 'int' },
  { key: 'pass_rate_pct', label: '通过率', kind: 'pct' },
  { key: 'avg_faithfulness', label: '平均可信度', kind: 'score' },
  { key: 'avg_query_time_ms', label: '平均查询耗时', kind: 'ms' },
]

/** 耗时是唯一「越低越好」的指标 */
export const LOWER_IS_BETTER: ReadonlySet<MetricKey> = new Set<MetricKey>(['avg_query_time_ms'])

/** 浮点比较的零阈值：小于它就算持平 */
const FLAT_EPSILON = 1e-9

/**
 * 耗时指标的业务噪声门限。
 *
 * 为什么只有耗时需要这个：同一份代码、同一份语料、同一台机器，
 * 连跑 5 次评测的平均耗时实测在 2338~2877ms 之间波动（跨度 539ms），
 * 来源是 LLM 服务端的排队和网络抖动。原来的实现把「+150ms」直接判成变差，
 * 等于把噪声当回归——用户会一直看见红绿闪烁，还会被误导去优化不存在的问题。
 *
 * 所以：差值同时小于「绝对门限」和「相对比例」时不判好坏，标为持平并注明原因。
 * 两个条件取 max 而不是 min：小基数（如 400ms）看绝对量，大基数看百分比，
 * 否则 200ms 的差异在 5s 的报告上会被当成噪声、在 500ms 的报告上又被当成回归。
 *
 * 注意这只是「判定口径」，数值本身照常显示——用户仍能看到 +150ms，
 * 只是不再被染成警示色。
 */
export const TIME_NOISE_MS = 300
export const TIME_NOISE_RATIO = 0.15

function isWithinNoise(def: MetricDef, diff: number, previous: number): boolean {
  if (def.kind !== 'ms') return false
  const gate = Math.max(TIME_NOISE_MS, Math.abs(previous) * TIME_NOISE_RATIO)
  return Math.abs(diff) < gate
}

/** 'up' = 变好，'down' = 变差，'flat' = 持平。不代表数值变大或变小。 */
export type DeltaClass = 'up' | 'down' | 'flat'

export interface MetricDelta {
  text: string
  cls: DeltaClass
}

/**
 * 从报告 summary 里读一个指标。
 * 后端存的是 pass_rate 比例（0~1），前端一律按百分数显示，换算在这里做一次。
 * 缺字段返回 null（不是 0）——这两者含义不同。
 */
export function readMetric(summary: any, key: MetricKey): number | null {
  if (!summary) return null
  if (key === 'total_questions') return Number(summary.total_questions ?? 0)
  if (key === 'pass_rate_pct') {
    const v = summary.pass_rate
    return typeof v === 'number' ? v * 100 : null
  }
  const v = summary[key]
  return typeof v === 'number' ? v : null
}

/** 绝对值展示：按量纲给精度，不给精度的话「0.6180339」会糊满一屏 */
export function fmtMetric(kind: MetricKind, v: number | null): string {
  if (v === null) return '--'
  if (kind === 'int') return String(Math.round(v))
  if (kind === 'pct') return `${v.toFixed(1)}%`
  if (kind === 'score') return v.toFixed(2)
  return formatMs(v)
}

/**
 * 差值必须带量纲：百分比用 pp、耗时用 ms/s、分数保留 3 位。
 * 只写「+0.05」的话，读者无法判断这是 5 个百分点还是 5%。
 *
 * 耗时这一支先取整再格式化：formatMs 对 1000 以下直接拼 `${ms}ms`，
 * 传 123.456 会得到「123.456ms」。
 */
export function fmtDelta(kind: MetricKind, diff: number): string {
  const sign = diff > 0 ? '+' : '−'
  const a = Math.abs(diff)
  if (kind === 'pct') return `${sign}${a.toFixed(1)}pp`
  if (kind === 'ms') return `${sign}${formatMs(Math.round(a))}`
  if (kind === 'score') return `${sign}${a.toFixed(3)}`
  return `${sign}${Math.round(a)}`
}

/**
 * 与上一份报告对比：返回要给用户看的文案与颜色档位。
 *
 * 返回 null 的情形只有一种——任一侧没数据。调用方据此说明「没有可对比的上一份」，
 * 而不是画一排「--」让人以为是 0。
 */
export function compareWithPrevious(
  def: MetricDef,
  current: number | null,
  previous: number | null,
): MetricDelta | null {
  if (current === null || previous === null) return null

  const diff = current - previous
  if (Math.abs(diff) < FLAT_EPSILON) return { text: '持平', cls: 'flat' }

  // 耗时落在业务噪声内：数值照常给出，但不判好也不判坏。
  // 直接吞掉不显示会让用户以为「没变」；显示成红绿又是在撒谎。
  if (isWithinNoise(def, diff, previous)) {
    return { text: `${fmtDelta(def.kind, diff)}（波动范围内）`, cls: 'flat' }
  }

  const lowerIsBetter = LOWER_IS_BETTER.has(def.key)
  const better = lowerIsBetter ? diff < 0 : diff > 0
  return { text: fmtDelta(def.kind, diff), cls: better ? 'up' : 'down' }
}

export interface CompareRow {
  label: string
  prev: string
  cur: string
  delta: MetricDelta | null
}

/** 详情抽屉用的整表对比：一份当前 summary，一份上一份 summary */
export function buildCompareRows(current: any, previous: any): CompareRow[] {
  return METRIC_DEFS.map((d) => {
    const cur = readMetric(current, d.key)
    const prev = readMetric(previous, d.key)
    return {
      label: d.label,
      prev: fmtMetric(d.kind, prev),
      cur: fmtMetric(d.kind, cur),
      delta: compareWithPrevious(d, cur, prev),
    }
  })
}
