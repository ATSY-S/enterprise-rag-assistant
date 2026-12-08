<script setup lang="ts">
/**
 * XBubbleList —— 对应 @ant-design/x 的 Bubble.List。
 *
 * 职责是滚动管理，这是聊天界面最容易做砸的地方：
 *   - 新消息进来要贴底
 *   - 但用户往上翻看历史时，不能每来一条就把他拽回底部
 *   - 他翻上去了就要给一个「回到最新」的出口
 */
import { ref, onMounted, onBeforeUnmount, nextTick } from 'vue'

const props = withDefaults(
  defineProps<{
    /** 内容变化时是否自动贴底（用户已在底部附近才生效） */
    autoScroll?: boolean
  }>(),
  { autoScroll: true },
)

const wrap = ref<HTMLElement | null>(null)
const atBottom = ref(true)
const THRESHOLD = 80

function measure() {
  const el = wrap.value
  if (!el) return
  atBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < THRESHOLD
}

function onScroll() {
  measure()
}

function scrollToBottom(smooth = true) {
  const el = wrap.value
  if (!el) return
  el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
  atBottom.value = true
}

/** 父组件在插入新消息后调用；用户上滑查看历史时不打扰 */
async function notifyNewContent(force = false) {
  if (!props.autoScroll && !force) return
  await nextTick()
  if (force || atBottom.value) scrollToBottom(!force)
}

onMounted(() => {
  const el = wrap.value
  el?.addEventListener('scroll', onScroll, { passive: true })
  measure()
})

onBeforeUnmount(() => {
  wrap.value?.removeEventListener('scroll', onScroll)
})

defineExpose({ scrollToBottom, notifyNewContent })
</script>

<template>
  <div class="xbubble-list-wrap">
    <div ref="wrap" class="xbubble-list">
      <slot />
    </div>

    <transition name="xb-fade">
      <button
        v-if="!atBottom"
        class="xb-back-bottom"
        type="button"
        @click="scrollToBottom(true)"
      >
        ↓ 回到最新
      </button>
    </transition>
  </div>
</template>

<style scoped>
.xbubble-list-wrap {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
}

.xbubble-list {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px 8px;
  scroll-behavior: smooth;
}

.xb-back-bottom {
  position: absolute;
  bottom: 12px;
  left: 50%;
  transform: translateX(-50%);
  font: inherit;
  font-size: 12px;
  padding: 6px 14px;
  color: var(--color-primary);
  background: #fff;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
  cursor: pointer;
}

.xb-back-bottom:hover {
  border-color: var(--color-primary);
}

.xb-fade-enter-active,
.xb-fade-leave-active {
  transition: opacity 0.18s, transform 0.18s;
}
.xb-fade-enter-from,
.xb-fade-leave-to {
  opacity: 0;
  transform: translate(-50%, 6px);
}
</style>
