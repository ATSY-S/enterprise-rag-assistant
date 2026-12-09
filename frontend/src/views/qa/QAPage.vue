<script setup lang="ts">
import { ref, nextTick, computed, watch, onUnmounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  queryKBStream,
  uploadDoc,
  warmupRerank,
  QueryStreamError,
  type QueryResult,
  type QueryAttempt,
  type QueryStatus,
  type StreamStep,
  type AnswerEvent,
  type KBItem,
  getKBList,
} from '@/api/knowledge'
import { useAuthStore } from '@/stores/auth'
import router from '@/router'
import EmptyState from '@/components/common/EmptyState.vue'
import XBubble from '@/components/x/XBubble.vue'
import XBubbleList from '@/components/x/XBubbleList.vue'
import XSender from '@/components/x/XSender.vue'
import XConversations from '@/components/x/XConversations.vue'
import XThoughtChain from '@/components/x/XThoughtChain.vue'
import type { ConversationItem, ThoughtStep } from '@/components/x/types'
import { paintAnswer } from '@/utils/markdown'
import { formatGroundingMethod, formatMs, groundingMethodHint } from '@/utils/format'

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
  /** 后端四态：ok / low_confidence / refusal_exhausted / error */
  status: QueryStatus
  isRefusal: boolean
  refusalReason: string
  groundingMethod: string
  retries: number
  attempts: QueryAttempt[]
  claimVerdicts: QueryResult['claim_verdicts']
  hallucinations: QueryResult['hallucinations']
  warning: string | null
  chunks: QueryResult['chunks']
  queryTimeMs: number
  /**
   * 这条答案是缓存复用的。
   *
   * 为什么单独存而不是只看 queryTimeMs：后端刻意让 query_time_ms 保持
   * 「原始计算成本」（否则缓存会让耗时指标假性变好），所以拿它当
   * 「这次等了多久」会读出 1.5s——用户实际只等了 3ms。两个数分开存，
   * 界面主数字用 served，原始成本进 tooltip。
   */
  cached: boolean
  cacheAgeMs: number | null
  cacheServedMs: number | null
  cacheOriginalMs: number | null
  cacheTtlS: number
  /** 本次是否开了高精度重排 / 实际有没有走成（可能被降级） */
  highPrecision: boolean
  reranked: boolean
  rerankMs: number
  rerankDegrade: string | null
  timestamp: number
  feedback: { type: FeedbackType; reason?: string }  // 用户反馈
  contextFrom?: string     // 上一轮对话 ID（追问时标记）
  /** 服务端推送的阶段进度（检索 → 重排 → 生成 → 校验） */
  steps: ThoughtStep[]
  /** 打字机已揭示的字符数；等于 answer.length 表示渲染完成 */
  revealed: number
  /**
   * 正文已到达但校验还没回来。
   * 这期间可信度位置必须显示「校验中」而不是「未校验」——
   * 后者会被读成「这答案没通过校验」，语义完全不同。
   */
  verifying: boolean
}

const chats = ref<ChatItem[]>([])
const activeChat = ref<ChatItem | null>(null)
const question = ref('')
const asking = ref(false)
const senderRef = ref<InstanceType<typeof XSender> | null>(null)
const listRef = ref<InstanceType<typeof XBubbleList> | null>(null)
const isFollowUp = computed(() => activeChat.value !== null)

// 中断当前查询（Sender 的「停止」按钮）
let abortCtrl: AbortController | null = null

// ======== 高精度模式（交叉编码器重排） ========
// 为什么是「用户显式开关」而不是默认开：
//   重排让排序准得多（MRR 0.676→0.944），但在无 GPU 的机器上单次要 +3~5 秒。
//   把它设为默认，用户只会觉得「这系统很卡」；做成开关，
//   用户能自己选「快」还是「准」——代价必须可见、可选（ADR-013 / ADR-025）。
const HP_STORAGE_KEY = 'rag.highPrecision'
const highPrecision = ref(localStorage.getItem(HP_STORAGE_KEY) === '1')
watch(highPrecision, (v) => {
  localStorage.setItem(HP_STORAGE_KEY, v ? '1' : '0')
  if (v) warmUp()
})

// 模型加载要 ~10 秒：打开开关就预热，别让第一题替他等
type WarmState = 'idle' | 'loading' | 'ready' | 'failed' | 'disabled'
const warmState = ref<WarmState>('idle')
const warmLoadMs = ref(0)
const warmDetail = ref('')

async function warmUp() {
  if (warmState.value === 'loading' || warmState.value === 'ready') return
  warmState.value = 'loading'
  try {
    const r = await warmupRerank()
    const d = r.data
    if (!d.allowed) {
      warmState.value = 'disabled'
      warmDetail.value = d.detail || '本部署未启用重排模型'
    } else if (d.ready) {
      warmState.value = 'ready'
      warmLoadMs.value = d.load_ms || 0
    } else {
      warmState.value = 'failed'
      warmDetail.value = d.reason === 'load_failed'
        ? '重排模型加载失败（离线环境或内存不足）'
        : (d.reason || '重排模型不可用')
    }
  } catch {
    warmState.value = 'failed'
    warmDetail.value = '预热请求失败，查询时会再试一次'
  }
}
if (highPrecision.value) warmUp()

const warmText = computed(() => {
  if (!highPrecision.value) return ''
  if (warmState.value === 'loading') return '正在加载重排模型（首次约 10 秒）…'
  if (warmState.value === 'ready') {
    // 0ms 说明模型早就在内存里（进程内单例），不该让用户误读成「没加载」
    return warmLoadMs.value >= 100
      ? `重排模型已就绪（加载 ${(warmLoadMs.value / 1000).toFixed(1)}s）`
      : '重排模型已就绪（进程内已缓存）'
  }
  if (warmState.value === 'disabled') return warmDetail.value
  if (warmState.value === 'failed') return `${warmDetail.value}，查询将退回融合排序`
  return ''
})

// 重排期间要有可见进度，否则用户会以为卡死并重复点击
const askingSeconds = ref(0)
let askingTimer: number | null = null
function startAskingTimer() {
  stopAskingTimer()
  askingSeconds.value = 0
  askingTimer = window.setInterval(() => { askingSeconds.value += 1 }, 1000)
}
function stopAskingTimer() {
  if (askingTimer !== null) { window.clearInterval(askingTimer); askingTimer = null }
}
onUnmounted(() => {
  stopAskingTimer()
  if (typeTimer !== null) window.clearInterval(typeTimer)
})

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

// ======== 附件：粘贴或选择文件后加入当前知识库 ========
const uploading = ref(false)

async function handleFiles(files: File[]) {
  if (!selectedKB.value) {
    ElMessage.warning('请先选择知识库，附件会上传到所选知识库')
    return
  }
  for (const f of files) {
    uploading.value = true
    try {
      const r = await uploadDoc(selectedKB.value, f)
      const n = r.data?.chunk_count
      ElMessage.success(
        `${f.name} 已加入知识库${n ? `（${n} 个片段）` : ''}，现在可以直接提问`,
      )
    } catch {
      ElMessage.error(`${f.name} 上传失败：文件类型不支持或索引失败`)
    } finally {
      uploading.value = false
    }
  }
}

