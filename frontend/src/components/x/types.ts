/**
 * X 组件共享类型。
 *
 * 单独放文件的原因：`<script setup>` 内不允许 ES 模块导出，
 * 在 SFC 里写 `export interface` 会直接编译失败。
 */

export interface ConversationItem {
  id: string
  title: string
  /** 时间戳（ms），用于「今天 / 昨天 / 更早」分组 */
  timestamp: number
  /** 右下角次要信息，如「高可信 · 92%」 */
  meta?: string
  /** 是否基于上一轮追问 */
  followUp?: boolean
}

/** 思考链的一个步骤（P0-2 使用） */
export interface ThoughtStep {
  key: string
  title: string
  status: 'pending' | 'running' | 'success' | 'error' | 'skipped'
  detail?: string
  elapsedMs?: number
}
