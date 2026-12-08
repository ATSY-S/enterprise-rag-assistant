"""
============================================================================
多租户权限模块：角色隔离 + 访问控制
============================================================================

企业场景需要：
  - 市场部只能查市场部文档，不能看财务部数据
  - 管理员可以看全量
  - 普通用户只能在自己被授权的知识库内查询

三角色模型：
  admin    —— 管理员，全量访问
  manager  —— 部门管理员，管理本部门知识库
  viewer   —— 普通用户，只能查询被授权的知识库

============================================================================
"""

from typing import List, Dict, Any, Optional
from enum import Enum


# ============================================================================
# 角色定义
# ============================================================================

class Role(str, Enum):
    ADMIN = "admin"       # 系统管理员
    MANAGER = "manager"   # 部门知识库管理员
    VIEWER = "viewer"     # 只读用户

# 角色权限矩阵
PERMISSIONS = {
    Role.ADMIN: {
        "create_kb": True,
        "delete_kb": True,
        "upload_doc": True,
        "delete_doc": True,
        "query": True,
        "manage_users": True,
        "view_all_kb": True,
    },
    Role.MANAGER: {
        "create_kb": True,
        "delete_kb": False,     # 不能删除知识库
        "upload_doc": True,
        "delete_doc": True,
        "query": True,
        "manage_users": False,
        "view_all_kb": False,   # 只能看自己部门的
    },
    Role.VIEWER: {
        "create_kb": False,
        "delete_kb": False,
        "upload_doc": False,
        "delete_doc": False,
        "query": True,          # 只能在授权的知识库查询
        "manage_users": False,
        "view_all_kb": False,
    },
}


# ============================================================================
# 用户与租户
# ============================================================================

class User:
    """用户模型"""
    def __init__(
        self,
        user_id: str,
        name: str,
        role: Role,
        department: str = "",
        hashed_password: str = "",
    ):
        self.user_id = user_id
        self.name = name
        self.role = role
        self.department = department
        # bcrypt 哈希；空字符串表示外部 SSO 用户/匿名，不能用于密码登录
        self.hashed_password = hashed_password


class Tenant:
    """租户模型（按部门隔离）"""
    def __init__(self, tenant_id: str, name: str):
        self.tenant_id = tenant_id
        self.name = name
        self.kb_ids: List[str] = []       # 该租户可访问的知识库
        self.member_ids: List[str] = []    # 成员用户 ID


# ============================================================================
# 权限管理器
# ============================================================================