// ======== 发送问题 ========
/** 示例问题：全部取自演示语料中确实有答案的段落，
 *  点一下就能看到完整链路（检索 → 生成 → 逐句校验 → 引用）。
 *  不用外链图片做装饰——部署在免费平台上，任何外部资源都是一个新的故障点。 */
const sampleQuestions = [
  '2024 年度营业收入是多少？同比增长多少？',
  '公司在全国设有哪几个分支机构？',
  '星图知识库平台的核心能力有哪些？',
  '技术人员占员工总数的比例是多少？',
]

async function useSample(q: string) {
  if (!selectedKB.value) {
    ElMessage.warning('请先在右上角选择知识库')
    return
  }
  question.value = q
  await nextTick()
  await ask()
}

/** 合并一个服务端阶段事件：同 key 原位更新，新阶段追加 */
function upsertStep(item: ChatItem, s: StreamStep) {
  const next: ThoughtStep = {
    key: s.key,
    title: s.title,
    status: s.status,
    detail: s.detail,
    elapsedMs: s.elapsedMs,
  }
  const i = item.steps.findIndex((x) => x.key === s.key)
  if (i >= 0) item.steps[i] = next
  else item.steps.push(next)
  // 用户可能已经上滑看历史，这里只滚「本来就在底部」的情况
  listRef.value?.notifyNewContent()
}

// ======== 本地打字机 ========
//
// 服务端不推 token（答案要先过校验才能给用户看），所以「流式」的观感
// 由前端补齐：final 到达后按固定节奏揭示字符。
// 为什么不做逐 token 直出：那会让用户先读到一段可能被判为幻觉的文字，
// 再被「可信度 40%」打脸——先给字后给判定，是刻意反过来的。
let typeTimer: number | null = null
let typeFinish: (() => void) | null = null

function typeAnswer(item: ChatItem): Promise<void> {
  const text = item.answer || ''
  // 先清掉可能还在跑的上一轮：重检索修订答案时会出现「旧计时器仍在改 revealed」
  if (typeTimer !== null) {
    window.clearInterval(typeTimer)
    typeTimer = null
    typeFinish = null
  }
  item.revealed = 0
  if (!text) return Promise.resolve()

  // 约 40 帧走完：短答案不会一闪而过，长答案也不会让人等
  const stride = Math.max(1, Math.ceil(text.length / 40))
  return new Promise<void>((resolve) => {
    const done = () => {
      if (typeTimer !== null) {
        window.clearInterval(typeTimer)
        typeTimer = null
      }
      typeFinish = null
      resolve()
    }
    typeFinish = () => {
      item.revealed = text.length
      done()
    }
    typeTimer = window.setInterval(() => {
      item.revealed = Math.min(text.length, item.revealed + stride)
      if (item.revealed >= text.length) done()
      else listRef.value?.notifyNewContent()
    }, 18)
  })
}

function isTyping(c: ChatItem): boolean {
  return c.answer.length > c.revealed
}

/**
 * 答案事件处理。
 *
 * draft 到达就开始打字——这是本次改造的全部意义：正文在 ~760ms 就写完了，
 * 没有理由让用户等校验（累计 ~1570ms）才看到第一个字。
 *
 * verified 到达只改结论（可信度/拒答/逐句判定），绝不改正文：
 * 文字突然消失比「可信度偏低」更让人怀疑系统坏了。
 */
function handleAnswer(item: ChatItem, ev: AnswerEvent) {
  if (ev.kind === 'draft') {
    const next = ev.answer ?? ''
    // 第 2 轮重检索给出了不同答案：旧文字已不成立，要重置打字机重画
    const revised = item.answer !== '' && item.answer !== next
    item.answer = next
    item.chunks = ev.chunks ?? []
    item.cached = Boolean(ev.cached)
    if (item.cached) item.cacheAgeMs = ev.cache_age_ms ?? null
    // 缓存命中时校验结论早就有了，「校验中」闪一下反而让人以为刚刚才算完
    item.verifying = !item.cached
    if (revised) {
      item.revealed = 0
      item.warning = '上一版答案未被资料完全支撑，已按新检索结果重写'
    }

    if (!next) return

    // 缓存命中的答案没有「正在生成」这回事：再演 700ms 打字机，
    // 等于用动画冒充计算——而这正是缓存要消掉的东西。
    if (item.cached) {
      if (typeTimer !== null) {
        window.clearInterval(typeTimer)
        typeTimer = null
        typeFinish = null
      }
      item.revealed = next.length
      return
    }

    if (revised || item.revealed === 0) {
      // 不 await：这里只是启动打字机，流程要继续等 verified/final
      void typeAnswer(item)
    }
    return
  }

  // verified
  item.verifying = false
  item.faithfulness = ev.faithfulness ?? null
  item.isRefusal = Boolean(ev.is_refusal)
  item.refusalReason = ev.refusal_reason ?? ''
  item.groundingMethod = ev.method ?? ''
  item.claimVerdicts = (ev.verdicts ?? []) as ChatItem['claimVerdicts']
  item.hallucinations = (ev.hallucinations ?? []) as ChatItem['hallucinations']
}

// ======== 答案正文：Markdown + 可点击引用角标 ========
//
// 不用 v-html：角标要能点击定位，v-html 之后拿不到节点也没法绑事件。
// 打字机每帧都会改写内容，所以渲染跟着 revealed 走——每帧重新 parse 一次
// （500 字以内 ~1ms，40 帧总共几十毫秒，比做增量 diff 划算得多）。
const answerRef = ref<HTMLElement | null>(null)

function paintNow() {
  const c = activeChat.value
  if (!c || !c.answer) return
  const src = isTyping(c) ? c.answer.slice(0, c.revealed) : c.answer
  // maxRef 用已到的片段数：LLM 偶尔编号超出范围，那些角标要标成悬空而不是假装能点
  paintAnswer(answerRef.value, src, c.chunks.length)
}

watch(
  () => [activeChat.value?.id, activeChat.value?.answer, activeChat.value?.revealed, activeChat.value?.chunks.length] as const,
  async () => {
    await nextTick()
    paintNow()
  },
  { flush: 'post', immediate: true },
)

// ======== 引用面板与角标联动 ========
const openPanels = ref<string[]>([])
const expandedSrc = ref<Set<string>>(new Set())

// 换对话要把面板状态清掉：否则从「已展开引用」切到新对话，
// 面板会自带展开态，看起来像自动帮用户点了一下
watch(
  () => activeChat.value?.id,
  () => {
    openPanels.value = []
    expandedSrc.value = new Set()
  },
)

