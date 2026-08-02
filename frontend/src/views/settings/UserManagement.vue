<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { CurrentUser } from '@/utils/permission'
import http from '@/api/request'

const users = ref<CurrentUser[]>([])
const loading = ref(false)

// 新建弹窗
const createVisible = ref(false)
const createForm = ref({ user_id: '', name: '', role: 'viewer', department: '' })

onMounted(fetchUsers)

async function fetchUsers() {
  loading.value = true
  try { const r = await http.get('/api/users'); users.value = r.data || [] }
  catch { /* */ }
  loading.value = false
}

async function handleCreate() {
  try {
    await http.post('/api/users', createForm.value)
    ElMessage.success('用户已创建')
    createVisible.value = false
    createForm.value = { user_id: '', name: '', role: 'viewer', department: '' }
    fetchUsers()
  } catch { /* */ }
}

const roleTag: Record<string, string> = { admin: 'success', manager: 'warning', viewer: 'info' }
const roleLabel: Record<string, string> = { admin: '管理员', manager: '部门经理', viewer: '普通员工' }
</script>

<template>
  <div>
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <h2 style="font-size:20px;font-weight:600">用户管理</h2>
      <el-button type="primary" @click="createVisible = true"><el-icon><Plus /></el-icon> 新建用户</el-button>
    </div>

    <div class="page-card">
      <div class="page-card-body" style="padding:0">
        <el-table :data="users" v-loading="loading" stripe style="width:100%">
          <el-table-column prop="user_id" label="用户ID" width="140" />
          <el-table-column prop="name" label="姓名" width="120" />
          <el-table-column label="角色" width="100" align="center">
            <template #default="{ row }">
              <el-tag :type="roleTag[row.role] as any" size="small">{{ roleLabel[row.role] || row.role }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="department" label="部门" min-width="140" />
        </el-table>
      </div>
    </div>

    <el-dialog v-model="createVisible" title="新建用户" width="440px">
      <el-form :model="createForm" label-position="top">
        <el-form-item label="用户ID" required>
          <el-input v-model="createForm.user_id" placeholder="如: wangwu" />
        </el-form-item>
        <el-form-item label="姓名" required>
          <el-input v-model="createForm.name" placeholder="如: 王五" />
        </el-form-item>
        <el-form-item label="角色">
          <el-select v-model="createForm.role" style="width:100%">
            <el-option label="管理员 (admin)" value="admin" />
            <el-option label="部门经理 (manager)" value="manager" />
            <el-option label="普通员工 (viewer)" value="viewer" />
          </el-select>
        </el-form-item>
        <el-form-item label="部门">
          <el-input v-model="createForm.department" placeholder="如: 市场部" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>
