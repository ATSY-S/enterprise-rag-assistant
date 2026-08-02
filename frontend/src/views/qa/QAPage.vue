<script setup lang="ts">
import { ref, nextTick, computed } from 'vue'
import { queryKB, type QueryResult, type KBItem, getKBList } from '@/api/knowledge'
import { useAuthStore } from '@/stores/auth'
import EmptyState from '@/components/common/EmptyState.vue'

const auth = useAuthStore()

// ======== 知识库选择 ========
const kbs = ref<KBItem[]>([])
const selectedKB = ref('')
const loadingKBs = ref(false)

// ======== 对话状态 ========
type FeedbackType = 'up' | 'down' | null
interface ChatItem {
  id: string
  title: string            // 可编辑标题
  question: string
  answer: string
  faithfulness: number | null
  chunks: QueryResult['chunks']
  queryTimeMs: number
  timestamp: number
  feedback: { type: FeedbackType; reason?: string }  // 用户反馈
  contextFrom?: string     // 上一轮对话 ID（追问时标记）
}

const chats = ref<ChatItem[]>([])
const activeChat = ref<ChatItem | null>(null)
const question = ref('')
const asking = ref(false)
const inputRef = ref<any>(null)
const isFollowUp = computed(() => activeChat.value !== null)

// ======== 重命名 ========
const renamingId = ref<string | null>(null)
const renameValue = ref('')
const renameInputRef = ref<any>(null)

function startRenaming(chat: ChatItem) {
  renamingId.value = chat.id
  renameValue.value = chat.title
  nextTick(() => renameInputRef.value?.focus())
}

function confirmRename(chat: ChatItem) {
  const v = renameValue.value.trim()
  if (v) chat.title = v
  renamingId.value = null
}

function cancelRename() {
  renamingId.value = null
}

// ======== 反馈 ========
const feedbackReasons = [
  '答案不准确',
  '来源不相关',
  '信息不完整',
  '表述不清晰',
  '其他问题',
]

async function sendFeedback(chat: ChatItem, type: 'up' | 'down', reason?: string) {
  // 切换：同类型取消，不同类型替换
  if (chat.feedback.type === type && !reason) {
    chat.feedback = { type: null }
  } else {
    chat.feedback = { type, reason }
    // 持久化到后端
    try {
      const http = (await import('@/api/request')).default
      await http.post(`/api/kb/${selectedKB.value}/feedback`, {
        question: chat.question,
        feedback_type: type === 'up' ? 'thumbs_up' : 'thumbs_down',
        reason: reason || '',
      })
    } catch { /* 静默失败，不影响用户体验 */ }
  }
}

// ======== 初始化 ========
async function loadKBs() {
  loadingKBs.value = true
  try {
    const res = await getKBList()
    kbs.value = res.data || []
    if (kbs.value.length > 0) selectedKB.value = kbs.value[0].id
  } catch { /* ignore */ }
  loadingKBs.value = false
}
loadKBs()