/** 点 [n] → 展开引用面板 → 滚动到第 n 条 → 高亮闪一下 */
async function onAnswerClick(e: MouseEvent) {
  const el = (e.target as HTMLElement)?.closest?.('.cite-ref') as HTMLElement | null
  if (!el || el.classList.contains('is-dangling')) return
  const c = activeChat.value
  const n = Number(el.dataset.ref)
  if (!c || !Number.isFinite(n) || n < 1 || n > c.chunks.length) return

  if (!openPanels.value.includes('src')) {
    openPanels.value = [...openPanels.value, 'src']
  }
  await nextTick()
  const target = document.getElementById(`src-${c.id}-${n - 1}`)
  if (!target) return
  target.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  // 动画靠先移除再强制回流，否则连续点同一角标第二次不会重放
  target.classList.remove('is-flash')
  void target.offsetWidth
  target.classList.add('is-flash')
  window.setTimeout(() => target.classList.remove('is-flash'), 1600)
}

/** 角标键盘可达：tab 到角标按回车等同于点击 */
function onAnswerKey(e: KeyboardEvent) {
  if (e.key !== 'Enter' && e.key !== ' ') return
  const el = e.target as HTMLElement
  if (!el.classList?.contains('cite-ref')) return
  e.preventDefault()
  onAnswerClick({ target: el } as unknown as MouseEvent)
}

/** 引用条数摘要：不展开也能看出「5 条里 3 条是双路命中」 */
function sourceSummary(chunks: QueryResult['chunks']): string {
  if (!chunks.length) return ''
  const cnt: Record<string, number> = {}
  for (const c of chunks) {
    for (const k of matchedList(c)) cnt[k] = (cnt[k] ?? 0) + 1
  }
  const zh: Record<string, string> = { graph: '图谱', bm25: '关键词', vector: '向量', both: '双路' }
  const parts = Object.entries(cnt)
    .sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `${zh[k] || k} ${v}`)
  return parts.join(' / ')
}

function srcKey(i: number): string {
  return `${activeChat.value?.id ?? ''}-${i}`
}

function toggleSrcText(i: number) {
  const key = srcKey(i)
  const next = new Set(expandedSrc.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedSrc.value = next
}

function markRunningStepsStopped(item: ChatItem) {
  for (const s of item.steps) {
    if (s.status === 'running' || s.status === 'pending') {
      s.status = 'error'
      s.detail = '已取消'
    }
  }
}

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
  startAskingTimer()
  abortCtrl = new AbortController()
  const hp = highPrecision.value

  // 先把问题发出去：用户要立刻看到自己这句话进了对话，而不是等 3 秒后才出现
  const draft: ChatItem = {
    id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
    title: q,
    question: q,
    answer: '',
    faithfulness: null,
    status: 'ok',
    isRefusal: false,
    refusalReason: '',
    groundingMethod: '',
    retries: 0,
    attempts: [],
    claimVerdicts: [],
    hallucinations: [],
    warning: null,
    chunks: [],
    queryTimeMs: 0,
    cached: false,
    cacheAgeMs: null,
    cacheServedMs: null,
    cacheOriginalMs: null,
    cacheTtlS: 0,
    highPrecision: hp,
    reranked: false,
    rerankMs: 0,
    rerankDegrade: null,
    timestamp: Date.now(),
    feedback: { type: null },
    contextFrom,
    steps: [],
    revealed: 0,
    verifying: false,
  }
  question.value = ''

  // 立刻进会话列表：进行中的这一条也要在左边看得见
  chats.value.unshift(draft)
  // 取回响应式代理——之后所有修改都必须打在代理上，改原始对象视图不会更新
  const item = chats.value[0]
  activeChat.value = item
  await nextTick()
  listRef.value?.notifyNewContent(true)

  try {
    const d = await queryKBStream(selectedKB.value, finalQuestion, {
      topK: 5,
      highPrecision: hp,
      signal: abortCtrl.signal,
      onStep: (s) => upsertStep(item, s),
      onAnswer: (ev) => handleAnswer(item, ev),
    })
    // 正文可能已经由 draft 事件揭示过了。内容一致就不要再打一遍——
    // 重打会让已经读完的文字闪一下重置，比没有动画更糟。
    const alreadyShown = item.answer === d.answer
    Object.assign(item, {
      answer: d.answer,
      faithfulness: d.faithfulness,
      status: d.status,
      isRefusal: Boolean(d.is_refusal),
      refusalReason: d.refusal_reason || '',
      groundingMethod: d.grounding_method || '',
      retries: d.retries ?? 0,
      attempts: d.attempts ?? [],
      claimVerdicts: d.claim_verdicts ?? [],
      hallucinations: d.hallucinations ?? [],
      warning: d.warning ?? null,
      chunks: d.chunks ?? [],
      queryTimeMs: d.query_time_ms,
      cached: Boolean(d.cached),
      cacheAgeMs: d.cache_age_ms ?? null,
      cacheServedMs: d.cache_served_ms ?? null,
      cacheOriginalMs: d.cache_original_query_time_ms ?? null,
      cacheTtlS: d.cache_ttl_s ?? 0,
      reranked: Boolean(d.reranked),
      rerankMs: d.rerank_ms ?? 0,
      rerankDegrade: d.rerank_degrade ?? null,
      verifying: false,
    } satisfies Partial<ChatItem>)
    if (alreadyShown) {
      // 打字机可能还在跑，让它自然收尾；已经停下的直接补齐
      if (!isTyping(item)) item.revealed = d.answer.length
    } else if (item.cached) {
      // 缓存答案不演打字机（同 handleAnswer 的理由）
      item.revealed = d.answer.length
    } else {
      await typeAnswer(item)
    }
  } catch (e: any) {
    const aborted =
      e?.name === 'AbortError' || e?.name === 'CanceledError' || e?.code === 'ERR_CANCELED'

    if (aborted) {
      // 用户主动停止：保留提问与已完成的步骤，明确说明「已停止」，不要假装成功
      Object.assign(item, {
        status: 'error' as QueryStatus,
        warning: '生成已停止（你点击了停止按钮）',
      })
      markRunningStepsStopped(item)
      ElMessage.info('已停止本次生成')
    } else if (e instanceof QueryStreamError && e.status === 401) {
      auth.logout()
      ElMessage.warning('登录已过期，请重新登录')
      router.replace({ path: '/login', query: { redirect: '/qa' } })
    } else {
      Object.assign(item, {
        status: 'error' as QueryStatus,
        warning:
          e instanceof QueryStreamError && e.message
            ? `查询失败：${e.message}`
            : '查询请求失败，请检查后端服务或稍后重试',
      })
      markRunningStepsStopped(item)
    }
  } finally {
    asking.value = false
    stopAskingTimer()
    abortCtrl = null
    await nextTick()
    listRef.value?.notifyNewContent()
  }
}

function stopAsk() {
  // 已经进入打字阶段：流早已结束，abort 不起作用，直接把剩余字符补齐
  if (typeFinish) {
    typeFinish()
    return
  }
  abortCtrl?.abort()
}

function askNew() {
  activeChat.value = null
  question.value = ''
  nextTick(() => senderRef.value?.focus())
}

