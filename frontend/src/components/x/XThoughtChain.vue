<script setup lang="ts">
/**
 * XThoughtChain —— 对应 @ant-design/x 的 ThoughtChain。
 *
 * 解决的是「等待 8 秒的黑盒」问题：检索、重排、生成、校验四个阶段里，
 * 任何一个慢了，用户看到的都只是「转圈」。把阶段和耗时摆出来，
 * 用户才知道系统在干活，而不是以为它挂了。
 *
 * 交互约定：
 *   - 进行中：默认展开，正在跑的步骤高亮 + 呼吸点
 *   - 完成后：自动收起成一行摘要（避免挤占答案的注意力），可点开回看
 *   - 失败 / 降级：该步骤保留在链上，用颜色和文案说明，不隐藏
 */
import { computed, ref, watch } from 'vue'
import type { ThoughtStep } from './types'

const props = withDefaults(
  defineProps<{
    steps: ThoughtStep[]
    running?: boolean
  }>(),
  { running: false },
)

// 初次渲染就跟随状态：历史消息回看时是收起的，正在提问时是展开的
const expanded = ref(props.running)
watch(
  () => props.running,
  (r) => {
    expanded.value = r
  },
)

const current = computed(() => {
  const list = props.steps
  return list.length ? list[list.length - 1] : null
})

const totalMs = computed(() =>
  props.steps.reduce((sum, s) => sum + (s.elapsedMs || 0), 0),
)

const totalText = computed(() =>
  totalMs.value >= 1000 ? `${(totalMs.value / 1000).toFixed(1)}s` : `${totalMs.value}ms`,
)

const summary = computed(() => {
  if (!props.steps.length) return '正在准备…'
  if (props.running) return `${current.value?.title || '处理中'}…`
  const failed = props.steps.filter((s) => s.status === 'error').length
  return failed
    ? `共 ${props.steps.length} 步，${failed} 步未通过`
    : `已完成 ${props.steps.length} 步`
})
</script>

<template>
  <div class="xtc" :class="{ running }">
    <button class="xtc-head" type="button" @click="expanded = !expanded">
      <span class="xtc-pulse" :class="{ on: running }" aria-hidden="true" />
      <span class="xtc-summary">{{ summary }}</span>
      <span v-if="!running && totalMs" class="xtc-total">{{ totalText }}</span>
      <span class="xtc-arrow" :class="{ open: expanded }" aria-hidden="true">›</span>
    </button>

    <el-collapse-transition>
      <ol v-show="expanded" class="xtc-body">
        <li v-for="s in steps" :key="s.key" class="xtc-step" :class="s.status">
          <span class="xtc-mark" aria-hidden="true">
            <span v-if="s.status === 'running'" class="xtc-spin" />
            <span v-else-if="s.status === 'success'">✓</span>
            <span v-else-if="s.status === 'error'">!</span>
            <span v-else-if="s.status === 'skipped'">–</span>
            <span v-else>·</span>
          </span>

          <div class="xtc-main">
            <div class="xtc-title">
              {{ s.title }}
              <span v-if="s.elapsedMs" class="xtc-ms">{{ s.elapsedMs }}ms</span>
            </div>
            <div v-if="s.detail" class="xtc-detail">{{ s.detail }}</div>
          </div>
        </li>
      </ol>
    </el-collapse-transition>
  </div>
</template>

<style scoped>
.xtc {
  margin-bottom: 12px;
  padding: 8px 10px;
  border: 1px solid var(--color-border-light);
  border-radius: 8px;
  background: #fafbfc;
}

.xtc-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 2px 0;
  border: none;
  background: transparent;
  font: inherit;
  font-size: 12px;
  color: var(--color-text-secondary);
  cursor: pointer;
  text-align: left;
}

.xtc-summary {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.xtc-total {
  color: var(--color-text-tertiary);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.xtc-arrow {
  color: var(--color-text-tertiary);
  transition: transform 0.18s;
  font-size: 14px;
  line-height: 1;
}

.xtc-arrow.open {
  transform: rotate(90deg);
}

/* 运行中的呼吸点：比转圈图标更容易做，也不会在低端机掉帧 */
.xtc-pulse {
  width: 7px;
  height: 7px;
  flex-shrink: 0;
  border-radius: 50%;
  background: var(--color-border);
}

.xtc-pulse.on {
  background: var(--color-primary);
  animation: xtc-breathe 1.2s ease-in-out infinite;
}

@keyframes xtc-breathe {
  0%, 100% { opacity: 0.35; transform: scale(0.85); }
  50% { opacity: 1; transform: scale(1); }
}

.xtc-body {
  list-style: none;
  margin: 6px 0 0;
  padding: 0;
}

.xtc-step {
  display: flex;
  gap: 8px;
  padding: 4px 0;
  font-size: 12px;
  line-height: 1.6;
}

.xtc-mark {
  width: 14px;
  height: 16px;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 700;
  color: var(--color-text-tertiary);
}

.xtc-step.success .xtc-mark { color: var(--color-success); }
.xtc-step.error .xtc-mark { color: var(--color-danger); }
.xtc-step.running .xtc-mark { color: var(--color-primary); }
.xtc-step.skipped .xtc-mark { color: var(--color-warning); }

.xtc-spin {
  width: 10px;
  height: 10px;
  border: 2px solid var(--color-primary-light);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: xtc-rotate 0.8s linear infinite;
}

@keyframes xtc-rotate {
  to { transform: rotate(360deg); }
}

.xtc-main {
  min-width: 0;
}

.xtc-title {
  display: flex;
  align-items: baseline;
  gap: 6px;
  color: var(--color-text-primary);
}

.xtc-step.running .xtc-title { color: var(--color-primary); }

.xtc-ms {
  color: var(--color-text-tertiary);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
}

.xtc-detail {
  color: var(--color-text-tertiary);
  word-break: break-word;
}
</style>
