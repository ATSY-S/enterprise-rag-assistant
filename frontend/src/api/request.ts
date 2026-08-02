import axios from 'axios'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

const http = axios.create({
  baseURL: import.meta.env.VITE_API_BASE || 'http://localhost:8000',
  timeout: 60000,
})

http.interceptors.request.use((config) => {
  const auth = useAuthStore()
  if (auth.user) {
    config.headers['X-User-ID'] = auth.user.userId
  }
  return config
})

http.interceptors.response.use(
  (res) => res.data,
  (err) => {
    const msg = err.response?.data?.detail || '请求失败'
    if (err.response?.status === 403) {
      ElMessage.error(`权限不足: ${msg}`)
    } else if (err.response?.status === 404) {
      ElMessage.warning(msg)
    } else if (err.response?.status >= 500) {
      ElMessage.error(`服务器错误: ${msg}`)
    } else if (!err.response) {
      ElMessage.error('网络连接失败，请检查后端服务是否启动')
    }
    return Promise.reject(err)
  }
)

export default http