// ======== 会话列表 ========
const convItems = computed<ConversationItem[]>(() =>
  chats.value.map((c) => ({
    id: c.id,
    title: c.title,
    timestamp: c.timestamp,
    followUp: Boolean(c.contextFrom),
    meta: [
      asking.value && activeChat.value?.id === c.id ? '生成中…' : stateLabel(c),
      showScore(c) ? `${(c.faithfulness! * 100).toFixed(0)}%` : '',
      c.cached ? '缓存' : '',
      c.retries > 0 ? `重检索 ${c.retries} 次` : '',
    ].filter(Boolean).join(' · '),
  })),
)

function selectChatById(id: string) {
  const c = chats.value.find((x) => x.id === id)
  if (c) {
    activeChat.value = c
    nextTick(() => listRef.value?.scrollToBottom(false))
  }
}

function renameChat(id: string, title: string) {
  const c = chats.value.find((x) => x.id === id)
  if (c) c.title = title
}

async function removeChat(id: string) {
  try {
    await ElMessageBox.confirm('删除这条对话记录？', '删除对话', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  chats.value = chats.value.filter((c) => c.id !== id)
  if (activeChat.value?.id === id) activeChat.value = chats.value[0] || null
}

// ======== 快捷键 ========
function onKeydown(e: KeyboardEvent) {
  if (e.ctrlKey && e.key === 'k') { e.preventDefault(); senderRef.value?.focus(); return }
  if (e.ctrlKey && e.key === 'Enter') { e.preventDefault(); ask(); return }
}

// ======== 答案状态：四态而不是单一「可信度百分比」========
//
// 旧实现只有一个 faithfulness 数字，于是「资料里没有」这种正确行为
// 会被渲染成红色「可信度 0%」——看起来像系统在胡说八道，实际是它诚实地拒答了。
// 0 支撑 ≠ 100% 幻觉，两者必须分开表达（ADR-020）。
type AnswerState = 'reliable' | 'medium' | 'partial' | 'low' | 'refusal' | 'error'

const STATE_META: Record<AnswerState, { type: 'success' | 'warning' | 'info' | 'danger'; color: string; barClass: string }> = {
  reliable: { type: 'success', color: 'var(--color-success)', barClass: 'high' },
  medium:   { type: 'warning', color: 'var(--color-warning)', barClass: 'medium' },
  partial:  { type: 'warning', color: 'var(--color-warning)', barClass: 'medium' },
  low:      { type: 'warning', color: 'var(--color-warning)', barClass: 'medium' },
  refusal:  { type: 'info',    color: 'var(--color-text-tertiary)', barClass: '' },
  error:    { type: 'info',    color: 'var(--color-text-tertiary)', barClass: '' },
}

function answerStateOf(c: {
  status: QueryStatus
  isRefusal: boolean
  faithfulness: number | null
  claimVerdicts?: { verdict: string }[]
}): AnswerState {
  if (c.isRefusal || c.status === 'refusal_exhausted') return 'refusal'
  if (c.status === 'error') return 'error'

  const vs = c.claimVerdicts ?? []
  const grounded = vs.filter((v) => v.verdict === 'supported' || v.verdict === 'partial').length
  const ungrounded = vs.filter((v) => v.verdict === 'unsupported' || v.verdict === 'contradicted').length
  // 「有依据 + 有推测」是澄清式回答（例如问 2025、它说没有 2025 但给了 2024），
  // 用一个 0.5 的分数字表达不出来，单独成态
  if (grounded > 0 && ungrounded > 0) return 'partial'

  if (c.status === 'low_confidence') return 'low'
  const v = c.faithfulness
  if (v === null) return 'medium'
  return v >= 0.8 ? 'reliable' : 'medium'
}

function stateLabel(c: {
  status: QueryStatus
  isRefusal: boolean
  faithfulness: number | null
  claimVerdicts?: { verdict: string }[]
  warning?: string | null
}): string {
  const s = answerStateOf(c)
  if (s === 'refusal') return '知识库未覆盖'
  if (s === 'error') return c.warning?.includes('已停止') ? '已停止' : '查询异常'
  if (s === 'partial') return '部分覆盖'
  if (s === 'low') return '低可信'
  if (s === 'reliable') return '高可信'
  return c.faithfulness === null ? '未校验' : '基本可信'
}

function stateMeta(c: {
  status: QueryStatus
  isRefusal: boolean
  faithfulness: number | null
  claimVerdicts?: { verdict: string }[]
}) {
  return STATE_META[answerStateOf(c)]
}

/** 只有需要展示可信度时才给百分比（拒答 / 异常不显示 0%） */
function showScore(c: {
  status: QueryStatus
  isRefusal: boolean
  faithfulness: number | null
  claimVerdicts?: { verdict: string }[]
}): boolean {
  const s = answerStateOf(c)
  return s !== 'refusal' && s !== 'error' && c.faithfulness !== null
}

/** 气泡是否用中性底色（拒答是在诚实作答，不该看起来像报错） */
function isMuted(c: ChatItem): boolean {
  const s = answerStateOf(c)
  return s === 'refusal' || s === 'error'
}

/** 重检索轨迹：第几次、走哪条通道、命中多少、是否通过 */
function attemptText(a: QueryAttempt): string {
  const r = a.retrieval || {}
  const parts = [
    `第 ${a.attempt} 次`,
    r.mode ? `通道 ${r.mode}` : '',
    r.top_k ? `top_k ${r.top_k}` : '',
    r.graph_hits !== undefined ? `图谱 ${r.graph_hits}` : '',
    r.bm25_hits !== undefined ? `BM25 ${r.bm25_hits}` : '',
    r.reranked ? '已重排' : '',
  ].filter(Boolean)
  const faith = a.faithfulness === null ? '未校验' : `可信度 ${(a.faithfulness * 100).toFixed(0)}%`
  return `${parts.join(' · ')} → ${a.is_refusal ? '无支撑' : faith}${a.passed ? ' ✓' : ''}`
}

/** 引用片段命中了哪几路（替代已废弃的假相似度分数） */
function matchedList(chunk: { matched_by?: string[]; from?: string }): string[] {
  const list = chunk.matched_by && chunk.matched_by.length
    ? chunk.matched_by
    : chunk.from ? [chunk.from] : []
  return list
}

function matchedText(chunk: { matched_by?: string[]; from?: string }): string {
  const zh: Record<string, string> = { graph: '图谱', bm25: '关键词', vector: '向量', both: '双路' }
  const list = matchedList(chunk)
  if (!list.length) return '未知'
  return list.map((x) => zh[x] || x).join(' + ')
}

/** 双路命中是更强的信号，用 success 强调 */
function hitType(chunk: { matched_by?: string[]; from?: string }): 'success' | 'warning' | 'info' {
  const n = new Set(matchedList(chunk)).size
  if (n >= 2) return 'success'
  const only = matchedList(chunk)[0]
  return only === 'graph' ? 'warning' : 'info'
}

/**
 * 来源展示。
 * 老数据里图谱通道把「通道名」写进了 source 字段，前端照着显示就是一行 "graph"——
 * 用户看不出内容出自哪份文档。这里把这类值挡掉，宁可写「未标注来源」。
 */
function sourceLabel(chunk: { source?: string; matched_by?: string[]; from?: string }): string {
  const s = (chunk.source ?? '').trim()
  if (s && !['graph', 'bm25', 'vector', 'both'].includes(s)) return s
  return matchedList(chunk).includes('graph')
    ? '图谱关联片段（未标注文档）'
    : '未知来源'
}

/**
 * 引用条目上的分数。
 * 后端给的是 RRF 归一化后的**相对**融合分（第 1 名恒为 1.00），
 * 不是余弦相似度。旧文案写「相似度 100%」是双重误导，改成 RRF。
 */
function scoreText(score: number | null | undefined): string {
  if (score === null || score === undefined) return ''
  return `RRF ${score.toFixed(2)}`
}

/**
 * 重排状态文案。
 * 关键原则：不能因为用户「勾了高精度」就默认它生效了——
 * 模型装不下 / 加载失败时后端会静默降级，界面必须把降级说出来。
 */
function rerankNote(c: ChatItem): string | null {
  if (c.reranked) return `已重排 +${c.rerankMs}ms`
  if (!c.highPrecision) return null
  if (c.rerankDegrade === 'not_allowed') return '本机不允许加载重排模型，已退回融合排序'
  if (c.rerankDegrade?.startsWith('load_failed')) return '重排模型加载失败，已退回融合排序'
  if (c.rerankDegrade?.startsWith('runtime_error')) return '重排执行出错，已退回融合排序'
  return '已请求高精度，但重排未生效'
}

/**
 * 这次实际等了多久。
 *
 * 缓存命中时不能用 queryTimeMs：那是**当初**算这条答案花的 1.5 秒，
 * 而用户这一秒只等了 3ms。两个数分开摆，谁都不糊弄。
 */
function servedText(c: ChatItem): string {
  if (c.cached) {
    const ms = c.cacheServedMs ?? 0
    // 命中是亚毫秒级的，写「查询 0ms」看起来像坏了：给个上界更接近事实
    return ms < 5 ? '查询 <5ms' : `查询 ${ms}ms`
  }
  return `查询 ${c.queryTimeMs}ms`
}

/** 缓存命中标签的细节：多久前的答案、原始成本、失效条件 */
function cacheTip(c: ChatItem): string {
  const ttlMin = Math.max(1, Math.round((c.cacheTtlS || 7200) / 60))
  const age = formatMs(c.cacheAgeMs ?? 0)
  const orig = formatMs(c.cacheOriginalMs ?? c.queryTimeMs)
  return (
    `相同问题在 ${ttlMin} 分钟内已回答过，直接复用已校验结果：`
    + `答案生成于 ${age} 前，原始耗时 ${orig}。知识库内容变更后自动失效。`
  )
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
  <div class="qa-page" @keydown="onKeydown">
    <!-- 左：会话列表 -->
    <aside class="qa-side">
      <XConversations
        :items="convItems"
        :active-id="activeChat?.id ?? null"
        :create-disabled="!selectedKB"
        @create="askNew"
        @select="selectChatById"
        @rename="renameChat"
        @remove="removeChat"
      />
    </aside>

    <!-- 右：对话区 -->
    <main class="qa-main">
      <!-- 工具条：知识库 + 高精度 -->
      <div class="qa-toolbar">
        <el-select
          v-model="selectedKB"
          placeholder="选择知识库"
          style="width:260px"
          :loading="loadingKBs"
        >
          <el-option v-for="kb in kbs" :key="kb.id" :label="kb.name" :value="kb.id" />
        </el-select>

        <!-- 高精度重排：默认关；开着的时候明确告诉用户会慢，而不是让他在莫名其妙中等待 -->
        <el-tooltip
          placement="bottom"
          content="交叉编码器重排：排序更准（MRR 0.68→0.94），但无 GPU 时单次多 3~5 秒"
        >
          <div class="precision-toggle">
            <el-switch v-model="highPrecision" size="small" />
            <span :style="{ color: highPrecision ? 'var(--color-primary)' : 'var(--color-text-tertiary)' }">
              高精度重排
            </span>
          </div>
        </el-tooltip>

        <span v-if="isFollowUp" class="qa-followup-tag">追问模式</span>

        <span v-if="warmText" class="qa-warm" :class="{ warn: warmState === 'failed' || warmState === 'disabled' }">
          <el-icon v-if="warmState === 'loading'" class="is-loading"><Loading /></el-icon>
          <el-icon v-else><InfoFilled /></el-icon>
          {{ warmText }}
        </span>
      </div>

      <!-- 对话流 -->
      <XBubbleList ref="listRef">
        <template v-if="activeChat">
          <!-- 用户这一轮的问题 -->
          <XBubble role="user">
            <span class="qa-question">{{ activeChat.question }}</span>
            <template v-if="activeChat.contextFrom" #footer>
              <span class="qa-followup-note">↩ 基于上一轮对话的追问</span>
            </template>
          </XBubble>

          <!-- 系统答案 -->
          <XBubble
            role="assistant"
            name="知识库助手"
            :class="{ 'with-chain': activeChat.steps.length > 0 }"
            :typing="isTyping(activeChat)"
            :muted="!asking && !isTyping(activeChat) && isMuted(activeChat)"
          >
            <!-- 思考链：进行中展开，完成后收成一行摘要（可点开回看每一步耗时） -->
            <XThoughtChain
              v-if="activeChat.steps.length"
              :steps="activeChat.steps"
              :running="asking || isTyping(activeChat)"
            />

            <!-- 还没有任何阶段事件时才显示这行：有思考链就不再重复一遍 -->
            <div v-if="asking && !activeChat.steps.length && !activeChat.answer" class="qa-thinking">
              <span>正在检索、重排与校验{{ highPrecision ? '（高精度，预计 3~6 秒）' : '' }}…</span>
              <span class="qa-thinking-timer">{{ askingSeconds }}s</span>
            </div>

            <!-- 答案正文：已通过校验，逐字揭示（Markdown 渲染 + 引用角标可点） -->
            <template v-if="activeChat.answer">
              <div
                ref="answerRef"
                class="qa-answer markdown-body"
                @click="onAnswerClick"
                @keydown="onAnswerKey"
              />

              <!-- 结论性元素等打字机走完再出现：先给字，再给判定 -->
              <template v-if="!isTyping(activeChat)">

              <!-- 拒答 / 异常：说明为什么不给答案 -->
              <div
                v-if="answerStateOf(activeChat) === 'refusal' || answerStateOf(activeChat) === 'error'"
                class="state-note"
                style="margin-top:12px;margin-bottom:0"
              >
                <el-icon><InfoFilled /></el-icon>
                <div>
                  <div style="font-weight:500;margin-bottom:2px">
                    {{
                      answerStateOf(activeChat) === 'refusal'
                        ? '知识库中没有可支撑该问题的内容'
                        : (activeChat.warning?.includes('已停止') ? '已停止生成' : '本次查询未产生结果')
                    }}
                  </div>
                  <div style="font-size:12px;opacity:0.85">
                    {{
                      answerStateOf(activeChat) === 'refusal'
                        ? (activeChat.retries > 0
                            ? `已自动重检索 ${activeChat.retries} 次仍未找到依据，因此不编造答案。建议补充相关文档或换一种问法。`
                            : '未找到相关依据，因此不编造答案。建议补充相关文档或换一种问法。')
                        : (activeChat.warning || '检索或生成环节异常，请稍后重试。')
                    }}
                  </div>
                </div>
              </div>

              <!-- 可信度条 -->
              <div v-else class="qa-score">
                <span class="qa-score-label">答案可信度</span>
                <div class="bar-track">
                  <div
                    class="bar-fill"
                    :class="stateMeta(activeChat).barClass"
                    :style="{ width: `${((activeChat.faithfulness ?? 0) * 100).toFixed(0)}%` }"
                  />
                </div>
                <!-- 校验中 / 已出分 / 不适用（拒答、无可校验断言）三态要分清：
                     「校验中」写成「未校验」会被读成「没通过」，语义完全反了 -->
                <span v-if="activeChat.verifying" class="qa-score-num muted">校验中…</span>
                <span
                  v-else-if="activeChat.faithfulness !== null"
                  class="qa-score-num"
                  :style="{ color: stateMeta(activeChat).color }"
                >{{ (activeChat.faithfulness * 100).toFixed(0) }}%</span>
                <span v-else class="qa-score-num muted">未校验</span>
                <!-- 拒答用空心描边：它是「诚实地说没有」，不能和低可信（实心橙，警告）长得一样 -->
                <el-tag
                  :type="activeChat.verifying ? 'info' : stateMeta(activeChat).type"
                  size="small"
                  :effect="answerStateOf(activeChat) === 'refusal' || answerStateOf(activeChat) === 'error' ? 'plain' : 'light'"
                >
                  {{ activeChat.verifying ? '校验中' : stateLabel(activeChat) }}
                </el-tag>
              </div>

              <!-- 重检索轨迹：让「重试」这件事可被看见，而不是烂在日志里 -->
              <el-collapse v-if="activeChat.attempts.length > 1" class="qa-collapse">
                <el-collapse-item :title="`检索轨迹（${activeChat.attempts.length} 次尝试）`" name="trace">
                  <div
                    v-for="a in activeChat.attempts"
                    :key="a.attempt"
                    class="attempt-row"
                    :class="{ passed: a.passed }"
                  >
                    {{ attemptText(a) }}
                  </div>
                </el-collapse-item>
              </el-collapse>

              <!-- 未获支撑的断言：把「哪句话没依据」摆出来，而不是只给一个总分 -->
              <el-collapse v-if="activeChat.hallucinations.length" class="qa-collapse">
                <el-collapse-item
                  :title="`未获支撑的断言（${activeChat.hallucinations.length} 条）`"
                  name="hall"
                >
                  <div v-for="(h, hi) in activeChat.hallucinations" :key="hi" class="attempt-row">
                    <span
                      :style="{ color: h.verdict === 'contradicted' ? 'var(--color-danger)' : 'var(--color-warning)', fontWeight: 600 }"
                    >
                      {{ h.verdict === 'contradicted' ? '与原文矛盾' : '无依据' }}
                    </span>
                    <span style="margin-left:8px">{{ h.claim }}</span>
                    <div v-if="h.reason" style="opacity:.7;margin-top:2px">{{ h.reason }}</div>
                  </div>
                </el-collapse-item>
              </el-collapse>

              <!-- 引用来源：不展开也能看到分布，展开后每条默认截断 3 行 -->
              <el-collapse v-if="activeChat.chunks.length" v-model="openPanels" class="qa-sources">
                <el-collapse-item name="src">
                  <template #title>
                    <span class="qa-sources-title">
                      引用来源
                      <span class="qa-sources-count">{{ activeChat.chunks.length }} 条</span>
                      <span class="qa-sources-dist">{{ sourceSummary(activeChat.chunks) }}</span>
                    </span>
                  </template>
                  <div
                    v-for="(chunk, i) in activeChat.chunks"
                    :key="i"
                    class="qa-source-item"
                    :id="`src-${activeChat.id}-${i}`"
                  >
                    <div class="qa-source-head">
                      <span class="qa-source-idx">{{ i + 1 }}</span>
                      <el-tag size="small" :type="hitType(chunk)">{{ matchedText(chunk) }}</el-tag>
                      <span class="qa-source-file">{{ sourceLabel(chunk) }}</span>
                      <span
                        v-if="chunk.score !== null && chunk.score !== undefined"
                        class="qa-source-score"
                        :title="'倒数排名融合（RRF）归一化后的相对分数，不是余弦相似度；第 1 名恒为 1.00'"
                      >{{ scoreText(chunk.score) }}</span>
                    </div>
                    <div
                      class="qa-source-text"
                      :class="{ 'is-clamped': !expandedSrc.has(srcKey(i)) }"
                    >{{ chunk.text }}</div>
                    <button
                      v-if="chunk.text && chunk.text.length > 90"
                      type="button"
                      class="qa-source-toggle"
                      @click="toggleSrcText(i)"
                    >
                      {{ expandedSrc.has(srcKey(i)) ? '收起' : '展开全文' }}
                    </button>
                  </div>
                </el-collapse-item>
              </el-collapse>

              <!-- 反馈：放在气泡内右下，不跟着元信息换行 -->
              <div class="qa-actions">
                <span v-if="activeChat.feedback.type" class="qa-fb-done">
                  {{ activeChat.feedback.type === 'up' ? '已记录：有帮助' : `已记录：${activeChat.feedback.reason}` }}
                </span>
                <button
                  class="qa-fb-btn"
                  :class="{ on: activeChat.feedback.type === 'up' }"
                  type="button"
                  title="答案有帮助"
                  @click="sendFeedback(activeChat!, 'up')"
                >👍</button>
                <el-dropdown
                  trigger="click"
                  @command="(reason: string) => sendFeedback(activeChat!, 'down', reason)"
                >
                  <button
                    class="qa-fb-btn"
                    :class="{ on: activeChat.feedback.type === 'down' }"
                    type="button"
                    title="答案有问题"
                  >👎</button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item v-for="reason in feedbackReasons" :key="reason" :command="reason">
                        {{ reason }}
                      </el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </div>
              </template>
            </template>

            <!-- 气泡脚注：只放元信息，避免和反馈抢位置 -->
            <template #footer>
              <template v-if="activeChat.answer && !isTyping(activeChat)">
                <span>{{ servedText(activeChat) }}</span>
                <!-- 缓存命中要明说：用户看到 3ms 会怀疑是不是没真跑，
                     不说清楚反而像在偷偷省事。原始成本放 tooltip，不藏。 -->
                <span
                  v-if="activeChat.cached"
                  class="qa-cache-tag"
                  :title="cacheTip(activeChat)"
                >缓存命中</span>
                <span
                  v-if="activeChat.groundingMethod"
                  :title="groundingMethodHint(activeChat.groundingMethod)"
                >校验 {{ formatGroundingMethod(activeChat.groundingMethod) }}</span>
                <span v-if="activeChat.retries > 0">重检索 {{ activeChat.retries }} 次</span>
                <span
                  v-if="rerankNote(activeChat)"
                  :style="{ color: activeChat.reranked ? 'var(--color-success)' : 'var(--color-warning)' }"
                >{{ rerankNote(activeChat) }}</span>
              </template>
            </template>
          </XBubble>
        </template>

        <!-- 空态：给能点的示例问题，而不是一片空白 -->
        <EmptyState
          v-else
          :icon="kbs.length === 0 ? 'FolderOpened' : 'ChatDotSquare'"
          :title="kbs.length === 0 ? '还没有可用的知识库' : '开始提问'"
          :description="
            kbs.length === 0
              ? '先建一个知识库并上传资料，问答只会基于知识库里的内容作答'
              : '选择知识库后输入问题，答案会标注引用片段与可信度'
          "
        >
          <template #action>
            <!-- 没有知识库时，示例问题点了也没用，所以只给一条真正能走的路 -->
            <el-button v-if="kbs.length === 0" type="primary" @click="router.push('/knowledge')">
              <el-icon><Plus /></el-icon> 去创建知识库
            </el-button>
          </template>
          <div v-if="kbs.length > 0" class="sample-block">
            <div class="sample-title">可以试试这几个问题</div>
            <div class="sample-chips">
              <button
                v-for="q in sampleQuestions"
                :key="q"
                class="sample-chip"
                @click="useSample(q)"
              >
                {{ q }}
              </button>
            </div>
            <div class="sample-hint">
              知识库没有的内容会明确拒答，而不是编造
            </div>
          </div>
        </EmptyState>
      </XBubbleList>

      <!-- 输入区 -->
      <div class="qa-composer">
        <XSender
          ref="senderRef"
          v-model="question"
          :loading="asking"
          :disabled="!selectedKB || uploading"
          :placeholder="uploading ? '正在上传附件并建立索引…' : '输入问题，Ctrl+Enter 发送，也可直接粘贴文档'"
          @submit="ask"
          @stop="stopAsk"
          @paste-file="handleFiles"
        />
        <div class="qa-composer-hint">
          <span v-if="isFollowUp">追问将结合上文；</span>
          <span>回车换行 · Ctrl+Enter 发送 · Ctrl+K 聚焦输入框</span>
        </div>
      </div>
    </main>
  </div>
</template>

<style scoped>
.qa-page {
  display: flex;
  gap: 16px;
  height: calc(100vh - 160px);
  min-height: 480px;
}

.qa-side {
  width: 280px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: #fff;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  padding: 14px 6px;
}

.qa-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.qa-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.qa-followup-tag {
  font-size: 12px;
  color: var(--color-primary);
  background: var(--color-primary-light);
  padding: 2px 8px;
  border-radius: 4px;
}

/* 缓存命中：用一个「已验证过」的绿色小签，与「查询 3ms」一起把话说全 */
.qa-cache-tag {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--color-success-bg);
  border: 1px solid var(--color-success-border);
  color: var(--color-success);
  font-size: 11px;
  line-height: 16px;
  cursor: help;
}

.qa-warm {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--color-text-secondary);
  background: #f7f8fa;
  border: 1px solid var(--color-border-light);
  border-radius: 6px;
  padding: 4px 10px;
}

.qa-warm.warn {
  color: var(--color-warning);
  background: #fff9ec;
  border-color: #ffe9b3;
}

.qa-question {
  white-space: pre-wrap;
}

.qa-followup-note {
  color: rgba(255, 255, 255, 0.8);
  font-size: 11px;
}

.qa-thinking {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--color-text-secondary);
  font-size: 13px;
}

