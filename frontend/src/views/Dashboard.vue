<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, nextTick } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import EmptyState from '@/components/common/EmptyState.vue'
import Skeleton from '@/components/common/Skeleton.vue'

echarts.use([BarChart, LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer])

const overview = ref<any>(null)
const loading = ref(true)

onMounted(async () => {
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get('/api/stats/overview')
    overview.value = res.data
  } catch { /* 失败由模板的 EmptyState 兜住 */ }
  finally {
    // 必须先撤掉骨架屏，模板才会渲染出图表容器；
    // 之前 loading=false 写在 renderBarChart 之后，
    // 那一刻 ref 还不存在，echarts.init 拿到 null 直接静默退出 → 图表永久空白。
    loading.value = false
  }
  await nextTick()
  renderBarChart()
  window.addEventListener('resize', resizeChart)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', resizeChart)
  barInstance?.dispose()
  barInstance = null
})

function resizeChart() {
  barInstance?.resize()
}

// KB 文档数柱状图
const barContainer = ref<HTMLDivElement | null>(null)
let barInstance: echarts.ECharts | null = null

function renderBarChart() {
  if (!barContainer.value || !overview.value) return
  if (barInstance) barInstance.dispose()

  const kbs = overview.value.kb_breakdown || []
  barInstance = echarts.init(barContainer.value)
  barInstance.setOption({
    color: ['#3370FF', '#8F959E'],
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    // 图例放右上：放底部会和单类目的 X 轴标签叠在一起
    legend: {
      top: 0, right: 8,
      itemWidth: 10, itemHeight: 10, itemGap: 16,
      textStyle: { fontSize: 12, color: '#646A73' },
    },
    grid: { top: 44, left: 48, right: 24, bottom: 32 },
    xAxis: {
      type: 'category',
      data: kbs.map((k: any) => k.name),
      axisTick: { show: false },
      axisLine: { lineStyle: { color: '#E5E6EB' } },
      axisLabel: { fontSize: 11, color: '#646A73', rotate: kbs.length > 4 ? 20 : 0 },
    },
    yAxis: {
      type: 'value',
      splitLine: { lineStyle: { color: '#F2F3F5' } },
      axisLabel: { fontSize: 11, color: '#8F959E' },
    },
    series: [
      {
        name: '文档数', type: 'bar', data: kbs.map((k: any) => k.doc_count),
        // 只有一两个库时给个上限，避免柱子细成一条线
        barMaxWidth: 36, barGap: '25%',
        label: { show: true, position: 'top', fontSize: 11, color: '#646A73' },
        animationDuration: 600,
      },
      {
        name: '查询次数', type: 'bar', data: kbs.map((k: any) => k.query_count),
        barMaxWidth: 36,
        label: { show: true, position: 'top', fontSize: 11, color: '#646A73' },
        animationDuration: 800,
      },
    ],
  })
}
</script>

<template>
  <div>
    <div class="breadcrumb">
      <router-link to="/knowledge">首页</router-link>
      <span class="breadcrumb-sep">/</span>
      <span>数据统计</span>
    </div>

    <h2 style="font-size:20px;font-weight:600;margin-bottom:20px">数据统计看板</h2>

    <!-- 骨架屏 -->
    <template v-if="loading">
      <div class="stat-card-grid" style="margin-bottom:24px">
        <div class="stat-card" v-for="i in 3" :key="i"><Skeleton type="card" :cols="1" /></div>
      </div>
      <div class="page-card"><div class="page-card-body" style="height:300px"><Skeleton type="text" :rows="5" /></div></div>
    </template>

    <template v-else-if="overview">
      <!-- 指标卡片 -->
      <div class="stat-card-grid" style="margin-bottom:24px">
        <div class="stat-card">
          <div class="stat-value">{{ overview.kb_count }}</div>
          <div class="stat-label">知识库总数</div>
        </div>
        <div class="stat-card">
          <div class="stat-value">{{ overview.total_docs }}</div>
          <div class="stat-label">文档总数</div>
        </div>
        <div class="stat-card">
          <div class="stat-value">{{ overview.total_queries }}</div>
          <div class="stat-label">累计查询次数</div>
        </div>
      </div>

      <!-- 柱状图 -->
      <div class="page-card" v-if="overview.kb_breakdown?.length">
        <div class="page-card-header"><span style="font-weight:600">各知识库对比</span></div>
        <div class="page-card-body">
          <div ref="barContainer" style="width:100%;height:320px" />
        </div>
      </div>
      <div class="page-card" v-else>
        <div class="page-card-header"><span style="font-weight:600">各知识库对比</span></div>
        <EmptyState
          title="暂无可对比的知识库"
          description="创建知识库后，这里会按文档数与查询次数做对比"
        />
      </div>
    </template>

    <EmptyState v-else title="暂无统计数据" description="创建知识库并上传文档后开始统计" />
  </div>
</template>
