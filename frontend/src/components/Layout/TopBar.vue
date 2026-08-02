<script setup lang="ts">
import { useAuthStore } from '@/stores/auth'

defineEmits<{ 'toggle-sidebar': [] }>()

const auth = useAuthStore()

const roleLabel: Record<string, string> = { admin: '管理员', manager: '部门经理', viewer: '普通员工' }
</script>

<template>
  <header class="app-topbar">
    <div style="display:flex;align-items:center;gap:12px">
      <el-button text @click="$emit('toggle-sidebar')">
        <el-icon><Fold /></el-icon>
      </el-button>
      <el-breadcrumb separator="/">
        <el-breadcrumb-item :to="{ path: '/' }">首页</el-breadcrumb-item>
      </el-breadcrumb>
    </div>
    <div style="display:flex;align-items:center;gap:12px">
      <el-tag size="small" type="info">{{ roleLabel[auth.user?.role] || '访客' }}</el-tag>
      <el-dropdown trigger="click">
        <span style="cursor:pointer;display:flex;align-items:center;gap:6px">
          <el-avatar :size="28" icon="UserFilled" />
          <span style="font-size:14px;color:var(--color-text-primary)">{{ auth.user?.name }}</span>
          <el-icon><ArrowDown /></el-icon>
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item
              v-for="u in [
                { id: 'admin', label: '管理员 (admin)' },
                { id: 'zhangsan', label: '张三 (manager)' },
                { id: 'lisi', label: '李四 (viewer)' },
              ]"
              :key="u.id"
              @click="auth.switchRole(u.id)"
            >
              {{ u.label }}
              <el-icon v-if="auth.user?.userId === u.id" style="margin-left:8px"><Check /></el-icon>
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>