.qa-thinking-timer {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: var(--color-text-tertiary);
}

.qa-answer {
  word-break: break-word;
}

/* ===== Markdown 正文排版 =====
   气泡宽度有限，所以一切按「紧凑但不拥挤」：段落间 8px，列表缩进 20px，
   标题字号只比正文大一级——答案里出现 h1 是模型在抢视觉层级，不该由它决定。

   ⚠️ 这里所有子元素选择器都必须套 :deep()。
   正文是 paintAnswer() 用 innerHTML 生成的，节点上没有 data-v-xxx；
   直接写 `.markdown-body p` 会被编译成 `.markdown-body[data-v] p`，
   而 p 没有 data-v → 样式静默失效。实测表现：角标 margin 全丢，
   三个连写的引用糊成 "134"，看上去像正文里的数字。 */
.markdown-body {
  font-size: 14px;
  line-height: 1.75;
  color: var(--color-text-primary);
}
.markdown-body :deep(> :first-child) { margin-top: 0; }
.markdown-body :deep(> :last-child) { margin-bottom: 0; }
.markdown-body :deep(p) { margin: 0 0 8px; }
.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  margin: 16px 0 8px;
  font-weight: 600;
  line-height: 1.4;
}
.markdown-body :deep(h1) { font-size: 17px; }
.markdown-body :deep(h2) { font-size: 16px; }
.markdown-body :deep(h3),
.markdown-body :deep(h4) { font-size: 14.5px; }
.markdown-body :deep(ul),
.markdown-body :deep(ol) { margin: 0 0 8px; padding-left: 20px; }
.markdown-body :deep(li) { margin: 2px 0; }
.markdown-body :deep(li > p) { margin: 0; }
.markdown-body :deep(strong) { font-weight: 600; }
.markdown-body :deep(blockquote) {
  margin: 8px 0;
  padding: 2px 0 2px 10px;
  border-left: 3px solid var(--color-border);
  color: var(--color-text-secondary);
}
.markdown-body :deep(code) {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--color-bg);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
}
.markdown-body :deep(pre) {
  margin: 8px 0;
  padding: 10px 12px;
  border-radius: 6px;
  background: var(--color-bg);
  overflow-x: auto;
}
.markdown-body :deep(pre code) { padding: 0; background: none; font-size: 12.5px; }
.markdown-body :deep(table) {
  display: block;
  width: max-content;
  max-width: 100%;
  margin: 8px 0;
  border-collapse: collapse;
  font-size: 13px;
  overflow-x: auto;
}
.markdown-body :deep(th),
.markdown-body :deep(td) {
  padding: 6px 10px;
  border: 1px solid var(--color-border-light);
  text-align: left;
}
.markdown-body :deep(th) { background: var(--color-bg); font-weight: 600; }
.markdown-body :deep(hr) { margin: 12px 0; border: none; border-top: 1px solid var(--color-border-light); }
.markdown-body :deep(a) {
  color: var(--color-primary);
  text-decoration: none;
  border-bottom: 1px solid transparent;
}
.markdown-body :deep(a:hover) { border-bottom-color: currentColor; }
.markdown-body :deep(img) { max-width: 100%; border-radius: 6px; }

