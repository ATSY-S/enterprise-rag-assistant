import { describe, expect, it } from 'vitest'
import { formatGroundingMethod, groundingMethodHint } from './format'

describe('formatGroundingMethod', () => {
  it('把机器可读的 method 翻成用户能读懂的中文', () => {
    expect(formatGroundingMethod('llm_nli')).toBe('逐句校验')
    expect(formatGroundingMethod('cite_align')).toBe('引用对齐')
    expect(formatGroundingMethod('rule_fast')).toBe('规则快校')
    expect(formatGroundingMethod('rule_fallback')).toBe('规则兜底')
  })

  it('未知 method 原样返回，而不是编一个像样的名字', () => {
    // 后端新增 method 时前端还没跟上，此时「显示得难看」比「显示得像真的」安全
    expect(formatGroundingMethod('some_new_method')).toBe('some_new_method')
  })

  it('空值返回空串，不显示「校验 」这种半个词', () => {
    expect(formatGroundingMethod('')).toBe('')
    expect(formatGroundingMethod(null)).toBe('')
    expect(formatGroundingMethod(undefined)).toBe('')
  })
})

describe('groundingMethodHint', () => {
  it('快校要明说没调 LLM，否则 100% 会被读成逐句核过', () => {
    expect(groundingMethodHint('rule_fast')).toContain('未调用 LLM')
  })

  it('引用对齐也要说明没调 LLM，并交代依据是引用片段', () => {
    const hint = groundingMethodHint('cite_align')
    expect(hint).toContain('未调用 LLM')
    expect(hint).toContain('引用片段')
  })

  it('兜底要说明能力边界', () => {
    expect(groundingMethodHint('rule_fallback')).toContain('降级')
  })

  it('未知 method 不瞎解释', () => {
    expect(groundingMethodHint('whatever')).toBe('')
  })
})
