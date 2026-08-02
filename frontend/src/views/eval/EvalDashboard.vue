<script setup lang="ts">
import { ref, onMounted, onUnmounted, nextTick, computed } from 'vue'
import { ElMessage } from 'element-plus'
import * as echarts from 'echarts/core'
import { PieChart } from 'echarts/charts'
import { TitleComponent, TooltipComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { getKBList, type KBItem } from '@/api/knowledge'
import { formatDateTime, formatMs } from '@/utils/format'
import EmptyState from '@/components/common/EmptyState.vue'

echarts.use([PieChart, TitleComponent, TooltipComponent, LegendComponent, CanvasRenderer])

// ======== 知识库列表 ========
const kbs = ref<KBItem[]>([])
const selectedKB = ref('')
onMounted(async () => {
  try { const r = await getKBList(); kbs.value = r.data || []; if (kbs.value.length) selectedKB.value = kbs.value[0].id }
  catch { /* */ }
})

// ======== 评测状态 ========
const reports = ref<any[]>([])
const reportDetail = ref<any | null>(null)
const detailVisible = ref(false)
const evalRunning = ref(false)
let abortController: AbortController | null = null

// ======== 评测题管理 ========
const questionsVisible = ref(false)
const questions = ref<any[]>([])
const questionForm = ref({ question: '', expected_answer: '', category: 'factual', difficulty: 'easy' })
const addingQuestion = ref(false)

async function loadQuestions() {
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get('/api/eval/questions')
    questions.value = res.data || []
  } catch { /* */ }
}

async function addQuestion() {
  const q = questionForm.value
  if (!q.question || !q.expected_answer) { ElMessage.warning('请填写题目和参考答案'); return }
  addingQuestion.value = true
  try {
    const http = (await import('@/api/request')).default
    await http.post('/api/eval/questions', q)
    ElMessage.success('评测题已添加')
    questionForm.value = { question: '', expected_answer: '', category: 'factual', difficulty: 'easy' }
    loadQuestions()
  } catch { /* */ }
  finally { addingQuestion.value = false }
}

async function deleteQuestion(qid: string) {
  try {
    const http = (await import('@/api/request')).default
    await http.delete(`/api/eval/questions/${qid}`)
    ElMessage.success('已删除')
    loadQuestions()
  } catch { /* */ }
}

async function openQuestionsDialog() {
  questionsVisible.value = true
  loadQuestions()
}

// ======== 指标卡片 ========
const metrics = ref([
  { label: '题目总数', value: 0, key: 'total_questions' },
  { label: '通过率', value: '--', key: 'pass_rate_pct' },
  { label: '平均可信度', value: '--', key: 'avg_faithfulness' },
  { label: '平均查询耗时', value: '--', key: 'avg_query_time_ms' },
])
const comparison = ref<any>(null)

// ======== 失败原因标签映射 ========
type FailReason = 'faithfulness' | 'relevancy' | 'precision' | 'recall' | 'error'
const failReasonLabels: Record<FailReason, string> = {
  faithfulness: '可信度不足',
  relevancy: '相关性低',
  precision: '检索精度低',
  recall: '检索召回低',
  error: '系统异常',
}
const failReasonColors: Record<FailReason, string> = {
  faithfulness: '#F54A45',
  relevancy: '#FF8F1F',
  precision: '#3370FF',
  recall: '#8F959E',
  error: '#000000',
}

function getFailReasons(result: any): FailReason[] {
  const reasons: FailReason[] = []
  if (!result.passed) {
    const m = result.metrics || {}
    if (m.faithfulness < 0.6) reasons.push('faithfulness')
    if (m.relevancy < 0.2) reasons.push('relevancy')
    if (m.precision < 0.01) reasons.push('precision')
    if (m.recall < 0.02) reasons.push('recall')
  }
  if (result.answer?.startsWith('[ERROR]')) reasons.push('error')
  return reasons.length ? reasons : ['faithfulness'] // 默认归为可信度不足
}

