<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

defineEmits<{ 'toggle-sidebar': [] }>()

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const roleLabel: Record<string, string> = {
  admin: '管理员',
  manager: '部门经理',
  viewer: '普通员工',
}

const currentTitle = computed(() => (route.meta.title as string) || '')

async function onLogout() {
  try {
    await ElMessageBox.confirm('确定要退出登录吗？', '退出登录', {
      confirmButtonText: '退出',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return // 用户取消
  }
  auth.logout()
  router.replace({ path: '/login' })
}
</script>

<template>
  <header class="app-topbar">
    <div style="display:flex;align-items:center;gap:12px">
      <el-button text @click="$emit('toggle-sidebar')">
        <el-icon><Fold /></el-icon>
      </el-button>
      <el-breadcrumb separator="/">
        <el-breadcrumb-item :to="{ path: '/' }">首页</el-breadcrumb-item>
        <el-breadcrumb-item v-if="currentTitle">{{ currentTitle }}</el-breadcrumb-item>
      </el-breadcrumb>
    </div>

    <div style="display:flex;align-items:center;gap:12px">
      <el-tag size="small" type="info">{{ roleLabel[auth.user?.role ?? ''] || '访客' }}</el-tag>
      <el-dropdown trigger="click">
        <span style="cursor:pointer;display:flex;align-items:center;gap:6px">
          <el-avatar :size="28">
            {{ (auth.user?.name || '?').slice(0, 1) }}
          </el-avatar>
          <span style="font-size:14px;color:var(--color-text-primary)">{{ auth.user?.name }}</span>
          <el-icon><ArrowDown /></el-icon>
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item disabled>
              {{ auth.user?.userId }} · {{ auth.user?.department || '未分配部门' }}
            </el-dropdown-item>
            <el-dropdown-item divided @click="onLogout">
              <el-icon><SwitchButton /></el-icon>
              退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>