/* 连续角标 + 紧随标点整组不拆行：中文可在任意字符间断行，
   不 nowrap 会出现「[1] 留在上行、[3][4]。被甩到下行」的错位 */
.markdown-body :deep(.cite-group) {
  white-space: nowrap;
}

/* 引用角标：默认只是上标小数字，hover 才显示可点性——正文里撒满按钮会抢戏 */
.markdown-body :deep(.cite-ref) {
  display: inline-block;
  min-width: 16px;
  padding: 0 4px;
  /* 模型经常连写 [1][3][4]，实测 1px 的边距会让三个角标糊成 "134"，
     读起来像正文里的数字。两侧各留 3px + 胶囊底色才能分辨 */
  margin: 0 3px;
  border-radius: 8px;
  background: var(--color-primary-light);
  color: var(--color-primary);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 16px;
  text-align: center;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
  vertical-align: 2px;
}
.markdown-body :deep(.cite-ref:hover) { background: var(--color-primary); color: #fff; }
.markdown-body :deep(.cite-ref:focus-visible) { outline: 2px solid var(--color-primary); outline-offset: 1px; }
/* 编号超出片段数：模型自己编的，弱化且不可点，鼠标别显示成可点击 */
.markdown-body :deep(.cite-ref.is-dangling) {
  background: var(--color-bg);
  color: var(--color-text-tertiary);
  cursor: default;
  text-decoration: line-through;
}

/* 带思考链的气泡给个下限宽度：步骤是逐条来的，否则前两秒气泡会被挤成一条竖条，
   等后面的步骤进来再突然撑开，看起来像抖动。
   注意不能写 min(520px, 100%)：percentage 会按父容器的收缩宽度解析，
   而父容器正是被这里撑出来的——两者互为因果，实测算出来还是 116px。 */
.qa-page :deep(.xbubble.assistant.with-chain .xb-body) {
  min-width: 520px;
}

@media (max-width: 900px) {
  .qa-page :deep(.xbubble.assistant.with-chain .xb-body) {
    min-width: 0;
  }
}

.qa-score {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 14px;
  font-size: 12px;
  color: var(--color-text-secondary);
  flex-wrap: wrap;
}

.qa-score-label {
  flex-shrink: 0;
}

.qa-score .bar-track {
  width: 160px;
  max-width: 40vw;
  height: 6px;
  background: var(--color-border-light);
  border-radius: 3px;
  overflow: hidden;
}

.qa-score .bar-fill {
  height: 100%;
  border-radius: 3px;
  transition: width 0.4s ease;
}

.qa-score .bar-fill.high { background: var(--color-success); }
.qa-score .bar-fill.medium { background: var(--color-warning); }

.qa-score-num {
  font-weight: 600;
}

.qa-score-num.muted {
  font-weight: 400;
  color: var(--color-text-tertiary);
}

.qa-collapse,
.qa-sources {
  margin-top: 10px;
  border: none;
}

.qa-collapse :deep(.el-collapse-item__header),
.qa-sources :deep(.el-collapse-item__header) {
  font-size: 13px;
  height: 36px;
  line-height: 36px;
  border-bottom: 1px solid var(--color-border-light);
  background: transparent;
}

.qa-collapse :deep(.el-collapse-item__wrap),
.qa-sources :deep(.el-collapse-item__wrap) {
  border-bottom: none;
  background: transparent;
}

.qa-source-item {
  padding: 10px 0;
  border-bottom: 1px dashed var(--color-border-light);
}

.qa-source-item:last-child {
  border-bottom: none;
}

.qa-source-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--color-text-tertiary);
  margin-bottom: 6px;
}

