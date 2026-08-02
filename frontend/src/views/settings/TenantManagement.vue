<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import http from '@/api/request'

interface TenantItem { tenant_id: string; name: string; kb_ids: string[]; member_count: number }

const tenants = ref<TenantItem[]>([])
const loading = ref(false)

// 新建
const createVisible = ref(false)
const createForm = ref({ tenant_id: '', name: '' })

// 分配 KB
const assignVisible = ref(false)
const assignForm = ref({ tenant_id: '', kb_id: '' })

onMounted(fetchTenants)

async function fetchTenants() {
  loading.value = true
  try { const r = await http.get('/api/tenants'); tenants.value = r.data || [] }
  catch { /* */ }
  loading.value = false
}

async function handleCreate() {
  try {
    await http.post('/api/tenants', createForm.value)
    ElMessage.success('租户已创建')
    createVisible.value = false
    createForm.value = { tenant_id: '', name: '' }
    fetchTenants()
  } catch { /* */ }
}

async function handleAssign() {
  try {
    await http.post(`/api/tenants/${assignForm.value.tenant_id}/kbs`, { kb_id: assignForm.value.kb_id })
    ElMessage.success('知识库已分配')
    assignVisible.value = false
    fetchTenants()
  } catch { /* */ }
}
</script>

<template>
  <div>
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <h2 style="font-size:20px;font-weight:600">租户管理</h2>
      <div style="display:flex;gap:12px">
        <el-button @click="assignVisible = true"><el-icon><Connection /></el-icon> 分配知识库</el-button>
        <el-button type="primary" @click="createVisible = true"><el-icon><Plus /></el-icon> 新建租户</el-button>
      </div>
    </div>

    <div class="page-card">
      <div class="page-card-body" style="padding:0">
        <el-table :data="tenants" v-loading="loading" stripe style="width:100%">
          <el-table-column prop="tenant_id" label="租户ID" width="180" />
          <el-table-column prop="name" label="名称" min-width="180" />
          <el-table-column prop="member_count" label="成员数" width="80" align="center" />
          <el-table-column label="关联知识库" min-width="200">
            <template #default="{ row }">
              <el-tag v-for="kb in row.kb_ids" :key="kb" size="small" style="margin-right:4px">{{ kb }}</el-tag>
              <span v-if="!row.kb_ids?.length" style="color:var(--color-text-tertiary);font-size:13px">未关联</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <!-- 新建租户弹窗 -->
    <el-dialog v-model="createVisible" title="新建租户" width="440px">
      <el-form :model="createForm" label-position="top">
        <el-form-item label="租户ID" required>
          <el-input v-model="createForm.tenant_id" placeholder="如: tenant_sales" />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="createForm.name" placeholder="如: 销售部知识库" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- 分配知识库弹窗 -->
    <el-dialog v-model="assignVisible" title="分配知识库" width="440px">
      <el-form :model="assignForm" label-position="top">
        <el-form-item label="租户" required>
          <el-select v-model="assignForm.tenant_id" placeholder="选择租户" style="width:100%">
            <el-option v-for="t in tenants" :key="t.tenant_id" :label="t.name" :value="t.tenant_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="知识库ID" required>
          <el-input v-model="assignForm.kb_id" placeholder="如: kb_a1b2c3d4" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="assignVisible = false">取消</el-button>
        <el-button type="primary" @click="handleAssign">分配</el-button>
      </template>
    </el-dialog>
  </div>
</template>
