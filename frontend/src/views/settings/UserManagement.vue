<script setup lang="ts">
import { ref, onMounted, computed } from 'vue'
import { ElMessage } from 'element-plus'
import type { CurrentUser } from '@/utils/permission'
import http from '@/api/request'

const users = ref<CurrentUser[]>([])
const loading = ref(false)

// 新建弹窗
const createVisible = ref(false)
const submitting = ref(false)
const createForm = ref({ user_id: '', name: '', role: 'viewer', department: '', password: '' })

onMounted(fetchUsers)

async function fetchUsers() {
  loading.value = true
  try { const r = await http.get('/api/users'); users.value = r.data || [] }
  catch { /* 拦截器已提示 */ }
  loading.value = false
}

/** 简易强度评分：长度 / 字母 / 数字 / 符号 各占一分 */
const pwdScore = computed(() => {
  const p = createForm.value.password
  if (!p) return 0
  let s = 0
  if (p.length >= 8) s++
  if (/[A-Za-z]/.test(p)) s++
  if (/\d/.test(p)) s++
  if (/[^A-Za-z0-9]/.test(p)) s++
  return s
})

const pwdMeta = computed(() => {
  if (!createForm.value.password) return { label: '', type: 'info' as const, color: '' }
  if (createForm.value.password.length < 8) return { label: '至少 8 位', type: 'danger' as const, color: 'var(--color-danger)' }
  if (pwdScore.value <= 2) return { label: '偏弱', type: 'warning' as const, color: 'var(--color-warning)' }
  if (pwdScore.value === 3) return { label: '中等', type: 'warning' as const, color: 'var(--color-warning)' }
  return { label: '较强', type: 'success' as const, color: 'var(--color-success)' }
})

/** 前端先挡一遍，避免明知会 422 还发请求 */
function validateForm(): string | null {
  const f = createForm.value
  if (!f.user_id.trim()) return '请填写用户 ID'
  if (!/^[A-Za-z0-9_-]+$/.test(f.user_id.trim())) return '用户 ID 只能包含字母、数字、下划线和短横线'
  if (!f.name.trim()) return '请填写姓名'
  if (f.password.length < 8) return '初始密码至少 8 位'
  return null
}

async function handleCreate() {
  const err = validateForm()
  if (err) { ElMessage.warning(err); return }

  submitting.value = true
  try {
    await http.post('/api/users', {
      user_id: createForm.value.user_id.trim(),
      name: createForm.value.name.trim(),
      role: createForm.value.role,
      department: createForm.value.department.trim(),
      password: createForm.value.password,
    })
    ElMessage.success('用户已创建')
    createVisible.value = false
    // 清空时把密码一起清掉，避免明文残留在内存里
    createForm.value = { user_id: '', name: '', role: 'viewer', department: '', password: '' }
    fetchUsers()
  } catch { /* 拦截器已提示 */ }
  finally { submitting.value = false }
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
        <el-form-item label="初始密码" required>
          <el-input
            v-model="createForm.password"
            type="password"
            show-password
            placeholder="至少 8 位，字母+数字组合更安全"
            autocomplete="new-password"
          />
          <div
            v-if="pwdMeta.label"
            style="font-size:12px;margin-top:4px;display:flex;align-items:center;gap:8px"
          >
            <span :style="{ color: pwdMeta.color }">强度：{{ pwdMeta.label }}</span>
            <span style="color:var(--color-text-tertiary)">· 创建后密码只存 bcrypt 哈希，不可回显</span>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>
