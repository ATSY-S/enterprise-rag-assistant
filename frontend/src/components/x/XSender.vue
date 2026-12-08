<script setup lang="ts">
/**
 * XSender —— 对应 @ant-design/x 的 Sender。
 *
 * 三个容易被做错的地方：
 *  1. 只按 Enter 发送：中文输入法选词时按 Enter 会误发，所以用 Ctrl/Cmd+Enter。
 *  2. 生成中按钮必须变成「停止」：只转圈不给出口，用户只能刷页面。
 *  3. textarea 自增高要封顶：否则粘一大段文字会把输入区撑到屏幕外。
 */
import { ref, computed, watch, nextTick, onMounted } from 'vue'

const props = withDefaults(
  defineProps<{
    modelValue: string
    loading?: boolean
    disabled?: boolean
    placeholder?: string
    /** 最多撑到几行，超出内部滚动 */
    maxRows?: number
  }>(),
  {
    loading: false,
    disabled: false,
    placeholder: '输入问题，Ctrl+Enter 发送',
    maxRows: 6,
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', v: string): void
  (e: 'submit'): void
  (e: 'stop'): void
  (e: 'paste-file', files: File[]): void
}>()

const el = ref<HTMLTextAreaElement | null>(null)

const canSend = computed(
  () => props.modelValue.trim().length > 0 && !props.loading && !props.disabled,
)

const LINE = 22
const PADDING = 20

function resize() {
  const t = el.value
  if (!t) return
  t.style.height = 'auto'
  const max = LINE * props.maxRows + PADDING
  t.style.height = `${Math.min(t.scrollHeight, max)}px`
  t.style.overflowY = t.scrollHeight > max ? 'auto' : 'hidden'
}

watch(() => props.modelValue, () => nextTick(resize))

onMounted(resize)

function onInput(e: Event) {
  const v = (e.target as HTMLTextAreaElement).value
  emit('update:modelValue', v)
  nextTick(resize)
}

function onKeydown(e: KeyboardEvent) {
  // isComposing：中文输入法未上屏时不要接管回车
  const composing = (e as KeyboardEvent & { isComposing?: boolean }).isComposing
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !composing) {
    e.preventDefault()
    if (canSend.value) emit('submit')
    else if (props.loading) emit('stop')
    return
  }
  if (e.key === 'Escape' && props.loading) {
    e.preventDefault()
    emit('stop')
  }
}

/** 粘贴文件：只有真的带文件时才拦，普通文本粘贴保持浏览器默认 */
const PASTABLE = ['.md', '.markdown', '.txt', '.pdf', '.docx', '.csv']

function onPaste(e: ClipboardEvent) {
  const files = Array.from(e.clipboardData?.files ?? [])
  if (!files.length) return
  e.preventDefault()
  const ok = files.filter((f) =>
    PASTABLE.some((ext) => f.name.toLowerCase().endsWith(ext)),
  )
  emit('paste-file', ok.length ? ok : files)
}

function onAttach(e: Event) {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  if (files.length) emit('paste-file', files)
  input.value = ''
}

function pick() {
  el.value?.parentElement?.querySelector<HTMLInputElement>('.xs-file')?.click()
}

defineExpose({ focus: () => el.value?.focus() })
</script>

<template>
  <div class="xsender" :class="{ disabled }">
    <textarea
      ref="el"
      class="xs-input"
      :value="modelValue"
      :placeholder="placeholder"
      :disabled="disabled"
      rows="1"
      @input="onInput"
      @keydown="onKeydown"
      @paste="onPaste"
    />

    <div class="xs-bar">
      <div class="xs-bar-left">
        <button class="xs-icon-btn" type="button" title="附加文档（也可直接粘贴）" @click="pick">
          <el-icon><Paperclip /></el-icon>
        </button>
        <input
          class="xs-file"
          type="file"
          multiple
          accept=".md,.markdown,.txt,.pdf,.docx,.csv"
          @change="onAttach"
        />
        <span class="xs-hint">Ctrl+Enter 发送 · 可粘贴文档</span>
      </div>

      <button
        v-if="loading"
        class="xs-send stop"
        type="button"
        @click="emit('stop')"
      >
        <el-icon><VideoPause /></el-icon> 停止
      </button>
      <button
        v-else
        class="xs-send"
        type="button"
        :disabled="!canSend"
        @click="emit('submit')"
      >
        <el-icon><Promotion /></el-icon> 发送
      </button>
    </div>
  </div>
</template>

<style scoped>
.xsender {
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: #fff;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.xsender:focus-within {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px rgba(51, 112, 255, 0.08);
}

.xsender.disabled {
  opacity: 0.6;
  pointer-events: none;
}

.xs-input {
  display: block;
  width: 100%;
  border: none;
  outline: none;
  resize: none;
  background: transparent;
  font: inherit;
  font-size: 14px;
  line-height: 22px;
  color: var(--color-text-primary);
  padding: 10px 14px 0;
  min-height: 32px;
}

.xs-input::placeholder {
  color: var(--color-text-tertiary);
}

.xs-input:disabled {
  cursor: not-allowed;
}

.xs-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px 8px 8px;
}

.xs-bar-left {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.xs-icon-btn {
  width: 32px;
  height: 32px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  background: transparent;
  border-radius: 8px;
  color: var(--color-text-tertiary);
  cursor: pointer;
  font-size: 16px;
}

.xs-icon-btn:hover {
  background: var(--color-border-light);
  color: var(--color-text-secondary);
}

.xs-file {
  display: none;
}

.xs-hint {
  font-size: 12px;
  color: var(--color-text-tertiary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 控件统一 32px 高（需求四） */
.xs-send {
  height: 32px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0 14px;
  font: inherit;
  font-size: 13px;
  color: #fff;
  background: var(--color-primary);
  border: none;
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.15s;
  flex-shrink: 0;
}

.xs-send:hover {
  background: var(--color-primary-hover);
}

.xs-send:disabled {
  background: #b9cffd;
  cursor: not-allowed;
}

.xs-send.stop {
  background: var(--color-text-secondary);
}

.xs-send.stop:hover {
  background: #4a5058;
}

@media (max-width: 768px) {
  .xs-hint { display: none; }
}
</style>
