<script setup lang="ts">
/**
 * XBubble —— 对应 @ant-design/x 的 Bubble。
 *
 * 只负责「一条消息的气泡外观」，不关心内容是什么：
 *   正文走默认插槽，时间/可信度/操作走 #footer，头像走 #avatar。
 */
withDefaults(
  defineProps<{
    role?: 'user' | 'assistant'
    name?: string
    /** 正在生成：显示闪烁光标，正文由父组件决定是逐字还是整段 */
    typing?: boolean
    /** 内容被标记为「不适用」（如拒答）：气泡用中性底色，不制造出错感 */
    muted?: boolean
  }>(),
  { role: 'assistant', typing: false, muted: false },
)
</script>

<template>
  <div class="xbubble" :class="[role, { muted }]">
    <div class="xb-avatar">
      <slot name="avatar">
        <span class="xb-avatar-glyph">{{ role === 'user' ? '我' : 'AI' }}</span>
      </slot>
    </div>

    <div class="xb-main">
      <div v-if="name" class="xb-name">{{ name }}</div>

      <div class="xb-body">
        <slot />
        <span v-if="typing" class="xb-caret" aria-hidden="true" />
      </div>

      <div v-if="$slots.footer" class="xb-footer">
        <slot name="footer" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.xbubble {
  display: flex;
  gap: 10px;
  margin-bottom: 20px;
}

/* 用户消息靠右，头像放右侧 */
.xbubble.user {
  flex-direction: row-reverse;
}

.xb-avatar {
  flex-shrink: 0;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--color-primary-light);
  color: var(--color-primary);
  font-size: 12px;
  font-weight: 600;
  user-select: none;
}

.xbubble.user .xb-avatar {
  background: var(--color-primary);
  color: #fff;
}

.xb-avatar-glyph {
  line-height: 1;
}

.xb-main {
  min-width: 0;
  max-width: min(760px, 82%);
  display: flex;
  flex-direction: column;
}

.xbubble.user .xb-main {
  align-items: flex-end;
}

.xb-name {
  font-size: 12px;
  color: var(--color-text-tertiary);
  margin-bottom: 4px;
}

.xb-body {
  padding: 12px 16px;
  border-radius: 12px;
  font-size: 14px;
  line-height: 1.75;
  color: var(--color-text-primary);
  background: #fff;
  border: 1px solid var(--color-border-light);
  word-break: break-word;
  overflow-wrap: anywhere;
}

/* 用户气泡用品牌色实底，视觉上明确区分「我说的」和「系统说的」 */
.xbubble.user .xb-body {
  background: var(--color-primary);
  border-color: var(--color-primary);
  color: #fff;
  border-bottom-right-radius: 4px;
}

.xbubble.assistant .xb-body {
  border-bottom-left-radius: 4px;
}

/* 拒答用中性灰：这是在诚实作答，不是故障 */
.xbubble.muted .xb-body {
  background: #f7f8fa;
  border-color: var(--color-border-light);
}

.xb-footer {
  margin-top: 8px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: var(--color-text-tertiary);
}

/* 生成中的光标 */
.xb-caret {
  display: inline-block;
  width: 6px;
  height: 15px;
  margin-left: 3px;
  vertical-align: -2px;
  background: var(--color-primary);
  animation: xb-blink 1s steps(2, start) infinite;
}

@keyframes xb-blink {
  to { visibility: hidden; }
}

@media (max-width: 768px) {
  .xb-main { max-width: 88%; }
  .xb-avatar { width: 28px; height: 28px; }
}
</style>
