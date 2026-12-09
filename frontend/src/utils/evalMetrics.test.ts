/**
 * 评测指标口径与对比逻辑的单测
 *
 * 这个文件盯的是三类真实踩过的坑：
 *  1. 方向语义：耗时 5076ms → 157ms 是变好（cls=up），不是「数值变小」。
 *     按数值上色会把「变慢了」显示成绿色。
 *  2. 缺值 vs 零值：没打分 ≠ 0 分（ADR-024）。缺值必须返回 null，
 *     画一排「--」会被读成 0 分。
 *  3. 量纲与精度：差值不写单位（+0.05）读者没法判断是 5 个百分点还是 5%。
 */
import { describe, it, expect } from 'vitest'
import {
  METRIC_DEFS,
  readMetric,
  fmtMetric,
  fmtDelta,
  compareWithPrevious,
  buildCompareRows,
  LOWER_IS_BETTER,
  type MetricDef,
} from './evalMetrics'

const MINUS = '−' // U+2212，不是 ASCII 减号

const byKey = (key: string): MetricDef => {
  const def = METRIC_DEFS.find((d) => d.key === key)
  if (!def) throw new Error(`指标定义缺失：${key}`)
  return def
}

const pct = byKey('pass_rate_pct')
const score = byKey('avg_faithfulness')
const ms = byKey('avg_query_time_ms')
const total = byKey('total_questions')

describe('readMetric：从 summary 取指标', () => {
  it('pass_rate 存的是 0~1 比例，读出来换成百分数', () => {
    expect(readMetric({ pass_rate: 0.8 }, 'pass_rate_pct')).toBeCloseTo(80, 6)
    expect(readMetric({ pass_rate: 1 }, 'pass_rate_pct')).toBe(100)
    expect(readMetric({ pass_rate: 0 }, 'pass_rate_pct')).toBe(0)
  })

  it('字段缺失返回 null，不是 0', () => {
    expect(readMetric({}, 'pass_rate_pct')).toBeNull()
    expect(readMetric({}, 'avg_faithfulness')).toBeNull()
    expect(readMetric({}, 'avg_query_time_ms')).toBeNull()
    expect(readMetric(null, 'avg_faithfulness')).toBeNull()
  })

  it('字段类型不对也返回 null（后端换字段时不至于显示 NaN）', () => {
    expect(readMetric({ avg_faithfulness: '0.6' }, 'avg_faithfulness')).toBeNull()
    expect(readMetric({ pass_rate: null }, 'pass_rate_pct')).toBeNull()
  })

  it('题目总数缺省按 0 计（没有题目就是没有，不是未知）', () => {
    expect(readMetric({}, 'total_questions')).toBe(0)
    expect(readMetric({ total_questions: 12 }, 'total_questions')).toBe(12)
  })
})

describe('fmtMetric：绝对值展示', () => {
  it('按量纲给精度', () => {
    expect(fmtMetric('int', 12.6)).toBe('13')
    expect(fmtMetric('pct', 74.074)).toBe('74.1%')
    expect(fmtMetric('score', 0.61803)).toBe('0.62')
    expect(fmtMetric('ms', 320)).toBe('320ms')
    expect(fmtMetric('ms', 1570)).toBe('1.6s')
  })

  it('null 显示 --，不能显示 0', () => {
    expect(fmtMetric('score', null)).toBe('--')
    expect(fmtMetric('pct', null)).toBe('--')
  })
})

describe('fmtDelta：差值必须带量纲', () => {
  it('百分比用 pp，避免与相对增幅混淆', () => {
    expect(fmtDelta('pct', 5)).toBe('+5.0pp')
    expect(fmtDelta('pct', -5)).toBe(`${MINUS}5.0pp`)
  })

  it('分数保留 3 位', () => {
    expect(fmtDelta('score', 0.021)).toBe('+0.021')
    expect(fmtDelta('score', -0.021)).toBe(`${MINUS}0.021`)
  })

  it('整数四舍五入', () => {
    expect(fmtDelta('int', 2.4)).toBe('+2')
    expect(fmtDelta('int', -1.6)).toBe(`${MINUS}2`)
  })

  it('耗时自动换 ms / s', () => {
    expect(fmtDelta('ms', 240)).toBe('+240ms')
    expect(fmtDelta('ms', -4919)).toBe(`${MINUS}4.9s`)
  })

  it('耗时先取整再格式化——否则会得到「123.456ms」', () => {
    expect(fmtDelta('ms', -123.456)).toBe(`${MINUS}123ms`)
  })
})

