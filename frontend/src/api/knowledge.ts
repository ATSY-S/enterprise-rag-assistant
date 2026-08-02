import http from './request'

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

export interface QueryResult {
  answer: string
  mode: string
  faithfulness: number | null
  retries: number
  chunks: QueryChunk[]
  warning: string | null
  query_time_ms: number
}

export interface QueryChunk {
  text: string
  source: string
  score: number
  from: string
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

/** 上传文档 */
export function uploadDocs(kbId: string, filePaths: string[]): Promise<{
  code: number
  data: { success: number; failed: number; errors: string[] }
}> {
  return http.post(`/api/kb/${kbId}/documents`, { file_paths: filePaths })
}

/** 删除文档 */
export function deleteDoc(kbId: string, docName: string): Promise<{ code: number; message: string }> {
  return http.delete(`/api/kb/${kbId}/documents/${encodeURIComponent(docName)}`)
}

/** 查询（带幻觉校验） */
export function queryKB(kbId: string, question: string, topK = 5): Promise<{ code: number; data: QueryResult }> {
  return http.post(`/api/kb/${kbId}/query`, { question, top_k: topK })
}

/** 简单查询 */
export function querySimple(kbId: string, question: string): Promise<{
  code: number
  data: { answer: string; mode: string; query_time_ms: number; status: string }
}> {
  return http.post(`/api/kb/${kbId}/query-simple`, { question })
}

/** 获取统计 */
export function getKBStats(kbId: string): Promise<{ code: number; data: KBStats }> {
  return http.get(`/api/kb/${kbId}/stats`)
}