.qa-source-idx {
  width: 18px;
  height: 18px;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  background: var(--color-primary-light);
  color: var(--color-primary);
  border-radius: 4px;
}

.qa-source-file {
  color: var(--color-text-secondary);
}

.qa-source-text {
  font-size: 13px;
  line-height: 1.7;
  color: var(--color-text-secondary);
  white-space: pre-wrap;
}

/* 默认 3 行截断：展开面板时先看「有哪些来源」，而不是被 5 段长文淹没。
   实测踩坑：-webkit-line-clamp 和 white-space: pre-wrap 同时开是无效的
   （实测 5 条片段把面板撑到 1789px），所以用 max-height 硬裁。
   3 行 = 13px × 1.7 × 3 ≈ 66px。 */
.qa-source-text.is-clamped {
  max-height: 66px;
  overflow: hidden;
}

.qa-source-toggle {
  margin-top: 4px;
  padding: 0;
  border: none;
  background: none;
  color: var(--color-primary);
  font-size: 12px;
  cursor: pointer;
}
.qa-source-toggle:hover { text-decoration: underline; }

/* 面板标题里的分布摘要 */
.qa-sources-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.qa-sources-count {
  color: var(--color-text-tertiary);
  font-size: 12px;
}
.qa-sources-dist {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--color-bg);
  color: var(--color-text-tertiary);
  font-size: 11px;
  line-height: 18px;
}