describe('compareWithPrevious：方向语义', () => {
  it('耗时是唯一「越低越好」的指标', () => {
    expect(LOWER_IS_BETTER.has('avg_query_time_ms')).toBe(true)
    expect(LOWER_IS_BETTER.has('pass_rate_pct')).toBe(false)
    expect(LOWER_IS_BETTER.has('avg_faithfulness')).toBe(false)
  })

  it('重排把耗时从 5076ms 降到 157ms：数值变小，但算变好', () => {
    const d = compareWithPrevious(ms, 157, 5076)
    expect(d).toEqual({ text: `${MINUS}4.9s`, cls: 'up' })
  })

  it('耗时变慢算变差（不能因为数值变大就上绿色）', () => {
    const d = compareWithPrevious(ms, 5076, 157)
    expect(d).toEqual({ text: '+4.9s', cls: 'down' })
  })

  it('通过率上升算变好', () => {
    expect(compareWithPrevious(pct, 74.07, 35.19)).toEqual({ text: '+38.9pp', cls: 'up' })
  })

  it('可信度下降算变差', () => {
    expect(compareWithPrevious(score, 0.58, 0.62)).toEqual({ text: `${MINUS}0.040`, cls: 'down' })
  })

  it('完全相同显示持平，且是单独一档颜色', () => {
    expect(compareWithPrevious(score, 0.5, 0.5)).toEqual({ text: '持平', cls: 'flat' })
  })

  it('浮点噪声也算持平（不画「+0.0pp ↑」）', () => {
    expect(compareWithPrevious(score, 0.5 + 1e-12, 0.5)).toEqual({ text: '持平', cls: 'flat' })
  })

  it('任一侧缺值就返回 null——没打分不是 0 分', () => {
    expect(compareWithPrevious(score, 0.5, null)).toBeNull()
    expect(compareWithPrevious(score, null, 0.5)).toBeNull()
    expect(compareWithPrevious(score, null, null)).toBeNull()
  })

  it('0 是有效值，要正常参与对比', () => {
    expect(compareWithPrevious(total, 0, 10)).toEqual({ text: `${MINUS}10`, cls: 'down' })
    expect(compareWithPrevious(total, 0, 0)).toEqual({ text: '持平', cls: 'flat' })
  })
})

describe('compareWithPrevious：耗时噪声门限', () => {
  // 依据：同一份代码连跑 5 次，平均耗时实测 2338 / 2529 / 2488 / 2727 / 2877ms，
  // 跨度 539ms。来源是 LLM 服务端排队与网络抖动。
  // 不设门限的话「+150ms」会被染成警示色，等于把噪声当回归。

  it('+150ms 落在波动范围内：不判好坏，但不能吞掉数值', () => {
    const d = compareWithPrevious(ms, 2877, 2727)
    expect(d?.cls).toBe('flat')
    expect(d?.text ?? '').toContain('波动范围内')
    expect(d?.text ?? '').toContain('150')
  })

  it('相对门限覆盖大基线上的小差值：5000ms 基线 +200ms 也算波动', () => {
    // 15% × 5000 = 750ms 的闸门，200ms 远低于它
    expect(compareWithPrevious(ms, 5200, 5000)?.cls).toBe('flat')
  })

  it('越过绝对门限就照常判变差', () => {
    // 400ms > max(300, 1000 × 15% = 150)
    const d = compareWithPrevious(ms, 1400, 1000)
    expect(d?.cls).toBe('down')
    expect(d?.text).toBe('+400ms')
  })

  it('真实的大幅改善不会被门限吞掉（校验后置的预期效果）', () => {
    // 2877 → 783ms，差值 2094ms 远超门限
    expect(compareWithPrevious(ms, 783, 2877)?.cls).toBe('up')
  })

  it('门限只作用于耗时：百分比与分数的小幅变化照旧判方向', () => {
    expect(compareWithPrevious(pct, 100.5, 100)?.cls).toBe('up')
    expect(compareWithPrevious(score, 1.001, 1)?.cls).toBe('up')
  })
})

describe('buildCompareRows：详情抽屉整表', () => {  const cur = { total_questions: 12, pass_rate: 0.7407, avg_faithfulness: 0.69, avg_query_time_ms: 157 }
  const prev = { total_questions: 12, pass_rate: 0.3519, avg_faithfulness: 0.62, avg_query_time_ms: 5076 }

  it('按 METRIC_DEFS 顺序输出四行', () => {
    const rows = buildCompareRows(cur, prev)
    expect(rows.map((r) => r.label)).toEqual(METRIC_DEFS.map((d) => d.label))
    expect(rows).toHaveLength(4)
  })

  it('每行都有上一份、当前、变化三列，且变化带方向', () => {
    const rows = buildCompareRows(cur, prev)
    const rate = rows.find((r) => r.label === '通过率')
    expect(rate?.prev).toBe('35.2%')
    expect(rate?.cur).toBe('74.1%')
    expect(rate?.delta).toEqual({ text: '+38.9pp', cls: 'up' })

    const time = rows.find((r) => r.label === '平均查询耗时')
    expect(time?.delta).toEqual({ text: `${MINUS}4.9s`, cls: 'up' })
  })

  it('上一份缺某个指标时，该行 prev 显示 --、delta 为 null，其余行不受影响', () => {
    const broken = { total_questions: 12, pass_rate: 0.3519, avg_query_time_ms: 5076 }
    const rows = buildCompareRows(cur, broken)
    const faith = rows.find((r) => r.label === '平均可信度')
    expect(faith?.prev).toBe('--')
    expect(faith?.cur).toBe('0.69')
    expect(faith?.delta).toBeNull()

    const rate = rows.find((r) => r.label === '通过率')
    expect(rate?.delta).not.toBeNull()
  })
})