// ======== 发送问题 ========
async function ask() {
  const q = question.value.trim()
  if (!q || !selectedKB.value || asking.value) return

  // 追问时把上一轮上下文拼到问题里
  let finalQuestion = q
  let contextFrom: string | undefined
  if (activeChat.value) {
    contextFrom = activeChat.value.id
    finalQuestion = [
      `上文问题：${activeChat.value.question}`,
      `上文答案：${activeChat.value.answer.substring(0, 300)}`,
      `追问：${q}`
    ].join('\n')
  }

  asking.value = true
  try {
    const res = await queryKB(selectedKB.value, finalQuestion, 5)
    const d = res.data
    const chat: ChatItem = {
      id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
      title: q,
      question: q,
      answer: d.answer,
      faithfulness: d.faithfulness,
      chunks: d.chunks,
      queryTimeMs: d.query_time_ms,
      timestamp: Date.now(),
      feedback: { type: null },
      contextFrom,
    }
    chats.value.unshift(chat)
    activeChat.value = chat
    question.value = ''
    // 追问后滚动到答案顶部
    nextTick(() => {
      const el = document.getElementById('answer-area')
      el?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  } catch { /* ignore */ }
  finally { asking.value = false }
}

function askNew() {
  activeChat.value = null
  question.value = ''
  nextTick(() => inputRef.value?.focus())
}

// ======== 操作 ========
function selectChat(chat: ChatItem) { activeChat.value = chat }

function deleteChat(id: string) {
  chats.value = chats.value.filter(c => c.id !== id)
  if (activeChat.value?.id === id) activeChat.value = chats.value[0] || null
}

function clearHistory() {
  chats.value = []
  activeChat.value = null
}

// ======== 快捷键 ========
function onKeydown(e: KeyboardEvent) {
  if (e.ctrlKey && e.key === 'k') { e.preventDefault(); inputRef.value?.focus(); return }
  if (e.ctrlKey && e.key === 'Enter') { e.preventDefault(); ask(); return }
  if (e.key === 'Escape') {
    if (renamingId.value) { cancelRename(); return }
    if (document.activeElement === inputRef.value?.input) {
      inputRef.value?.blur()
      return
    }
  }
}

// ======== 幻觉分数样式 ========
function faithClass(v: number | null): string {
  if (v === null) return ''
  return v >= 0.8 ? 'high' : v >= 0.6 ? 'medium' : 'low'
}

function faithLabel(v: number | null): string {
  if (v === null) return '无'
  return v >= 0.8 ? '高可信' : v >= 0.6 ? '基本可信' : '需核实'
}

// ======== 格式工具 ========
function formatTime(ts: number): string {
  const d = new Date(ts)
  const now = new Date()
  const diff = now.getTime() - d.getTime()
  if (diff < 60_000) return '刚刚'
  if (diff < 3600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86400_000) return `${Math.floor(diff / 3600_000)} 小时前`
  return d.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}
</script>

<template>
  <div @keydown="onKeydown">
    <!-- 面包屑 -->
    <div class="breadcrumb">
      <router-link to="/knowledge">首页</router-link>
      <span class="breadcrumb-sep">/</span>
      <span>智能问答</span>
    </div>

    <div style="display:flex;gap:20px;height:calc(100vh - 176px)">
      <!-- 左侧：对话历史 -->
      <div class="page-card" style="width:320px;flex-shrink:0;display:flex;flex-direction:column">
        <div class="page-card-header" style="flex-shrink:0">
          <span style="font-weight:600">对话历史</span>
          <div style="display:flex;gap:4px" v-if="chats.length">
            <el-button text size="small" @click="askNew">
              <el-icon><Plus /></el-icon>
            </el-button>
            <el-popconfirm
              title="确定清空全部对话？"
              confirm-button-text="清空"
              cancel-button-text="取消"
              @confirm="clearHistory"
            >
              <template #reference>
                <el-button text size="small" type="danger">清空</el-button>
              </template>
            </el-popconfirm>
          </div>
        </div>

        <div style="flex:1;overflow-y:auto">
          <div
            v-if="chats.length === 0"
            style="padding:40px 20px;text-align:center;color:var(--color-text-tertiary);font-size:13px"
          >
            暂无对话记录<br>输入问题开始提问
          </div>

          <div
            v-for="chat in chats" :key="chat.id"
            :style="{
              padding: '10px 14px', cursor: 'pointer', fontSize: '13px',
              borderBottom: '1px solid var(--color-border-light)',
              borderLeft: activeChat?.id === chat.id ? '3px solid var(--color-primary)' : '3px solid transparent',
              background: activeChat?.id === chat.id ? 'var(--color-primary-light)' : 'transparent',
            }"
            @click="selectChat(chat)"
          >
            <!-- 行1: 标题 + 操作 -->
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
              <!-- 重命名模式 -->
              <template v-if="renamingId === chat.id">
                <el-input
                  ref="renameInputRef"
                  v-model="renameValue"
                  size="small"
                  style="flex:1"
                  @keydown.enter.stop="confirmRename(chat)"
                  @keydown.esc.stop="cancelRename()"
                  @blur="confirmRename(chat)"
                  @click.stop
                />
              </template>
              <!-- 普通模式 -->
              <template v-else>
                <span
                  style="font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1"
                  :title="chat.title + '（双击重命名）'"
                  @dblclick.stop="startRenaming(chat)"
                >
                  {{ chat.title }}
                </span>

                <!-- 追问标记 -->
                <el-tooltip
                  v-if="chat.contextFrom"
                  content="追问（基于上一轮对话）"
                  placement="top"
                >
                  <span style="font-size:11px;color:var(--color-primary);flex-shrink:0">↩ 追问</span>
                </el-tooltip>

                <!-- 反馈图标 -->
                <span v-if="chat.feedback.type === 'up'" style="flex-shrink:0">👍</span>
                <span v-if="chat.feedback.type === 'down'" style="flex-shrink:0">👎</span>

                <el-button
                  text
                  size="small"
                  type="danger"
                  @click.stop="deleteChat(chat.id)"
                  style="flex-shrink:0;opacity:0.5"
                >
                  <el-icon><Delete /></el-icon>
                </el-button>
              </template>
            </div>

            <!-- 行2: 时间 -->
            <div style="color:var(--color-text-tertiary);margin-top:3px;font-size:11px;display:flex;gap:8px">
              <span>{{ formatTime(chat.timestamp) }}</span>
              <span v-if="chat.faithfulness !== null" :style="{
                color: chat.faithfulness >= 0.8 ? 'var(--color-success)' : chat.faithfulness >= 0.6 ? 'var(--color-warning)' : 'var(--color-danger)'
              }">
                可信度 {{ (chat.faithfulness * 100).toFixed(0) }}%
              </span>
            </div>
          </div>
        </div>
      </div>

      <!-- 右侧：问答详情 -->
      <div style="flex:1;display:flex;flex-direction:column;gap:16px">
        <!-- 知识库选择 + 输入 -->
        <div style="display:flex;gap:12px;align-items:center">
          <el-select v-model="selectedKB" placeholder="选择知识库" style="width:240px" size="large">
            <el-option v-for="kb in kbs" :key="kb.id" :label="kb.name" :value="kb.id" />
          </el-select>
          <span
            v-if="isFollowUp"
            style="font-size:12px;color:var(--color-text-tertiary)"
          >
            追问模式：新问题将结合上文上下文
          </span>
        </div>

        <div style="display:flex;gap:12px">
          <el-input
            ref="inputRef"
            v-model="question"
            placeholder="输入问题，Ctrl+K 聚焦，Ctrl+Enter 发送"
            size="large"
            clearable
            @keydown.enter.prevent="ask"
          />
          <el-button type="primary" size="large" :loading="asking" @click="ask">
            <el-icon><Promotion /></el-icon> 发送
          </el-button>
        </div>

        <!-- 答案区 -->
        <div v-if="activeChat" id="answer-area" class="page-card" style="flex:1;overflow-y:auto">
          <div class="page-card-body">
            <!-- 问题 -->
            <div style="margin-bottom:16px">
              <span style="font-size:12px;color:var(--color-text-tertiary)">📝 问题</span>
              <p style="font-size:15px;font-weight:500;margin-top:4px">{{ activeChat.question }}</p>
              <span
                v-if="activeChat.contextFrom"
                style="font-size:11px;color:var(--color-primary)"
              >↩ 此问题基于上一轮对话的追问</span>
            </div>

            <!-- 答案 -->
            <div style="margin-bottom:16px">
              <span style="font-size:12px;color:var(--color-text-tertiary)">🤖 答案</span>
              <div style="font-size:14px;line-height:1.8;margin-top:4px;white-space:pre-wrap">
                {{ activeChat.answer }}
              </div>
            </div>

            <!-- 幻觉分数 + 耗时 -->
            <div v-if="activeChat.faithfulness !== null" style="margin-bottom:16px">
              <div class="faithfulness-bar">
                <span>幻觉可信度:</span>
                <div class="bar-track">
                  <div
                    class="bar-fill"
                    :class="faithClass(activeChat.faithfulness)"
                    :style="{ width: `${(activeChat.faithfulness * 100).toFixed(0)}%` }"
                  />
                </div>
                <span style="font-weight:600">{{ (activeChat.faithfulness * 100).toFixed(0) }}%</span>
                <el-tag
                  :type="activeChat.faithfulness >= 0.8 ? 'success' : activeChat.faithfulness >= 0.6 ? 'warning' : 'danger'"
                  size="small"
                  style="margin-left:8px"
                >
                  {{ faithLabel(activeChat.faithfulness) }}
                </el-tag>
              </div>
              <div style="font-size:12px;color:var(--color-text-tertiary);margin-top:4px">
                查询耗时 {{ activeChat.queryTimeMs }}ms
              </div>
            </div>

            <!-- 反馈区 -->
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:16px;padding:10px 0;border-top:1px solid var(--color-border-light);border-bottom:1px solid var(--color-border-light)">
              <span style="font-size:12px;color:var(--color-text-tertiary)">答案评价:</span>

              <!-- 👍 -->
              <el-button
                :type="activeChat.feedback.type === 'up' ? 'primary' : 'default'"
                size="small"
                circle
                @click="sendFeedback(activeChat!, 'up')"
              >
                👍
              </el-button>

              <!-- 👎 + 原因下拉 -->
              <el-dropdown
                trigger="click"
                @command="(reason: string) => sendFeedback(activeChat!, 'down', reason)"
              >
                <el-button
                  :type="activeChat.feedback.type === 'down' ? 'danger' : 'default'"
                  size="small"
                  circle
                >
                  👎
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item
                      v-for="reason in feedbackReasons"
                      :key="reason"
                      :command="reason"
                    >
                      {{ reason }}
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>

              <span
                v-if="activeChat.feedback.type"
                style="font-size:12px;color:var(--color-text-tertiary)"
              >
                {{ activeChat.feedback.type === 'up' ? '感谢反馈！' : `已反馈: ${activeChat.feedback.reason}` }}
              </span>
            </div>

            <!-- 溯源引用 -->
            <div v-if="activeChat.chunks.length > 0">
              <span style="font-size:12px;color:var(--color-text-tertiary)">
                📎 原文溯源（{{ activeChat.chunks.length }} 条引用）
              </span>
              <el-collapse style="margin-top:8px">
                <el-collapse-item
                  v-for="(chunk, i) in activeChat.chunks"
                  :key="i"
                >
                  <template #title>
                    <div style="display:flex;align-items:center;gap:8px;font-size:13px">
                      <el-tag
                        size="small"
                        :type="chunk.from === 'graph' ? 'success' : chunk.from === 'bm25' ? 'warning' : 'info'"
                      >
                        {{ chunk.from || 'default' }}
                      </el-tag>
                      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
                        引用 {{ i + 1 }}: {{ chunk.text.substring(0, 50) }}...
                      </span>
                    </div>
                  </template>
                  <div style="font-size:13px;line-height:1.6;color:var(--color-text-secondary);padding:8px 0">
                    {{ chunk.text }}
                  </div>
                  <div style="font-size:12px;color:var(--color-text-tertiary);display:flex;gap:16px">
                    <span>来源: {{ chunk.source }}</span>
                    <span>相关性: {{ (chunk.score * 100).toFixed(0) }}%</span>
                    <span>检索: {{ chunk.from }}</span>
                  </div>
                </el-collapse-item>
              </el-collapse>
            </div>
          </div>
        </div>

        <!-- 空状态 -->
        <div v-else class="page-card" style="flex:1">
          <EmptyState
            icon="ChatDotSquare"
            title="开始提问"
            description="选择一个知识库，输入问题后按 Ctrl+Enter 发送"
          />
        </div>
      </div>
    </div>
  </div>
</template>
