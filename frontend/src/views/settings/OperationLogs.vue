<script setup lang="ts">
import { ref } from 'vue'
import { formatDateTime } from '@/utils/format'
import EmptyState from '@/components/common/EmptyState.vue'

const logs = ref<any[]>([])
const loading = ref(false)
const filterAction = ref('')
const filterUser = ref('')

async function loadLogs() {
  loading.value = true
  try {
    const http = (await import('@/api/request')).default
    const params: any = { limit: 100 }
    if (filterAction.value) params.action = filterAction.value
    if (filterUser.value) params.user_id = filterUser.value
    const res = await http.get('/api/logs', { params })
    logs.value = res.data || []
  } catch { /* */ }
  finally { loading.value = false }
}
loadLogs()

const actionLabels: Record<string, string> = {
  create_kb: '创建知识库',
  delete_kb: '删除知识库',
}

function actionLabel(a: string): string { return actionLabels[a] || a }
</script>

<template>
  <div>
    <div class="breadcrumb">
      <router-link to="/knowledge">首页</router-link>
      <span class="breadcrumb-sep">/</span>
      <span>操作日志</span>
    </div>

    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <h2 style="font-size:20px;font-weight:600">操作日志</h2>
      <div style="display:flex;gap:8px">
        <el-select v-model="filterAction" placeholder="操作类型" clearable style="width:140px" size="small" @change="loadLogs">
          <el-option label="创建知识库" value="create_kb" />
          <el-option label="删除知识库" value="delete_kb" />
        </el-select>
        <el-input v-model="filterUser" placeholder="用户ID" clearable style="width:140px" size="small" @keydown.enter="loadLogs" />
        <el-button size="small" @click="loadLogs">查询</el-button>
      </div>
    </div>

    <div class="page-card">
      <div class="page-card-body" style="padding:0">
        <el-table :data="logs" stripe v-loading="loading" empty-text=" " style="width:100%" size="small">
          <el-table-column label="时间" width="170">
            <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column prop="user_id" label="用户" width="100" />
          <el-table-column label="操作" width="120">
            <template #default="{ row }">
              <el-tag size="small" :type="row.action === 'delete_kb' ? 'danger' : 'info'">
                {{ actionLabel(row.action) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="target" label="目标" width="150" />
          <el-table-column prop="detail" label="详情" min-width="200" show-overflow-tooltip />
        </el-table>

        <template v-if="logs.length === 0 && !loading">
          <EmptyState title="暂无操作日志" description="创建或删除知识库后将自动记录" />
        </template>
      </div>
    </div>
  </div>
</template>
