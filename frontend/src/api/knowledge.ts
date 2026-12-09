import http from './request'
import { useAuthStore } from '@/stores/auth'

// ---------- 类型 ----------

export interface KBItem {
  id: string
  name: string
  description: string
  doc_count: number
  chunk_count: number
  query_count: number
  created_at: string
}

export interface KBDetail extends KBItem {
  working_dir: string
  llm_model: string
  embedding_model: string
  indexed_count: number
  chunk_size: number
  chunk_overlap: number
  updated_at: string
}

export interface DocItem {
  name: string
  size_kb: number
  modified: string
}

/**
 * 答案状态，对应后端 pipeline 的四条出口：
 *   ok                  → 校验通过
 *   low_confidence      → 重检索后仍低于阈值
 *   refusal_exhausted   → 重检索后仍无支撑内容（拒答）
 *   error               → 管道异常 / 无结果
 */
export type QueryStatus = 'ok' | 'low_confidence' | 'refusal_exhausted' | 'error'

/** 单次检索尝试（重检索轨迹） */
export interface QueryAttempt {
  attempt: number
  faithfulness: number | null
  is_refusal: boolean
  passed: boolean
  retrieval: {
    mode?: string
    top_k?: number
    graph_hits?: number
    bm25_hits?: number
    reranked?: boolean
  }
}

/** 单条断言的 NLI 判定 */
export interface ClaimVerdict {
  claim: string
  verdict: 'supported' | 'partial' | 'unsupported' | 'contradicted' | string
}

export interface QueryResult {
  answer: string
  mode: string
  faithfulness: number | null
  /** false 表示「不适用」（拒答/无可校验断言），此时 faithfulness 恒为 null */
  faithfulness_applicable?: boolean
  /** 本次是否请求了高精度重排 */
  high_precision?: boolean
  /** 实际是否走了重排（模型不可用会被降级） */
  reranked?: boolean
  reranker?: string
  rerank_ms?: number
  /** 非空表示想做重排但被跳过：not_allowed / load_failed / runtime_error */
  rerank_degrade?: string | null
  grounding_method?: string
  status: QueryStatus
  is_refusal: boolean
  refusal_reason?: string
  retries: number
  attempts: QueryAttempt[]
  chunks: QueryChunk[]
  claim_verdicts: ClaimVerdict[]
  hallucinations: { claim: string; reason: string; verdict: string }[]
  warning: string | null
  query_time_ms: number
  /**
   * 是否命中答案缓存。
   *
   * 命中时 `query_time_ms` 仍是**原始计算成本**（后端刻意不把它改成 2ms，
   * 否则耗时指标会因为缓存而假性变好）；本次实际花的时间在 `cache_served_ms`。
   * 界面上主数字用 served，原始成本放进 tooltip——两个数都不藏。
   */
  cached?: boolean
  /** 缓存条目年龄（毫秒）：用来告诉用户「这是多久前的答案」 */
  cache_age_ms?: number | null
  /** 本次实际耗时（命中时是毫秒级，未命中等于 query_time_ms） */
  cache_served_ms?: number | null
  /** 当初算这条答案花了多久 */
  cache_original_query_time_ms?: number | null
  /** 缓存有效期（秒），用于文案「N 分钟内已答过」 */
  cache_ttl_s?: number
  /** 未命中且没写缓存时的原因：status=low_confidence / refusal / ... */
  cache_reason?: string | null
}

export interface QueryChunk {
  text: string
  source: string
  /** null = 该通道不提供相似度（RRF 只排名次），不再兜底成 0 */
  score: number | null
  from: string
  /** 哪几路召回到这条：graph / bm25 / vector，双路命中是强信号 */
  matched_by?: string[]
}

export interface KBStats {
  query_count: number
  doc_count: number
  chunk_count: number
  created_at: string
  updated_at: string
  miss_rate: null
}

// ---------- API 函数 ----------

/** 列出知识库 */
export function getKBList(): Promise<{ code: number; data: KBItem[] }> {
  return http.get('/api/kb')
}

/** 获取知识库详情 */
export function getKBDetail(id: string): Promise<{ code: number; data: KBDetail }> {
  return http.get(`/api/kb/${id}`)
}