/* 点角标定位过来时闪一下，否则滚过去了也不知道看哪条 */
.qa-source-item.is-flash {
  animation: src-flash 1.6s ease-out;
  border-radius: 6px;
}
@keyframes src-flash {
  0%   { background: var(--color-primary-light); box-shadow: inset 3px 0 0 var(--color-primary); }
  60%  { background: var(--color-primary-light); box-shadow: inset 3px 0 0 var(--color-primary); }
  100% { background: transparent; box-shadow: inset 3px 0 0 transparent; }
}

.qa-feedback {
  display: none;
}

/* 反馈行：气泡内右下角，与引用折叠同处一列 */
.qa-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--color-border-light);
}

.qa-fb-btn {
  width: 28px;
  height: 28px;
  border: none;
  background: transparent;
  border-radius: 6px;
  cursor: pointer;
  font-size: 13px;
  opacity: 0.45;
  transition: opacity 0.12s, background 0.12s;
}

.qa-fb-btn:hover {
  opacity: 1;
  background: var(--color-border-light);
}

.qa-fb-btn.on {
  opacity: 1;
  background: var(--color-primary-light);
}

.qa-fb-done {
  font-size: 11px;
  color: var(--color-text-tertiary);
  margin-right: 4px;
}

.qa-composer {
  flex-shrink: 0;
}

.qa-composer-hint {
  font-size: 11px;
  color: var(--color-text-tertiary);
  margin-top: 6px;
  padding-left: 2px;
}

/* 窄屏：侧栏先收起，避免把输入区挤到看不见 */
@media (max-width: 900px) {
  .qa-side {
    display: none;
  }
  .qa-page {
    height: calc(100vh - 140px);
  }
}
</style>
