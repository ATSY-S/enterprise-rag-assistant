<script setup lang="ts">
/**
 * XConversations —— 对应 @ant-design/x 的 Conversations。
 *
 * 会话列表的三个实际需求：
 *   - 新建：一眼能看到，不要藏在菜单里
 *   - 重命名：双击就地改，别弹窗打断
 *   - 删除：行内出现，hover 才显示，避免误触
 */
import { ref, computed, nextTick } from 'vue'
import type { ConversationItem } from './types'

const props = defineProps<{
  items: ConversationItem[]
  activeId?: string | null
  /** 新建按钮是否可用（如未选知识库时禁用） */
  createDisabled?: boolean
}>()

const emit = defineEmits<{
  (e: 'select', id: string): void
  (e: 'create'): void
  (e: 'rename', id: string, title: string): void
  (e: 'remove', id: string): void
}>()

const editingId = ref<string | null>(null)
const editingValue = ref('')
// v-for 内部用 ref="xxx" 会被 Vue 收集成数组，这里手动持有当前那个输入框
let editEl: HTMLInputElement | null = null
function setEditEl(el: unknown) {
  editEl = (el as HTMLInputElement | null) ?? null
}

function startEdit(item: ConversationItem) {
  editingId.value = item.id
  editingValue.value = item.title
  nextTick(() => {
    editEl?.focus()
    editEl?.select()
  })
}

function commitEdit(id: string) {
  const v = editingValue.value.trim()
  if (v) emit('rename', id, v)
  editingId.value = null
}

function cancelEdit() {
  editingId.value = null
}

/** 按日历天分组，而不是按「几小时前」——超过 24h 的「38 小时前」没人想看 */
const groups = computed(() => {
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const startOfYesterday = startOfToday - 86400_000

  const buckets: { label: string; items: ConversationItem[] }[] = [
    { label: '今天', items: [] },
    { label: '昨天', items: [] },
    { label: '更早', items: [] },
  ]

  for (const it of props.items) {
    if (it.timestamp >= startOfToday) buckets[0].items.push(it)
    else if (it.timestamp >= startOfYesterday) buckets[1].items.push(it)
    else buckets[2].items.push(it)
  }
  return buckets.filter((b) => b.items.length)
})
</script>

<template>
  <div class="xconv">
    <div class="xconv-head">
      <span class="xconv-title">对话</span>
      <button
        class="xconv-new"
        type="button"
        :disabled="createDisabled"
        title="新建对话"
        @click="emit('create')"
      >
        <el-icon><Plus /></el-icon> 新建
      </button>
    </div>

    <div class="xconv-list">
      <div v-if="!items.length" class="xconv-empty">
        <div class="xconv-empty-title">还没有对话</div>
        <div class="xconv-empty-desc">在右侧输入问题，或点一个示例问题开始</div>
      </div>

      <div v-for="g in groups" :key="g.label" class="xconv-group">
        <div class="xconv-group-label">{{ g.label }}</div>

        <div
          v-for="it in g.items"
          :key="it.id"
          class="xconv-item"
          :class="{ active: activeId === it.id }"
          @click="emit('select', it.id)"
        >
          <div class="xconv-row">
            <input
              v-if="editingId === it.id"
              :ref="setEditEl"
              v-model="editingValue"
              class="xconv-input"
              @click.stop
              @keydown.enter.stop="commitEdit(it.id)"
              @keydown.esc.stop="cancelEdit()"
              @blur="commitEdit(it.id)"
            />
            <span
              v-else
              class="xconv-item-title"
              :title="it.title + '（双击重命名）'"
              @dblclick.stop="startEdit(it)"
            >
              {{ it.title }}
            </span>

            <span v-if="it.followUp" class="xconv-badge" title="基于上一轮对话的追问">↩</span>

            <button
              class="xconv-del"
              type="button"
              title="删除该对话"
              @click.stop="emit('remove', it.id)"
            >
              <el-icon><Close /></el-icon>
            </button>
          </div>

          <div v-if="it.meta" class="xconv-meta">{{ it.meta }}</div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.xconv {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.xconv-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 12px 10px;
  flex-shrink: 0;
}

.xconv-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-secondary);
}

.xconv-new {
  height: 32px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0 10px;
  font: inherit;
  font-size: 12px;
  color: var(--color-primary);
  background: var(--color-primary-light);
  border: none;
  border-radius: 8px;
  cursor: pointer;
}

.xconv-new:hover:not(:disabled) {
  background: #d6e4ff;
}

.xconv-new:disabled {
  color: var(--color-text-tertiary);
  background: var(--color-border-light);
  cursor: not-allowed;
}

.xconv-list {
  flex: 1;
  overflow-y: auto;
  padding-bottom: 8px;
}

.xconv-empty {
  padding: 28px 16px;
  text-align: center;
}
.xconv-empty-title {
  font-size: 13px;
  color: var(--color-text-secondary);
  margin-bottom: 4px;
}
.xconv-empty-desc {
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-text-tertiary);
}

.xconv-group {
  margin-bottom: 4px;
}

.xconv-group-label {
  padding: 10px 14px 4px;
  font-size: 11px;
  color: var(--color-text-tertiary);
}

.xconv-item {
  padding: 8px 12px 8px 14px;
  margin: 1px 6px;
  border-radius: 8px;
  cursor: pointer;
  border-left: 2px solid transparent;
  transition: background 0.12s;
}

.xconv-item:hover {
  background: var(--color-border-light);
}

.xconv-item.active {
  background: var(--color-primary-light);
  border-left-color: var(--color-primary);
}

.xconv-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.xconv-item-title {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.xconv-item.active .xconv-item-title {
  color: var(--color-primary);
  font-weight: 500;
}

.xconv-input {
  flex: 1;
  min-width: 0;
  height: 24px;
  font: inherit;
  font-size: 13px;
  padding: 0 6px;
  border: 1px solid var(--color-primary);
  border-radius: 4px;
  outline: none;
}

.xconv-badge {
  flex-shrink: 0;
  font-size: 11px;
  color: var(--color-primary);
}

.xconv-del {
  flex-shrink: 0;
  width: 20px;
  height: 20px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  background: transparent;
  border-radius: 4px;
  color: var(--color-text-tertiary);
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.12s, color 0.12s;
}

.xconv-item:hover .xconv-del {
  opacity: 1;
}

.xconv-del:hover {
  color: var(--color-danger);
  background: #ffece8;
}

.xconv-meta {
  font-size: 11px;
  color: var(--color-text-tertiary);
  margin-top: 3px;
  padding-left: 0;
}
</style>
