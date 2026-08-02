import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type { Role } from '@/utils/permission'

export interface UserInfo {
  userId: string
  name: string
  role: Role
  department: string
}

export const useAuthStore = defineStore('auth', () => {
  const user = ref<UserInfo>({
    userId: 'admin',
    name: '管理员',
    role: 'admin',
    department: '技术部',
  })

  const isAdmin = computed(() => user.value.role === 'admin')
  const isManager = computed(() => user.value.role === 'manager')
  const isViewer = computed(() => user.value.role === 'viewer')

  // 开发阶段快速切换角色
  function switchRole(userId: string) {
    const demoUsers: Record<string, UserInfo> = {
      admin:    { userId: 'admin',    name: '管理员', role: 'admin',   department: '技术部' },
      zhangsan: { userId: 'zhangsan', name: '张三',   role: 'manager', department: '市场部' },
      lisi:     { userId: 'lisi',     name: '李四',   role: 'viewer',  department: '研发部' },
    }
    const found = demoUsers[userId]
    if (found) user.value = found
  }

  return { user, isAdmin, isManager, isViewer, switchRole }
})
