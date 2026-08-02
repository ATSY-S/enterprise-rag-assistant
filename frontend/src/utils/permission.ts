/**
 * 前端权限判断工具
 */

export type Role = 'admin' | 'manager' | 'viewer'

/** 角色 → 可访问的路由名列表 */
const ROLE_ROUTES: Record<Role, string[]> = {
  admin:    ['dashboard', 'knowledge', 'knowledge-detail', 'qa', 'eval', 'settings-users', 'settings-tenants', 'settings-prompts', 'settings-logs'],
  manager:  ['knowledge', 'knowledge-detail', 'qa', 'eval'],
  viewer:   ['knowledge', 'knowledge-detail', 'qa'],
}

/** 判断某个角色是否有权访问某个路由 */
export function canAccessRoute(role: Role, routeName: string): boolean {
  return ROLE_ROUTES[role]?.includes(routeName) ?? false
}

/** 判断某个角色是否有权执行某个操作 */
export function canDo(role: Role, action: string): boolean {
  const permissions: Record<string, Role[]> = {
    create_kb:    ['admin', 'manager'],
    delete_kb:    ['admin'],
    upload_doc:   ['admin', 'manager'],
    delete_doc:   ['admin', 'manager'],
    manage_users: ['admin'],
    view_eval:    ['admin', 'manager'],
    run_eval:     ['admin', 'manager'],
  }
  return permissions[action]?.includes(role) ?? false
}

/** 当前用户信息 */
export interface CurrentUser {
  userId: string
  name: string
  role: Role
  department: string
}