/** 创建知识库 */
export function createKB(params: {
  name: string
  description?: string
  chunk_size?: number
  chunk_overlap?: number
}): Promise<{ code: number; data: { id: string; name: string; status: string } }> {
  return http.post('/api/kb', params)
}

/** 删除知识库 */
export function deleteKB(id: string): Promise<{ code: number; message: string }> {
  return http.delete(`/api/kb/${id}`)
}

/** 列出文档 */
export function getDocList(kbId: string): Promise<{ code: number; data: DocItem[] }> {
  return http.get(`/api/kb/${kbId}/documents`)
}

/**
 * 上传文档（multipart，浏览器直接传文件）。
 *
 * 注：原实现上传的是 `file_paths`（服务端本地路径），浏览器选的文件根本没上服务器，
 * 上传必失败。页面已改用本函数走 `/api/kb/{id}/upload-file`。
 */
export function uploadDoc(
  kbId: string,
  file: File,
  onProgress?: (percent: number) => void,
): Promise<{ code: number; data: { filename: string; indexed: boolean; chunk_count?: number } }> {
  const form = new FormData()
  form.append('file', file)
  return http.post(`/api/kb/${kbId}/upload-file`, form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 180000,
    onUploadProgress: (e) => {
      if (onProgress && e.total) onProgress(Math.round((e.loaded / e.total) * 100))
    },
  })
}

/** 删除文档 */
export function deleteDoc(kbId: string, docName: string): Promise<{ code: number; message: string }> {
  return http.delete(`/api/kb/${kbId}/documents/${encodeURIComponent(docName)}`)
}

/** 查询（带幻觉校验） */
export function queryKB(
  kbId: string,
  question: string,
  topK = 5,
  highPrecision = false,
  signal?: AbortSignal,
): Promise<{ code: number; data: QueryResult }> {
  return http.post(
    `/api/kb/${kbId}/query`,
    {
      question,
      top_k: topK,
      high_precision: highPrecision,
    },
    { signal },
  )
}

export interface RerankWarmup {
  allowed: boolean
  ready: boolean
  reranker?: string
  load_ms?: number
  reason?: string | null
  detail?: string
}

/**
 * 预热重排模型。
 *
 * 加载 bge-reranker-base 约 10 秒。把这 10 秒挪到「用户还在打字」的时候，
 * 而不是让第一次高精度提问静默等待 15 秒。
 */
export function warmupRerank(): Promise<{ code: number; data: RerankWarmup }> {
  return http.post('/api/rerank/warmup', {})
}

/** 简单查询 */
export function querySimple(kbId: string, question: string): Promise<{
  code: number
  data: { answer: string; mode: string; query_time_ms: number; status: string }
}> {
  return http.post(`/api/kb/${kbId}/query-simple`, { question })
}

// ---------- 流式查询（SSE over fetch）----------

/** 服务端推送的一个阶段状态 */
export interface StreamStep {
  key: string
  title: string
  status: 'pending' | 'running' | 'success' | 'error' | 'skipped'
  detail?: string
  elapsedMs?: number
}

/**
 * 答案事件：比 final 更早把「可读内容」交出去。
 *
 * draft    —— 生成完成即到，答案是**未校验**的。前端应立刻渲染正文，
 *              可信度位置显示「校验中」，不要把正文压着等校验。
 * verified —— 校验完成再到，只更新结论性元素（可信度/拒答/逐句判定）。
 *
 * 为什么分两次：生成到校验之间有约 800ms 空窗，那段时间正文早就写完了。
 */
export interface AnswerEvent {
  kind: 'draft' | 'verified'
  attempt: number
  elapsedMs?: number
  /** 命中缓存：正文立刻就是最终版，且不该再演一遍打字机 */
  cached?: boolean
  cache_age_ms?: number
  /** draft */
  answer?: string
  chunks?: QueryChunk[]
  chars?: number
  cites?: number
  /** verified */
  faithfulness?: number | null
  faithfulness_applicable?: boolean
  passed?: boolean
  is_refusal?: boolean
  refusal_reason?: string
  hallucinations?: { claim: string; reason: string; verdict: string }[]
  verdicts?: ClaimVerdict[]
  method?: string
}