// ======== 评测执行 ========
async function runEval() {
  if (!selectedKB.value) { ElMessage.warning('请先选择知识库'); return }
  evalRunning.value = true
  abortController = new AbortController()

  try {
    const http = (await import('@/api/request')).default
    const res = await http.post('/api/eval/run', {
      experiment_name: `experiment_${Date.now()}`,
      kb_id: selectedKB.value,
    }, {
      signal: abortController.signal,
      timeout: 600_000, // 10 分钟超时（5道题每道约2分钟）
    })
    if (res.data) {
      reports.value.unshift({
        name: res.data.experiment_name,
        created_at: res.data.created_at,
        summary: res.data.summary,
        kb_id: res.data.config?.kb_id,
      })
      updateMetrics(res.data)
      ElMessage.success('评测完成')
    }
  } catch (e: any) {
    if (e?.name === 'AbortError' || e?.code === 'ERR_CANCELED') {
      ElMessage.warning('评测已取消')
    }
  }
  finally {
    evalRunning.value = false
    abortController = null
  }
}

function cancelEval() {
  if (abortController) {
    abortController.abort()
    ElMessage.info('正在取消评测...')
  }
}

function updateMetrics(data: any) {
  const s = data.summary || {}
  metrics.value = [
    { label: '题目总数', value: s.total_questions || 0, key: 'total_questions' },
    { label: '通过率', value: `${((s.pass_rate || 0) * 100).toFixed(1)}%`, key: 'pass_rate_pct' },
    { label: '平均可信度', value: s.avg_faithfulness?.toFixed(2) || '--', key: 'avg_faithfulness' },
    { label: '平均查询耗时', value: formatMs(s.avg_query_time_ms || 0), key: 'avg_query_time_ms' },
  ]
  comparison.value = data.comparison || null
}

// ======== 加载历史报告 ========
async function loadReports() {
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get('/api/eval/reports')
    reports.value = (res.data || []).map((r: any) => ({
      ...r,
      _createdAtLabel: formatDateTime(r.created_at),
    }))
  } catch { /* */ }
}
loadReports()

// ======== 报告详情弹窗 ========
async function openDetail(reportName: string) {
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get(`/api/eval/reports/${encodeURIComponent(reportName)}`)
    reportDetail.value = res.data
    detailVisible.value = true
    updateMetrics(res.data)
    nextTick(() => renderPieChart(res.data))
  } catch { /* */ }
}

// ======== 失败分布饼图 ========
const pieContainer = ref<HTMLDivElement | null>(null)
let pieInstance: echarts.ECharts | null = null

function renderPieChart(data: any) {
  if (!pieContainer.value) return
  if (pieInstance) pieInstance.dispose()

  const results = data.results || []
  const failedResults = results.filter((r: any) => !r.passed)
  if (failedResults.length === 0) return

  // 统计失败原因分布
  const reasonCount: Record<string, number> = {}
  for (const r of failedResults) {
    const reasons = getFailReasons(r)
    reasons.forEach(reason => {
      reasonCount[reason] = (reasonCount[reason] || 0) + 1
    })
  }

  pieInstance = echarts.init(pieContainer.value)
  pieInstance.setOption({
    color: Object.keys(reasonCount).map(k => failReasonColors[k as FailReason] || '#8F959E'),
    tooltip: {
      trigger: 'item',
      formatter: (p: any) => `${failReasonLabels[p.name as FailReason] || p.name}: ${p.value} 次`,
    },
    legend: { bottom: 0, textStyle: { fontSize: 12, color: '#646A73' } },
    series: [{
      type: 'pie',
      radius: ['55%', '80%'],
      center: ['50%', '48%'],
      avoidLabelOverlap: false,
      itemStyle: { borderRadius: 4, borderColor: '#fff', borderWidth: 2 },
      label: { show: false },
      emphasis: {
        label: { show: true, fontWeight: 'bold' },
        scaleSize: 8,
      },
      data: Object.entries(reasonCount).map(([k, v]) => ({
        name: k,
        value: v,
      })),
      animationDuration: 600,
    }],
  })
}

