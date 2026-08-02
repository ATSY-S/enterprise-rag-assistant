import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import type { Role } from '@/utils/permission'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    redirect: '/knowledge',
  },
  {
    path: '/knowledge',
    name: 'knowledge',
    component: () => import('@/views/knowledge/KnowledgeList.vue'),
    meta: { title: '知识库管理', roles: ['admin', 'manager', 'viewer'] as Role[] },
  },
  {
    path: '/knowledge/:id',
    name: 'knowledge-detail',
    component: () => import('@/views/knowledge/KnowledgeDetail.vue'),
    meta: { title: '文档管理', roles: ['admin', 'manager', 'viewer'] as Role[] },
  },
  {
    path: '/qa',
    name: 'qa',
    component: () => import('@/views/qa/QAPage.vue'),
    meta: { title: '智能问答', roles: ['admin', 'manager', 'viewer'] as Role[] },
  },
  {
    path: '/dashboard',
    name: 'dashboard',
    component: () => import('@/views/Dashboard.vue'),
    meta: { title: '数据统计', roles: ['admin', 'manager'] as Role[] },
  },
  {
    path: '/eval',
    name: 'eval',
    component: () => import('@/views/eval/EvalDashboard.vue'),
    meta: { title: '评测看板', roles: ['admin', 'manager'] as Role[] },
  },
  {
    path: '/settings/prompts',
    name: 'settings-prompts',
    component: () => import('@/views/settings/PromptManagement.vue'),
    meta: { title: 'Prompt 模板', roles: ['admin'] as Role[] },
  },
  {
    path: '/settings/logs',
    name: 'settings-logs',
    component: () => import('@/views/settings/OperationLogs.vue'),
    meta: { title: '操作日志', roles: ['admin'] as Role[] },
  },
  {
    path: '/settings/users',
    name: 'settings-users',
    component: () => import('@/views/settings/UserManagement.vue'),
    meta: { title: '用户管理', roles: ['admin'] as Role[] },
  },
  {
    path: '/settings/tenants',
    name: 'settings-tenants',
    component: () => import('@/views/settings/TenantManagement.vue'),
    meta: { title: '租户管理', roles: ['admin'] as Role[] },
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFound.vue'),
    meta: { roles: ['admin', 'manager', 'viewer'] as Role[] },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach((to, _from, next) => {
  document.title = (to.meta.title as string) || 'Enterprise RAG Assistant'

  const auth = useAuthStore()
  const role = auth.user?.role || 'viewer'
  const allowed = (to.meta.roles as Role[]) || []

  if (allowed.length > 0 && !allowed.includes(role)) {
    next({ path: '/knowledge', replace: true })
  } else {
    next()
  }
})

export default router
