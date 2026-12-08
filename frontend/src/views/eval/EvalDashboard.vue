<script setup lang="ts">
import { ref, onMounted, onUnmounted, nextTick, computed, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as echarts from 'echarts/core'
import { PieChart } from 'echarts/charts'
import { TitleComponent, TooltipComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { getKBList, type KBItem } from '@/api/knowledge'
import { formatDateTime, formatMs } from '@/utils/format'
import { useAuthStore } from '@/stores/auth'
import EmptyState from '@/components/common/EmptyState.vue'

echarts.use([PieChart, TitleComponent, TooltipComponent, LegendComponent, CanvasRenderer])

// ======== 权限 ========
// 后端读接口「登录即可」、写接口限 admin/manager；路由又限 admin/manager。
// 双重守卫下仍有漏洞：会话期间角色被降级（管理员改了你的角色），
// 页面还能打开，但点「新建评测」才 403。这里提前把状态摆出来，
// 而不是让用户点了按钮才吃一个一闪而过的报错 toast。
const auth = useAuthStore()
const canWrite = computed(() => auth.isAdmin || auth.isManager)
const reportsDenied = ref(false)

function isForbidden(e: unknown): boolean {
  return (e as { response?: { status?: number } })?.response?.status === 403
}

// ======== 知识库列表 ========
const kbs = ref<KBItem[]>([])
const selectedKB = ref('')

// 从知识库列表「评测」入口跳进来时带 ?kb=xxx，落地直接选中，不用再选一遍
const route = useRoute()
onMounted(async () => {
  try {
    const r = await getKBList()
    kbs.value = r.data || []
    const wanted = String(route.query.kb || '')
    if (wanted && kbs.value.some((k) => k.id === wanted)) {
      selectedKB.value = wanted
    } else if (kbs.value.length) {
      selectedKB.value = kbs.value[0].id
    }
  } catch { /* */ }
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

// ======== 指标卡片与趋势 ========
//
// 旧实现只有一行「↑0.021 vs 上次」，而且 comparison 只在「跑完评测」或
// 「点开某份报告」之后才被赋值——首屏 loadReports() 结束时它是 null，
// 卡片上四个数字孤零零地立着，一点对比都没有。
// 这里改成直接从历史报告自算趋势，首屏就有：当前值 / 上次值 / 变化量 / 最近 8 次走势。
//
// 方向语义要分清：通过率、可信度越高越好；耗时越低越好。
// 统一按「delta > 0 就是好」上色，会让「耗时涨了」显示成绿色——那是骗人（ADR-024 同类问题）。
type MetricKey = 'total_questions' | 'pass_rate_pct' | 'avg_faithfulness' | 'avg_query_time_ms'
type MetricKind = 'int' | 'pct' | 'score' | 'ms'

const METRIC_DEFS: { key: MetricKey; label: string; kind: MetricKind }[] = [
  { key: 'total_questions', label: '题目总数', kind: 'int' },
  { key: 'pass_rate_pct', label: '通过率', kind: 'pct' },
  { key: 'avg_faithfulness', label: '平均可信度', kind: 'score' },
  { key: 'avg_query_time_ms', label: '平均查询耗时', kind: 'ms' },
]

/** 耗时是唯一「越低越好」的指标 */
const LOWER_IS_BETTER = new Set<MetricKey>(['avg_query_time_ms'])

const TREND_POINTS = 8

/** 卡片当前展示的是哪份报告（最新一份，或用户点开的历史报告） */
const currentReport = ref<{ name: string; summary: any; created_at?: string } | null>(null)

function readMetric(s: any, key: MetricKey): number | null {
  if (!s) return null
  if (key === 'total_questions') return Number(s.total_questions ?? 0)
  if (key === 'pass_rate_pct') {
    const v = s.pass_rate
    return typeof v === 'number' ? v * 100 : null
  }
  const v = s[key]
  return typeof v === 'number' ? v : null
}

function fmtMetric(kind: MetricKind, v: number | null): string {
  if (v === null) return '--'
  if (kind === 'int') return String(Math.round(v))
  if (kind === 'pct') return `${v.toFixed(1)}%`
  if (kind === 'score') return v.toFixed(2)
  return formatMs(v)
}

/** 差值要带量纲：百分比用 pp、耗时用 ms/s、分数保留 3 位，否则「+0.05」到底是多少说不清 */
function fmtDelta(kind: MetricKind, diff: number): string {
  const sign = diff > 0 ? '+' : '−'
  const a = Math.abs(diff)
  if (kind === 'pct') return `${sign}${a.toFixed(1)}pp`
  if (kind === 'ms') return `${sign}${formatMs(a)}`
  if (kind === 'score') return `${sign}${a.toFixed(3)}`
  return `${sign}${Math.round(a)}`
}

/**
 * 按时间升序排，趋势线才有方向；没 summary 的报告（损坏/空跑）直接跳过。
 *
 * 只取当前知识库：把 A 库的通过率和 B 库放在一条线上比，读出来的「↑」毫无意义。
 * 早期报告没有 kb_id 字段，这类保留——宁可多显示一份，也不能让历史数据凭空消失。
 */
const sortedReports = computed(() =>
  [...reports.value]
    .filter((r) => r?.summary && Object.keys(r.summary).length > 0)
    .filter((r) => !selectedKB.value || !r.kb_id || r.kb_id === selectedKB.value)
    .sort((a, b) => new Date(a.created_at || 0).getTime() - new Date(b.created_at || 0).getTime()),
)

// 切库就把卡片基准换成该库最新一份，否则会留着上一个库的数字
watch(selectedKB, () => {
  const list = sortedReports.value
  setCurrentReport(list.length ? list[list.length - 1] : null)
})

/**
 * 表格用的列表：与趋势同一套「按库过滤」规则。
 *
 * 为什么不能让表格直接绑 reports（全量）：顶部选了 A 库，卡片是 A 库的、
 * 趋势是 A 库的，表格却把 B 库的报告一起列出来——同一屏里两套口径，
 * 而且「该库还没跑过评测」这件事永远显示不出来（空态永远不触发）。
 * 与趋势的差别只在于：缺 summary 的坏报告仍要在列表里露脸，
 * 列表回答「有哪些报告」，趋势回答「哪些能画」。
 */
const listedReports = computed(() =>
  [...reports.value].filter((r) => !selectedKB.value || !r.kb_id || r.kb_id === selectedKB.value),
)

const metricCards = computed(() => {
  const list = sortedReports.value
  const cur = currentReport.value
  const curIdx = cur ? list.findIndex((r) => r.name === cur.name) : list.length - 1
  const prevSummary = curIdx > 0 ? list[curIdx - 1].summary : null
  const curSummary = cur?.summary ?? list[list.length - 1]?.summary ?? null

  return METRIC_DEFS.map((d) => {
    const value = readMetric(curSummary, d.key)
    const prevValue = readMetric(prevSummary, d.key)
    let delta: { text: string; cls: 'up' | 'down' | 'flat' } | null = null

    // 任一侧是 null 就不给 delta：没打分 ≠ 分数为 0（ADR-024）
    if (value !== null && prevValue !== null) {
      const diff = value - prevValue
      if (Math.abs(diff) < 1e-9) {
        delta = { text: '持平', cls: 'flat' }
      } else {
        const better = LOWER_IS_BETTER.has(d.key) ? diff < 0 : diff > 0
        delta = { text: fmtDelta(d.kind, diff), cls: better ? 'up' : 'down' }
      }
    }

    return {
      key: d.key,
      label: d.label,
      value: fmtMetric(d.kind, value),
      prev: prevValue === null ? null : fmtMetric(d.kind, prevValue),
      delta,
      series: list.slice(-TREND_POINTS).map((r) => readMetric(r.summary, d.key)),
    }
  })
})

/**
 * 迷你走势的坐标串。
 *
 * 两种情况下返回空、不画图：
 *  - 有效点少于 2 个（一个点画不出走势）
 *  - 所有点数值完全相同（直线只是装饰，会把卡片撑出一条「下划线」，
 *    看起来像下边框；「持平」这个事实由 delta 文案表达就够了）
 *
 * 缺失值留空不补 0：把「未打分」画成 0 会让曲线凭空掉到底，看着像系统崩了。
 */
function sparkPoints(series: (number | null)[]): string {
  const pts = series
    .map((v, i) => ({ i, v }))
    .filter((p): p is { i: number; v: number } => p.v !== null && Number.isFinite(p.v))
  if (pts.length < 2) return ''
  const vals = pts.map((p) => p.v)
  const min = Math.min(...vals)
  const max = Math.max(...vals)
  if (max - min < 1e-9) return ''
  const span = max - min
  const W = 100
  const H = 24
  const pad = 3
  return pts
    .map((p) => {
      const x = series.length > 1 ? (p.i / (series.length - 1)) * W : W / 2
      const y = H - pad - ((p.v - min) / span) * (H - 2 * pad)
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
}

/** 把某份报告设为卡片基准（首屏用最新一份；点开抽屉时切到该份；传 null 表示清空） */
function setCurrentReport(data: any) {
  if (!data) {
    currentReport.value = null
    return
  }
  currentReport.value = {
    name: data.experiment_name || data.name || '',
    summary: data.summary || {},
    created_at: data.created_at,
  }
}

// ======== 失败原因标签映射 ========
type FailReason = 'faithfulness' | 'relevancy' | 'precision' | 'recall' | 'error' | 'unscored'
const failReasonLabels: Record<FailReason, string> = {
  faithfulness: '可信度不足',
  relevancy: '相关性低',
  precision: '检索精度低',
  recall: '检索召回低',
  error: '系统异常',
  unscored: '未打分（拒答/无断言）',
}
const failReasonColors: Record<FailReason, string> = {
  faithfulness: '#F54A45',
  relevancy: '#FF8F1F',
  precision: '#3370FF',
  recall: '#8F959E',
  error: '#000000',
  unscored: '#C9CDD4',
}

function getFailReasons(result: any): FailReason[] {
  const reasons: FailReason[] = []
  if (!result.passed) {
    const m = result.metrics || {}
    // null 不是 0：拒答题压根没打分，归到「未打分」而不是「可信度不足」，
    // 否则看板上会出现一堆「可信度不足」，读的人会去调生成参数（ADR-024）
    if (m.faithfulness === null || m.faithfulness === undefined) reasons.push('unscored')
    else if (m.faithfulness < 0.6) reasons.push('faithfulness')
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
  if (!canWrite.value) {
    ElMessage.warning('评测执行需要 admin / manager 角色，当前为只读访问')
    return
  }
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
      setCurrentReport(res.data)
      ElMessage.success('评测完成')
    }
  } catch (e: any) {
    if (e?.name === 'AbortError' || e?.code === 'ERR_CANCELED') {
      ElMessage.warning('评测已取消')
    } else if (isForbidden(e)) {
      reportsDenied.value = true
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

// ======== 加载历史报告 ========
async function loadReports() {
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get('/api/eval/reports')
    reports.value = (res.data || []).map((r: any) => ({
      ...r,
      _createdAtLabel: formatDateTime(r.created_at),
    }))
    reportsDenied.value = false
    // 首屏把卡片基准定在最新一份报告上：否则用户进来只看到四个 "--"
    const list = sortedReports.value
    if (list.length) setCurrentReport(list[list.length - 1])
  } catch (e) {
    // 拉不到报告 ≠ 没有报告。403 必须说清是权限问题，否则用户会以为数据丢了
    if (isForbidden(e)) reportsDenied.value = true
  }
}
loadReports()

// ======== 报告详情抽屉 ========
async function openDetail(reportName: string) {
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get(`/api/eval/reports/${encodeURIComponent(reportName)}`)
    reportDetail.value = res.data
    detailVisible.value = true
    // 点开历史报告时，卡片跟着切到这份——否则抽屉里写着 78 分、卡片上还是 62 分
    setCurrentReport(res.data)
    nextTick(() => renderPieChart(res.data))
  } catch { /* */ }
}

/**
 * 抽屉里的「与上一份报告对比」。
 * 只按 report name 在历史列表里找前一份：详情接口返回的是完整报告对象，
 * 与列表里的 summary 不是同一个引用，不能用对象比对。
 * 找不到（第一份报告 / 名字对不上）就返回 null，由模板说明「没有可对比的上一份」，
 * 而不是画一排「--」让人以为是 0。
 */
type CompareRow = {
  label: string
  prev: string
  cur: string
  delta: { text: string; cls: 'up' | 'down' | 'flat' } | null
}

const detailCompare = computed<{ prevName: string; rows: CompareRow[] } | null>(() => {
  const cur = reportDetail.value
  const curName = cur?.experiment_name || ''
  if (!cur?.summary || !curName) return null
  const list = sortedReports.value
  const idx = list.findIndex((r) => r.name === curName)
  if (idx <= 0) return null
  const prev = list[idx - 1]

  const rows: CompareRow[] = METRIC_DEFS.map((d) => {
    const a = readMetric(cur.summary, d.key)
    const b = readMetric(prev.summary, d.key)
    if (a === null || b === null) {
      return { label: d.label, prev: fmtMetric(d.kind, b), cur: fmtMetric(d.kind, a), delta: null }
    }
    const diff = a - b
    const better = LOWER_IS_BETTER.has(d.key) ? diff < 0 : diff > 0
    const delta =
      Math.abs(diff) < 1e-9
        ? { text: '持平', cls: 'flat' as const }
        : { text: fmtDelta(d.kind, diff), cls: (better ? 'up' : 'down') as 'up' | 'down' }
    return { label: d.label, prev: fmtMetric(d.kind, b), cur: fmtMetric(d.kind, a), delta }
  })
  return { prevName: prev.name, rows }
})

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
          :disabled="!selectedKB || !canWrite"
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

    <!-- 只读提示：角色在会话期间被降级时，提前说明而不是等 403 -->
    <el-alert
      v-if="!canWrite"
      type="warning"
      show-icon
      :closable="false"
      title="当前为只读访问"
      style="margin-bottom:16px"
    >
      <template #default>
        评测实验与题库管理仅对 admin / manager 开放。你可以查看历史报告，但无法新建评测或修改题目。
      </template>
    </el-alert>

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

    <!-- 指标卡片：当前值 + 与上一份报告的差 + 最近 8 次走势 -->
    <div class="trend-hint">
      <template v-if="sortedReports.length">
        趋势基于当前知识库最近 {{ Math.min(TREND_POINTS, sortedReports.length) }} 次评测
        <span class="trend-hint-sep">·</span>
        基准报告 <span class="trend-hint-name">{{ currentReport?.name || sortedReports[sortedReports.length - 1]?.name }}</span>
      </template>
      <template v-else>尚无评测报告，跑一次「新建评测」后这里会出现趋势</template>
    </div>
    <div class="stat-card-grid" style="margin-bottom:24px">
      <div v-for="m in metricCards" :key="m.key" class="stat-card">
        <div class="metric-head">
          <div>
            <div class="stat-value">{{ m.value }}</div>
            <div class="stat-label">{{ m.label }}</div>
          </div>
          <svg
            v-if="m.series.length >= 2 && sparkPoints(m.series)"
            class="metric-spark"
            :class="m.delta?.cls || 'flat'"
            viewBox="0 0 100 24"
            preserveAspectRatio="none"
            :aria-label="`${m.label}最近 ${m.series.length} 次走势`"
          >
            <polyline
              :points="sparkPoints(m.series)"
              fill="none"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linejoin="round"
              stroke-linecap="round"
              vector-effect="non-scaling-stroke"
            />
          </svg>
        </div>
        <div v-if="m.delta" class="stat-delta" :class="m.delta.cls">
          {{ m.delta.text }}<span class="delta-hint"> vs 上次{{ m.prev ? `（${m.prev}）` : '' }}</span>
        </div>
        <div v-else class="stat-delta flat">
          {{ m.prev ? `上次 ${m.prev}` : '暂无可比数据' }}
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
          :data="listedReports"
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

        <template v-if="listedReports.length === 0">
          <EmptyState
            v-if="reportsDenied"
            icon="Lock"
            title="无权查看评测报告"
            description="报告接口要求 admin / manager 角色。若你确实需要查看，请联系管理员调整角色后重新登录。"
          />
          <EmptyState
            v-else
            title="暂无评测报告"
            :description="
              !canWrite
                ? '当前角色只能查看报告，暂无数据'
                : selectedKB
                  ? '这个知识库还没跑过评测。跑一次就能看到趋势、逐题得分与失败归因'
                  : '选择一个知识库，点击「新建评测」开始'
            "
          >
            <template #action>
              <el-button
                v-if="canWrite"
                type="primary"
                :disabled="!selectedKB"
                @click="runEval"
              >
                <el-icon><VideoPlay /></el-icon> 新建评测
              </el-button>
            </template>
          </EmptyState>
        </template>
      </div>
    </div>

    <!-- 报告详情抽屉：从右侧滑出，能一边看列表一边看明细；弹窗会整个盖住列表 -->
    <el-drawer
      v-model="detailVisible"
      title="评测报告详情"
      direction="rtl"
      size="760px"
      :destroy-on-close="true"
      @closed="closeDetail"
    >
      <template v-if="reportDetail">
        <!-- 与上一份报告对比：这才是「趋势」的落点，单看一份报告看不出改进还是退步 -->
        <div v-if="detailCompare" class="detail-compare">
          <div class="detail-compare-head">
            与上一份报告对比
            <span class="detail-compare-name">{{ detailCompare.prevName }}</span>
          </div>
          <div class="detail-compare-grid">
            <div v-for="row in detailCompare.rows" :key="row.label" class="detail-compare-item">
              <div class="dc-label">{{ row.label }}</div>
              <div class="dc-values">
                <span class="dc-prev">{{ row.prev }}</span>
                <span class="dc-arrow">→</span>
                <span class="dc-cur">{{ row.cur }}</span>
              </div>
              <div v-if="row.delta" class="dc-delta" :class="row.delta.cls">{{ row.delta.text }}</div>
              <div v-else class="dc-delta flat">不可比</div>
            </div>
          </div>
        </div>
        <div v-else class="detail-compare is-single">
          这是该知识库的第一份评测报告，没有可对比的上一份。
        </div>

        <!-- 汇总：只在没有对比块时出现。有对比块时当前值已经写在「→」右边，
             再来一排同样的数字只是占地和分散注意力 -->
        <div v-if="!detailCompare" style="display:flex;gap:16px;margin-bottom:20px">
          <div style="flex:1;padding:12px;background:var(--color-bg);border-radius:8px;text-align:center"
            v-for="m in metricCards" :key="m.key">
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
              style="height:96px;display:flex;align-items:center;justify-content:center;background:var(--color-bg);border-radius:8px;color:var(--color-success);font-size:14px"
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
                  <span
                    v-if="row.metrics.faithfulness === null || row.metrics.faithfulness === undefined"
                    style="color: var(--color-text-tertiary)"
                    title="拒答或未抽取出可校验断言，不打分"
                  >未打分</span>
                  <span
                    v-else
                    :style="{ color: row.metrics.faithfulness >= 0.6 ? 'var(--color-success)' : 'var(--color-danger)' }"
                  >
                    {{ row.metrics.faithfulness.toFixed(3) }}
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
    </el-drawer>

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

<style scoped>
/* ---- 指标卡：数值 + 迷你走势 ---- */
.trend-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--color-text-tertiary);
}
.trend-hint-sep { opacity: 0.6; }
.trend-hint-name {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--color-bg);
  color: var(--color-text-secondary);
}
.metric-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.metric-spark {
  width: 64px;
  height: 22px;
  flex-shrink: 0;
  margin-top: 8px;
  opacity: 0.85;
}
.metric-spark.up { color: var(--color-success); }
.metric-spark.down { color: var(--color-danger); }
.metric-spark.flat { color: var(--color-text-tertiary); }
/* 走势图的颜色表达「好坏」而不是「涨跌」：耗时涨了是红，不能因为数字变大就绿 */
.stat-delta.flat { color: var(--color-text-tertiary); }
.delta-hint { opacity: 0.75; font-weight: 400; }

/* ---- 抽屉里的对比块 ---- */
.detail-compare {
  margin-bottom: 20px;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--color-bg);
  border: 1px solid var(--color-border-light);
}
.detail-compare.is-single {
  color: var(--color-text-tertiary);
  font-size: 13px;
}
.detail-compare-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 500;
  margin-bottom: 10px;
}
.detail-compare-name {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--color-bg-white);
  color: var(--color-text-tertiary);
  font-size: 12px;
  font-weight: 400;
}
.detail-compare-grid {
  display: grid;
  /* auto-fit 而不是硬写 4 列：抽屉宽度、缩放的视口都会变，
     写死 4 列只要有一处断点没覆盖就变成 2 列（实测踩过，500px 窗口下四列挤成两行） */
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
}
.detail-compare-item { font-size: 12px; }
.dc-label {
  color: var(--color-text-tertiary);
  margin-bottom: 4px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.dc-values {
  display: flex;
  align-items: center;
  gap: 6px;
  font-variant-numeric: tabular-nums;
  /* 不换行：列宽不足时 "5 →" 会折成两行，把「持平」挤到跟别的列不齐 */
  white-space: nowrap;
}
.dc-prev { color: var(--color-text-tertiary); }
.dc-arrow { color: var(--color-text-tertiary); }
.dc-cur { font-weight: 600; }
.dc-delta { margin-top: 2px; font-size: 11px; }
.dc-delta.up { color: var(--color-success); }
.dc-delta.down { color: var(--color-danger); }
.dc-delta.flat { color: var(--color-text-tertiary); }
</style>
