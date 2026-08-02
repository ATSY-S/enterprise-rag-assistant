<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import EmptyState from '@/components/common/EmptyState.vue'

const prompts = ref<{ name: string; content: string }[]>([])
const loading = ref(false)
const editVisible = ref(false)
const editing = ref({ name: '', content: '' })
const saving = ref(false)

async function loadPrompts() {
  loading.value = true
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get('/api/prompts')
    prompts.value = res.data || []
  } catch { /* */ }
  finally { loading.value = false }
}
loadPrompts()

function openEdit(p: { name: string; content: string }) {
  editing.value = { ...p }
  editVisible.value = true
}

async function savePrompt() {
  saving.value = true
  try {
    const http = (await import('@/api/request')).default
    await http.put(`/api/prompts/${editing.value.name}`, { content: editing.value.content })
    ElMessage.success('模板已更新')
    editVisible.value = false
    loadPrompts()
  } catch { /* */ }
  finally { saving.value = false }
}

function formatName(name: string): string {
  const map: Record<string, string> = {
    rag_response: 'RAG 回答模板',
    fail_response: '兜底回复模板',
    system_prompt: '系统提示词',
  }
  return map[name] || name
}
</script>

<template>
  <div>
    <div class="breadcrumb">
      <router-link to="/knowledge">首页</router-link>
      <span class="breadcrumb-sep">/</span>
      <span>Prompt 模板</span>
    </div>

    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <h2 style="font-size:20px;font-weight:600">Prompt 模板管理</h2>
    </div>

    <div class="page-card">
      <div class="page-card-body" style="padding:0">
        <el-table :data="prompts" stripe v-loading="loading" empty-text=" " style="width:100%">
          <el-table-column label="模板名称" width="180">
            <template #default="{ row }">
              <el-tag size="small">{{ formatName(row.name) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="name" label="标识" width="160" />
          <el-table-column prop="content" label="内容" min-width="300" show-overflow-tooltip />
          <el-table-column label="操作" width="100" fixed="right">
            <template #default="{ row }">
              <el-button text type="primary" size="small" @click="openEdit(row)">编辑</el-button>
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState v-if="!loading" title="暂无模板" />
          </template>
        </el-table>
      </div>
    </div>

    <!-- 编辑弹窗 -->
    <el-dialog v-model="editVisible" :title="`编辑 ${formatName(editing.name)}`" width="660px" top="40px">
      <el-input
        v-model="editing.content"
        type="textarea"
        :rows="14"
        style="font-family:monospace;font-size:13px"
      />
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="savePrompt">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>
