/**
 * 全局统一数据格式化工具
 */

/** 日期格式化：YYYY-MM-DD HH:mm */
export function formatDateTime(iso: string): string {
  if (!iso) return '-'
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 文件大小自动换算 KB / MB */
export function formatFileSize(kb: number): string {
  if (kb >= 1024) return `${(kb / 1024).toFixed(1)} MB`
  return `${kb.toFixed(1)} KB`
}

/** 数字千分位分隔 */
export function formatNumber(n: number): string {
  return n.toLocaleString('zh-CN')
}

/** 耗时展示 */
export function formatMs(ms: number): string {
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)}s`
  return `${ms}ms`
}

/**
 * 校验方式的展示名。
 *
 * 后端返回的是机器可读的 method（llm_nli / rule_fast / rule_fallback），
 * 直接摊在界面上是「llm_nli」这种给开发者看的字符串。
 * 更重要的是 rule_fast：这次**没调 LLM**，用户有权知道，
 * 否则「可信度 100%」会被读成「逐句核过了」。
 */
const GROUNDING_LABEL: Record<string, string> = {
  llm_nli: '逐句校验',
  cite_align: '引用对齐',
  rule_fast: '规则快校',
  rule_fallback: '规则兜底',
  rule: '规则校验',
}

export function formatGroundingMethod(method?: string | null): string {
  if (!method) return ''
  return GROUNDING_LABEL[method] ?? method
}

/** 与 formatGroundingMethod 配套的悬停说明：讲清楚「为什么省了一次 LLM」 */
export function groundingMethodHint(method?: string | null): string {
  switch (method) {
    case 'cite_align':
      return '每条断言都在它自己标注的引用片段上逐字核对（数字与措辞一致），未调用 LLM'
    case 'rule_fast':
      return '本次答案为原文重述（无数字/专名/否定），按关键词覆盖率核对，未调用 LLM'
    case 'rule_fallback':
      return 'LLM 校验不可用，已降级为规则校验：只能发现数字与字面冲突'
    case 'llm_nli':
      return '逐句与原文比对（LLM NLI）'
    default:
      return ''
  }
}
