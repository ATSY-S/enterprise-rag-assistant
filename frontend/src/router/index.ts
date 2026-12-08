import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import type { Role } from '@/utils/permission'

const ALL_ROLES: Role[] = ['admin', 'manager', 'viewer']

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/auth/LoginPage.vue'),
    meta: { title: '登录', public: true },
  },
  {
    path: '/',
    redirect: '/knowledge',
  },
  {
    path: '/knowledge',
    name: 'knowledge',
    component: () => import('@/views/knowledge/KnowledgeList.vue'),
    meta: { title: '知识库管理', roles: ALL_ROLES },
  },
  {
    path: '/knowledge/:id',
    name: 'knowledge-detail',
    component: () => import('@/views/knowledge/KnowledgeDetail.vue'),
    meta: { title: '文档管理', roles: ALL_ROLES },
  },
  {
    path: '/qa',
    name: 'qa',
    component: () => import('@/views/qa/QAPage.vue'),
    meta: { title: '智能问答', roles: ALL_ROLES },
  },
  {
    path: '/dashboard',
    name: 'dashboard',
    component: () => import('@/views/Dashboard.vue'),
    meta: { title: '数据统计', roles: ['admin', 'manager'] },
  },
  {
    path: '/eval',
    name: 'eval',
    component: () => import('@/views/eval/EvalDashboard.vue'),
    meta: { title: '评测看板', roles: ['admin', 'manager'] },
  },
  {
    path: '/settings/prompts',
    name: 'settings-prompts',
    component: () => import('@/views/settings/PromptManagement.vue'),
    meta: { title: 'Prompt 模板', roles: ['admin'] },
  },
  {
    path: '/settings/logs',
    name: 'settings-logs',
    component: () => import('@/views/settings/OperationLogs.vue'),
    meta: { title: '操作日志', roles: ['admin'] },
  },
  {
    path: '/settings/users',
    name: 'settings-users',
    component: () => import('@/views/settings/UserManagement.vue'),
    meta: { title: '用户管理', roles: ['admin'] },
  },
  {
    path: '/settings/tenants',
    name: 'settings-tenants',
    component: () => import('@/views/settings/TenantManagement.vue'),
    meta: { title: '租户管理', roles: ['admin'] },
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFound.vue'),
    meta: { title: '页面不存在', roles: ALL_ROLES },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

/** 各角色的默认落地页：越权时回到「自己能看的第一个页面」 */
const HOME_BY_ROLE: Record<Role, string> = {
  admin: '/knowledge',
  manager: '/knowledge',
  viewer: '/knowledge',
}

router.beforeEach(async (to) => {
  document.title = to.meta.title ? `${to.meta.title} · Enterprise RAG` : 'Enterprise RAG'

  const auth = useAuthStore()

  // 公开页：已登录就别再看登录页了
  if (to.meta.public) {
    if (to.name === 'login' && auth.isLoggedIn) {
      return { path: HOME_BY_ROLE[auth.role] }
    }
    return true
  }

  // 未登录（或 token 已清）→ 登录页，并记住想去的地址
  if (!auth.isLoggedIn) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }

  // 有 token 但没用户信息（极端情况，如手动清库）→ 补一次 /api/auth/me
  if (!auth.user) {
    try {
      await auth.fetchMe()
    } catch {
      auth.logout()
      return { path: '/login', query: { redirect: to.fullPath } }
    }
  }

  const allowed = (to.meta.roles as Role[] | undefined) ?? []
  if (allowed.length > 0 && !allowed.includes(auth.role)) {
    // 越权不静默吞掉：明确告知用户为什么被弹走
    const fallback = HOME_BY_ROLE[auth.role]
    if (to.path !== fallback) {
      return { path: fallback, query: { denied: '1' } }
    }
  }

  return true
})

export default router