function closeDetail() {
  detailVisible.value = false
  reportDetail.value = null
  if (pieInstance) { pieInstance.dispose(); pieInstance = null }
}

// ======== 导出失败用例为 CSV ========
function exportFailedCSV() {
  if (!reportDetail.value) return
  const results = reportDetail.value.results || []
  const failed = results.filter((r: any) => !r.passed)
  if (failed.length === 0) { ElMessage.info('没有失败用例可导出'); return }

  const header = ['题目', '期望答案', '实际答案', 'faithfulness', 'relevancy', 'precision', 'recall', '失败原因', '耗时(ms)']
  const rows = failed.map((r: any) => {
    const reasons = getFailReasons(r).map(k => failReasonLabels[k]).join('; ')
    const m = r.metrics || {}
    return [
      `"${(r.question || '').replace(/"/g, '""')}"`,
      `"${(r.expected_answer || '').replace(/"/g, '""')}"`,
      `"${(r.answer || '').replace(/"/g, '""')}"`,
      m.faithfulness ?? '',
      m.relevancy ?? '',
      m.precision ?? '',
      m.recall ?? '',
      `"${reasons}"`,
      r.query_time_ms ?? '',
    ].join(',')
  })

  const csv = '﻿' + [header.join(','), ...rows].join('\n')
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `eval_failed_${Date.now()}.csv`
  a.click()
  URL.revokeObjectURL(url)
  ElMessage.success(`已导出 ${failed.length} 条失败用例`)
}

// ======== 获取报告通过的 delta 箭头 ========
function getDelta(key: string): { text: string; cls: string } | null {
  if (!comparison.value?.changes?.[key]) return null
  const ch = comparison.value.changes[key]
  const delta = ch.delta
  if (delta === 0) return null
  const arrow = delta > 0 ? '↑' : '↓'
  return {
    text: `${arrow}${Math.abs(delta).toFixed(3)}`,
    cls: delta > 0 ? 'up' : 'down',
  }
}

onUnmounted(() => {
  if (pieInstance) pieInstance.dispose()
})
</script>