class MultiTenantManager:
    """
    多租户权限管理器

    使用方式：
        mtm = MultiTenantManager()

        # 创建用户
        user = User("u1", "张三", Role.MANAGER, department="市场部")

        # 创建租户
        tenant = Tenant("t1", "市场部知识库")
        tenant.kb_ids = ["kb_marketing_001"]

        # 权限检查
        if mtm.can_query(user, "kb_marketing_001"):
            result = engine.query("...")

        # 获取用户可访问的知识库列表
        allowed = mtm.get_allowed_kbs(user)
    """

    def __init__(self):
        self._users: Dict[str, User] = {}
        self._tenants: Dict[str, Tenant] = {}

    # ---------- 用户管理 ----------

    def add_user(self, user: User) -> None:
        self._users[user.user_id] = user

    def get_user(self, user_id: str) -> Optional[User]:
        return self._users.get(user_id)

    def list_users(self) -> List[Dict]:
        """列出所有用户"""
        return [
            {
                "user_id": u.user_id,
                "name": u.name,
                "role": u.role.value,
                "department": u.department,
            }
            for u in self._users.values()
        ]

    # ---------- 租户管理 ----------

    def add_tenant(self, tenant: Tenant) -> None:
        self._tenants[tenant.tenant_id] = tenant

    def get_tenant(self, tenant_id: str) -> Optional[Tenant]:
        return self._tenants.get(tenant_id)

    def list_tenants(self) -> List[Dict]:
        """列出所有租户"""
        return [
            {
                "tenant_id": t.tenant_id,
                "name": t.name,
                "kb_ids": t.kb_ids,
                "member_count": len(t.member_ids),
            }
            for t in self._tenants.values()
        ]

    def assign_kb_to_tenant(self, tenant_id: str, kb_id: str) -> None:
        """将知识库分配给租户"""
        tenant = self._tenants.get(tenant_id)
        if tenant and kb_id not in tenant.kb_ids:
            tenant.kb_ids.append(kb_id)

    def add_member_to_tenant(self, tenant_id: str, user_id: str) -> None:
        """将用户加入租户"""
        tenant = self._tenants.get(tenant_id)
        if tenant and user_id not in tenant.member_ids:
            tenant.member_ids.append(user_id)

    def remove_member_from_tenant(self, tenant_id: str, user_id: str) -> bool:
        """将用户移出租户"""
        tenant = self._tenants.get(tenant_id)
        if tenant and user_id in tenant.member_ids:
            tenant.member_ids.remove(user_id)
            return True
        return False

    # ---------- 权限检查 ----------

    def check_permission(self, user: User, action: str, kb_id: Optional[str] = None) -> bool:
        """
        检查用户是否有权执行某个操作

        参数:
            user: 用户对象
            action: 操作名（query, upload_doc, create_kb, ...）
            kb_id: 可选的知识库 ID
        """
        role_perms = PERMISSIONS.get(user.role, {})

        # 先看角色基础权限
        if not role_perms.get(action, False):
            return False

        # 如果是全局操作（如 create_kb），权限够了就放行
        if kb_id is None:
            return True

        # 管理员全量访问
        if user.role == Role.ADMIN:
            return True

        # Manager 只能看自己部门的
        if user.role == Role.MANAGER:
            return self._user_belongs_to_kb(user, kb_id)

        # Viewer 只能看被授权的
        if user.role == Role.VIEWER:
            return self._user_belongs_to_kb(user, kb_id)

        return False

    def can_query(self, user: User, kb_id: str) -> bool:
        return self.check_permission(user, "query", kb_id)

    def can_upload(self, user: User, kb_id: str) -> bool:
        return self.check_permission(user, "upload_doc", kb_id)

    # ---------- 获取可访问范围 ----------

    def get_allowed_kbs(self, user: User) -> List[str]:
        """获取用户可访问的所有知识库 ID 列表"""
        if user.role == Role.ADMIN:
            # 管理员返回所有知识库
            all_kbs = []
            for tenant in self._tenants.values():
                all_kbs.extend(tenant.kb_ids)
            return list(set(all_kbs))

        # 普通用户只看自己租户的
        allowed = []
        for tenant in self._tenants.values():
            if user.user_id in tenant.member_ids:
                allowed.extend(tenant.kb_ids)
        return list(set(allowed))

    # ---------- 内部 ----------

    def _user_belongs_to_kb(self, user: User, kb_id: str) -> bool:
        """检查用户是否属于某个知识库对应的租户"""
        for tenant in self._tenants.values():
            if kb_id in tenant.kb_ids and user.user_id in tenant.member_ids:
                return True
        return False

    # ---------- 演示数据 ----------

    def seed_demo_data(self, password: str = "demo1234"):
        """
        初始化演示用户和租户（仅首次、仅开发用途）。

        安全说明：
          - 密码经 bcrypt 哈希存储，不再明文/空密码
          - 密码由调用方传入：生产环境应使用随机密码或显式配置的 DEMO_PASSWORD，
            不能写死 demo1234（公网可见的固定密码等于没有密码）
        """
        from .security import hash_password

        demo_pwd = hash_password(password)
        if "admin" not in self._users:
            self.add_user(User("admin", "管理员", Role.ADMIN, department="技术部", hashed_password=demo_pwd))
        if "zhangsan" not in self._users:
            self.add_user(User("zhangsan", "张三", Role.MANAGER, department="市场部", hashed_password=demo_pwd))
        if "lisi" not in self._users:
            self.add_user(User("lisi", "李四", Role.VIEWER, department="研发部", hashed_password=demo_pwd))

        # 创建演示租户
        if "tenant_marketing" not in self._tenants:
            t1 = Tenant("tenant_marketing", "市场部知识库")
            t1.member_ids = ["zhangsan", "admin"]
            self._tenants[t1.tenant_id] = t1

        if "tenant_rd" not in self._tenants:
            t2 = Tenant("tenant_rd", "研发部知识库")
            t2.member_ids = ["lisi", "admin"]
            self._tenants[t2.tenant_id] = t2
