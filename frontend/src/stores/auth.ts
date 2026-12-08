import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type { Role } from '@/utils/permission'
import http from '@/api/request'

export interface UserInfo {
  userId: string
  name: string
  role: Role
  department: string
}

/** 后端返回的用户字段（下划线命名） */
interface RawUser {
  user_id: string
  name: string
  role: Role
  department: string
}

function toUserInfo(raw: RawUser): UserInfo {
  return {
    userId: raw.user_id,
    name: raw.name,
    role: raw.role,
    department: raw.department ?? '',
  }
}

/**
 * 鉴权状态。
 *
 * 安全取舍：
 *  - token 落 localStorage 是为了「刷新不掉线」，代价是 XSS 可读。
 *    生产环境应改为 httpOnly + SameSite cookie 下发，前端不接触 token。
 *    当前为本地演示 / 面试展示，已在该文件与 docs/DECISIONS.md 标注。
 *  - role 永远以服务端 /api/auth/me 为准，前端不做提权假设。
 */
export const useAuthStore = defineStore(
  'auth',
  () => {
    const token = ref('')
    // 未登录就是 null —— 不再伪造一个 admin 兜底（原实现会静默提权）
    const user = ref<UserInfo | null>(null)

    const isLoggedIn = computed(() => Boolean(token.value))
    const isAdmin = computed(() => user.value?.role === 'admin')
    const isManager = computed(() => user.value?.role === 'manager')
    const isViewer = computed(() => user.value?.role === 'viewer')
    const role = computed<Role>(() => user.value?.role ?? 'viewer')

    /** 登录：form-urlencoded（后端用 OAuth2PasswordRequestForm） */
    async function login(username: string, password: string): Promise<void> {
      const body = new URLSearchParams()
      body.append('username', username)
      body.append('password', password)

      const res = (await http.post('/api/auth/login', body, {
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      })) as { access_token: string; token_type: string; user: RawUser }

      token.value = res.access_token
      user.value = toUserInfo(res.user)
    }

    /** 校验 token 仍有效并刷新用户信息（后端改了角色能跟上） */
    async function fetchMe(): Promise<UserInfo> {
      const res = (await http.get('/api/auth/me')) as { code: number; data: RawUser }
      user.value = toUserInfo(res.data)
      return user.value
    }

    function logout(): void {
      token.value = ''
      user.value = null
    }

    return {
      token,
      user,
      role,
      isLoggedIn,
      isAdmin,
      isManager,
      isViewer,
      login,
      fetchMe,
      logout,
    }
  },
  {
    // 只持久化 token 与 user；其余是计算属性，不落盘
    persist: true,
  },
)