<template>
  <div>
    <!-- 面包屑 -->
    <div class="breadcrumb">
      <router-link to="/knowledge">首页</router-link>
      <span class="breadcrumb-sep">/</span>
      <span>评测看板</span>
    </div>

    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <h2 style="font-size:20px;font-weight:600">评测实验看板</h2>
      <div style="display:flex;gap:12px;align-items:center">
        <el-select v-model="selectedKB" placeholder="选择知识库" style="width:220px">
          <el-option v-for="kb in kbs" :key="kb.id" :label="kb.name" :value="kb.id" />
        </el-select>
        <el-button @click="openQuestionsDialog">
          <el-icon><Edit /></el-icon> 管理评测题
        </el-button>
        <el-button
          v-if="!evalRunning"
          type="primary"
          @click="runEval"
          :disabled="!selectedKB"
        >
          <el-icon><VideoPlay /></el-icon> 新建评测
        </el-button>
        <el-button
          v-else
          type="danger"
          @click="cancelEval"
        >
          <el-icon><Close /></el-icon> 取消评测
        </el-button>
      </div>
    </div>

    <!-- 评测运行中提示 -->
    <el-alert
      v-if="evalRunning"
      title="评测运行中..."
      type="info"
      show-icon
      :closable="false"
      style="margin-bottom:16px"
    >
      <template #default>
        正在逐题评测，每次查询约需 5-15 秒。5 道题预计耗时 1-2 分钟。
      </template>
    </el-alert>

    <!-- 指标卡片 -->
    <div class="stat-card-grid" style="margin-bottom:24px">
      <div v-for="m in metrics" :key="m.label" class="stat-card">
        <div class="stat-value">{{ m.value }}</div>
        <div class="stat-label">{{ m.label }}</div>
        <div
          v-if="getDelta(m.key)"
          class="stat-delta"
          :class="getDelta(m.key)!.cls"
        >
          {{ getDelta(m.key)!.text }} vs 上次
        </div>
      </div>
    </div>

    <!-- 历史报告 -->
    <div class="page-card">
      <div class="page-card-header">
        <span style="font-weight:600">历史评测报告（点击查看详情）</span>
      </div>
      <div class="page-card-body" style="padding:0">
        <el-table
          :data="reports"
          stripe
          empty-text=" "
          style="width:100%"
          highlight-current-row
          @row-click="(row: any) => openDetail(row.name)"
        >
          <el-table-column prop="name" label="实验名称" min-width="200" />
          <el-table-column label="知识库" width="160">
            <template #default="{ row }">
              <el-tag size="small" type="info">{{ row.kb_id || '-' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="通过率" width="100" align="center">
            <template #default="{ row }">
              <span :style="{ color: (row.summary?.pass_rate || 0) >= 0.8 ? 'var(--color-success)' : 'var(--color-warning)' }">
                {{ row.summary?.pass_rate ? (row.summary.pass_rate * 100).toFixed(0) + '%' : '-' }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="平均可信度" width="130" align="center">
            <template #default="{ row }">{{ row.summary?.avg_faithfulness?.toFixed(3) || '-' }}</template>
          </el-table-column>
          <el-table-column label="平均相关性" width="110" align="center">
            <template #default="{ row }">{{ row.summary?.avg_relevancy?.toFixed(3) || '-' }}</template>
          </el-table-column>
          <el-table-column label="耗时" width="100" align="center">
            <template #default="{ row }">{{ row.summary?.avg_query_time_ms ? formatMs(row.summary.avg_query_time_ms) : '-' }}</template>
          </el-table-column>
          <el-table-column label="报告时间" width="170">
            <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
          </el-table-column>
        </el-table>

        <template v-if="reports.length === 0">
          <EmptyState
            title="暂无评测报告"
            description="选择一个知识库，点击「新建评测」开始"
          />
        </template>
      </div>
    </div>

    <!-- 报告详情弹窗 -->
    <el-dialog
      v-model="detailVisible"
      title="评测报告详情"
      width="960px"
      top="40px"
      @closed="closeDetail"
    >
      <template v-if="reportDetail">
        <!-- 汇总 -->
        <div style="display:flex;gap:16px;margin-bottom:20px">
          <div style="flex:1;padding:12px;background:var(--color-bg);border-radius:8px;text-align:center"
            v-for="m in metrics" :key="m.label">
            <div style="font-size:20px;font-weight:600">{{ m.value }}</div>
            <div style="font-size:12px;color:var(--color-text-tertiary)">{{ m.label }}</div>
          </div>
        </div>

        <!-- 失败分布 + 导出 -->
        <div style="display:flex;gap:20px;margin-bottom:20px">
          <!-- 饼图 -->
          <div style="flex:1;min-width:280px">
            <div style="font-size:13px;font-weight:500;margin-bottom:8px">失败原因分布</div>
            <div
              ref="pieContainer"
              style="width:100%;height:240px"
              v-if="reportDetail.results?.some((r: any) => !r.passed)"
            />
            <div
              v-else
              style="height:240px;display:flex;align-items:center;justify-content:center;color:var(--color-success);font-size:15px"
            >
              ✅ 全部通过
            </div>
          </div>

          <!-- 导出按钮 -->
          <div style="flex-shrink:0;display:flex;flex-direction:column;justify-content:flex-end;gap:8px">
            <el-button
              @click="exportFailedCSV"
              :disabled="!reportDetail.results?.some((r: any) => !r.passed)"
            >
              <el-icon><Download /></el-icon> 导出失败用例（CSV）
            </el-button>
            <span style="font-size:11px;color:var(--color-text-tertiary)">
              共 {{ reportDetail.results?.filter((r: any) => !r.passed).length || 0 }}
              条失败 / {{ reportDetail.results?.length || 0 }} 条总计
            </span>
          </div>
        </div>

        <!-- 明细表格 -->
        <div class="page-card">
          <div class="page-card-body" style="padding:0;max-height:400px;overflow-y:auto">
            <el-table
              :data="reportDetail.results || []"
              stripe
              size="small"
              empty-text=" "
              style="width:100%"
            >
              <el-table-column prop="question" label="题目" min-width="180" show-overflow-tooltip />
              <el-table-column label="通过" width="60" align="center">
                <template #default="{ row }">
                  <el-tag :type="row.passed ? 'success' : 'danger'" size="small">
                    {{ row.passed ? '✅' : '❌' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="可信度" width="110" align="center">
                <template #default="{ row }">
                  <span :style="{ color: row.metrics.faithfulness >= 0.6 ? 'var(--color-success)' : 'var(--color-danger)' }">
                    {{ row.metrics.faithfulness?.toFixed(3) || '-' }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="相关性" width="90" align="center">
                <template #default="{ row }">{{ row.metrics.relevancy?.toFixed(3) || '-' }}</template>
              </el-table-column>
              <el-table-column label="精度" width="90" align="center">
                <template #default="{ row }">{{ row.metrics.precision?.toFixed(3) || '-' }}</template>
              </el-table-column>
              <el-table-column label="召回率" width="80" align="center">
                <template #default="{ row }">{{ row.metrics.recall?.toFixed(3) || '-' }}</template>
              </el-table-column>
              <el-table-column label="失败原因" min-width="180">
                <template #default="{ row }">
                  <template v-if="!row.passed">
                    <el-tag
                      v-for="reason in getFailReasons(row)"
                      :key="reason"
                      :color="failReasonColors[reason]"
                      size="small"
                      effect="dark"
                      style="margin-right:4px"
                    >
                      {{ failReasonLabels[reason] }}
                    </el-tag>
                  </template>
                  <span v-else style="color:var(--color-text-tertiary)">-</span>
                </template>
              </el-table-column>
              <el-table-column label="耗时" width="80" align="center">
                <template #default="{ row }">{{ formatMs(row.query_time_ms || 0) }}</template>
              </el-table-column>
            </el-table>
          </div>
        </div>
      </template>
    </el-dialog>

    <!-- 评测题管理弹窗 -->
    <el-dialog v-model="questionsVisible" title="评测题管理" width="700px" top="40px">
      <!-- 新增表单 -->
      <div style="display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap">
        <el-input v-model="questionForm.question" placeholder="题目" style="flex:2;min-width:200px" size="small" />
        <el-input v-model="questionForm.expected_answer" placeholder="参考答案" style="flex:2;min-width:200px" size="small" />
        <el-select v-model="questionForm.category" style="width:100px" size="small">
          <el-option label="事实型" value="factual" />
          <el-option label="对比型" value="comparison" />
          <el-option label="推理型" value="reasoning" />
        </el-select>
        <el-select v-model="questionForm.difficulty" style="width:90px" size="small">
          <el-option label="简单" value="easy" />
          <el-option label="中等" value="medium" />
          <el-option label="困难" value="hard" />
        </el-select>
        <el-button type="primary" size="small" :loading="addingQuestion" @click="addQuestion">添加</el-button>
      </div>

      <!-- 已有列表 -->
      <el-table :data="questions" stripe size="small" max-height="360" empty-text="暂无评测题">
        <el-table-column prop="question" label="题目" min-width="220" show-overflow-tooltip />
        <el-table-column prop="expected_answer" label="参考答案" min-width="160" show-overflow-tooltip />
        <el-table-column prop="category" label="分类" width="80" align="center" />
        <el-table-column prop="difficulty" label="难度" width="70" align="center">
          <template #default="{ row }">
            <el-tag :type="row.difficulty === 'easy' ? 'success' : row.difficulty === 'medium' ? 'warning' : 'danger'" size="small">
              {{ row.difficulty === 'easy' ? '简单' : row.difficulty === 'medium' ? '中等' : '困难' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="70" align="center">
          <template #default="{ row }">
            <el-button text type="danger" size="small" @click="deleteQuestion(row.id)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>
