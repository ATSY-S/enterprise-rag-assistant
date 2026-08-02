<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import type { Role } from '@/utils/permission'

defineProps<{ collapsed: boolean }>()

const route = useRoute()
const auth = useAuthStore()

interface MenuItem { name: string; path: string; icon: string; roles: Role[] }
interface MenuGroup { label?: string; items: MenuItem[] }

const role = computed<Role>(() => auth.user?.role || 'viewer')

const menus = computed<MenuGroup[]>(() => {
  const all: MenuGroup[] = [
    {
      items: [
        { name: '知识库管理', path: '/knowledge', icon: 'Folder', roles: ['admin', 'manager', 'viewer'] as Role[] },
        { name: '智能问答', path: '/qa', icon: 'ChatDotSquare', roles: ['admin', 'manager', 'viewer'] as Role[] },
        { name: '数据统计', path: '/dashboard', icon: 'DataLine', roles: ['admin', 'manager'] as Role[] },
      ],
    },
    {
      label: '质量保障',
      items: [
        { name: '评测看板', path: '/eval', icon: 'DataAnalysis', roles: ['admin', 'manager'] as Role[] },
      ],
    },
    {
      label: '系统设置',
      items: [
        { name: '用户管理', path: '/settings/users', icon: 'User', roles: ['admin'] as Role[] },
        { name: '租户管理', path: '/settings/tenants', icon: 'OfficeBuilding', roles: ['admin'] as Role[] },
        { name: 'Prompt 模板', path: '/settings/prompts', icon: 'EditPen', roles: ['admin'] as Role[] },
        { name: '操作日志', path: '/settings/logs', icon: 'Notebook', roles: ['admin'] as Role[] },
      ],
    },
  ]
  return all
    .map(g => ({
      ...g,
      items: g.items.filter(i => (i.roles as string[]).includes(role.value)),
    }))
    .filter(g => g.items.length > 0)
})

function isActive(path: string) {
  return route.path === path || route.path.startsWith(path + '/')
}
</script>

<template>
  <aside class="app-sidebar" :class="{ collapsed }">
    <div class="sidebar-logo">
      <div class="logo-icon">R</div>
      <span v-show="!collapsed">RAG Assistant</span>
    </div>
    <nav class="sidebar-menu">
      <template v-for="(group, gi) in menus" :key="gi">
        <div v-if="group.label" class="menu-label" v-show="!collapsed">{{ group.label }}</div>
        <el-tooltip
          v-for="item in group.items"
          :key="item.name"
          :content="item.name"
          :disabled="!collapsed"
          placement="right"
          :show-after="300"
        >
          <router-link
            :to="item.path"
            class="menu-item"
            :class="{ active: isActive(item.path) }"
          >
            <el-icon class="menu-icon"><component :is="item.icon" /></el-icon>
            <span v-show="!collapsed">{{ item.name }}</span>
          </router-link>
        </el-tooltip>
        <div v-if="gi < menus.length - 1" class="menu-divider" />
      </template>
    </nav>
  </aside>
</template>