export class QueryStreamError extends Error {
  status: number
  constructor(message: string, status = 0) {
    super(message)
    this.name = 'QueryStreamError'
    this.status = status
  }
}

/**
 * 流式查询。
 *
 * 为什么不用原生 EventSource：
 *   EventSource 只能 GET，且不能带自定义 Header——而本项目的鉴权是
 *   `Authorization: Bearer`，走 EventSource 就等于把 token 塞进 URL，
 *   既会进日志、也会被反代记录。这里用 fetch + ReadableStream 手工解析 SSE，
 *   代价是几十行解析代码，换的是「和 REST 完全一样的鉴权路径」。
 *
 * 事件协议（与后端 /api/kb/{id}/query/stream 对齐）：
 *   event: step   → 阶段进度，转发给 onStep（缓存命中时只有一个 key=cache 的 step）
 *   event: answer → 答案先到（kind=draft 未校验）／校验结论后补（kind=verified），转发给 onAnswer
 *   event: final  → 最终结果，返回给调用方
 *   event: error  → 服务端异常，抛错
 */
export async function queryKBStream(
  kbId: string,
  question: string,
  opts: {
    topK?: number
    highPrecision?: boolean
    /** 默认 true；传 false 强制走完整链路（量真实耗时用） */
    useCache?: boolean
    signal?: AbortSignal
    onStep?: (step: StreamStep) => void
    /** 答案事件：draft 到达即可开始渲染，verified 到达再补可信度 */
    onAnswer?: (ev: AnswerEvent) => void
  } = {},
): Promise<QueryResult> {
  const {
    topK = 5,
    highPrecision = false,
    useCache = true,
    signal,
    onStep,
    onAnswer,
  } = opts
  const auth = useAuthStore()

  const res = await fetch(`/api/kb/${kbId}/query/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(auth.token ? { Authorization: `Bearer ${auth.token}` } : {}),
    },
    body: JSON.stringify({
      question,
      top_k: topK,
      high_precision: highPrecision,
      use_cache: useCache,
    }),
    signal,
  })

  if (!res.ok) {
    let detail = `查询失败（HTTP ${res.status}）`
    try {
      const body = await res.json()
      if (body?.detail) detail = String(body.detail)
    } catch { /* 非 JSON 响应，用默认文案 */ }
    throw new QueryStreamError(detail, res.status)
  }
  if (!res.body) throw new QueryStreamError('当前浏览器不支持流式响应')

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let final: QueryResult | null = null

  const handle = (rawEvent: string): void => {
    // 一行一个字段：event: xxx / data: {...}；以 : 开头的是心跳注释，直接忽略
    let event = 'message'
    let data = ''
    for (const line of rawEvent.split('\n')) {
      if (line.startsWith(':')) continue
      if (line.startsWith('event:')) event = line.slice(6).trim()
      else if (line.startsWith('data:')) data += line.slice(5).trim()
    }
    if (!data) return

    const payload = JSON.parse(data)
    if (event === 'step') onStep?.(payload as StreamStep)
    else if (event === 'answer') onAnswer?.(payload as AnswerEvent)
    else if (event === 'final') final = payload.data as QueryResult
    else if (event === 'error') {
      throw new QueryStreamError(payload.message || '服务端处理失败')
    }
  }

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    let sep = buffer.indexOf('\n\n')
    while (sep >= 0) {
      const chunk = buffer.slice(0, sep)
      buffer = buffer.slice(sep + 2)
      // 空块（心跳之间的连续换行）不用处理
      if (chunk.trim()) handle(chunk)
      sep = buffer.indexOf('\n\n')
    }
  }

  if (!final) {
    // 流结束了却没有 final：连接被中途掐断，不能假装成功返回空答案
    throw new QueryStreamError('连接中断，未收到完整结果')
  }
  return final
}

/** 获取统计 */
export function getKBStats(kbId: string): Promise<{ code: number; data: KBStats }> {
  return http.get(`/api/kb/${kbId}/stats`)
}
