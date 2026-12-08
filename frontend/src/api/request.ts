import axios from 'axios'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import router from '@/router'

const http = axios.create({
  // 默认相对路径：dev 走 vite proxy，生产走同域反代，避免写死 localhost
  baseURL: import.meta.env.VITE_API_BASE || '',
  timeout: 60000,
})

http.interceptors.request.use((config) => {
  const auth = useAuthStore()
  // 阶段 1 之后后端只认 JWT，X-User-ID 已被彻底忽略
  if (auth.token) {
    config.headers.Authorization = `Bearer ${auth.token}`
  }
  return config
})

/** 401 只处理一次，避免并发请求弹出一串相同提示 */
let redirecting = false

function handleUnauthorized(): void {
  useAuthStore().logout()
  if (redirecting) return
  redirecting = true

  const current = router.currentRoute.value
  const redirect = current.path === '/login' ? undefined : current.fullPath
  router
    .replace({ path: '/login', query: redirect ? { redirect } : undefined })
    .finally(() => {
      redirecting = false
    })
}

http.interceptors.response.use(
  (res) => res.data,
  (err) => {
    const status = err.response?.status
    const data = err.response?.data

    if (status === 401) {
      // 登录接口的 401 是「密码错」，不是会话过期，不能触发跳转
      if (err.config?.url?.includes('/api/auth/login')) {
        ElMessage.error(data?.detail || '用户名或密码错误')
      } else {
        ElMessage.warning('登录已过期，请重新登录')
        handleUnauthorized()
      }
      return Promise.reject(err)
    }

    if (status === 422) {
      // FastAPI 校验错误 detail 是数组，逐条拼成「字段: 原因」
      const detail = data?.detail
      const msg = Array.isArray(detail)
        ? detail
            .map((d: { loc?: (string | number)[]; msg?: string }) => {
              const field = (d.loc ?? []).filter((x) => x !== 'body').join('.')
              return field ? `${field}: ${d.msg}` : String(d.msg ?? '')
            })
            .join('；')
        : detail || '参数校验失败'
      ElMessage.error(msg)
    } else if (status === 403) {
      ElMessage.error(`权限不足: ${data?.detail || '当前角色无权执行此操作'}`)
    } else if (status === 404) {
      ElMessage.warning(data?.detail || '资源不存在')
    } else if (status && status >= 500) {
      ElMessage.error(`服务器错误: ${data?.detail || status}`)
    } else if (!err.response) {
      ElMessage.error('网络连接失败，请检查后端服务是否启动')
    }

    return Promise.reject(err)
  },
)

export default http
