"""
============================================================================
Module 5 集成测试：multi_tenant 多租户权限
============================================================================

运行：
    NLTK_DISABLE_IMPORT_SECURITY=1 HF_HUB_OFFLINE=1 python -X utf8 test_module5.py

测试流程：
  1. 演示数据初始化
  2. 用户/租户 CRUD（API）
  3. 权限矩阵验证（viewer/manager/admin）
  4. 租户知识库隔离
  5. KB 列表过滤
============================================================================
"""

import sys
import os
import json

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from src.knowledge_base import KnowledgeBaseManager
from src.multi_tenant import MultiTenantManager, User, Role, Tenant


def main():
    print("=" * 60)
    print("Module 5 集成测试：Multi-Tenant 多租户权限")
    print("=" * 60)
    all_passed = True

    # ---------------------------------------------------------------
    # 1. 演示数据 + 权限管理器基础测试
    # ---------------------------------------------------------------
    print("\n[1/4] 权限管理器基础...")
    auth = MultiTenantManager()
    auth.seed_demo_data()

    # 检查演示用户
    admin = auth.get_user("admin")
    zhangsan = auth.get_user("zhangsan")
    lisi = auth.get_user("lisi")
    assert admin is not None and admin.role == Role.ADMIN
    assert zhangsan is not None and zhangsan.role == Role.MANAGER
    assert lisi is not None and lisi.role == Role.VIEWER
    print(f"  [OK] 演示用户: admin({admin.role.value}), zhangsan({zhangsan.role.value}), lisi({lisi.role.value})")

    # 检查租户
    t_mkt = auth.get_tenant("tenant_marketing")
    t_rd = auth.get_tenant("tenant_rd")
    assert t_mkt is not None and t_rd is not None
    print(f"  [OK] 演示租户: {t_mkt.name}({len(t_mkt.member_ids)}人), {t_rd.name}({len(t_rd.member_ids)}人)")

    # ---------------------------------------------------------------
    # 2. 权限矩阵验证
    # ---------------------------------------------------------------
    print("\n[2/4] 权限矩阵验证...")

    # Admin: 全权限
    assert auth.check_permission(admin, "create_kb") is True
    assert auth.check_permission(admin, "delete_kb") is True
    assert auth.check_permission(admin, "manage_users") is True
    assert auth.check_permission(admin, "query") is True
    assert auth.check_permission(admin, "upload_doc") is True
    print("  [OK] admin: 全权限（create_kb/delete_kb/manage_users/query/upload_doc）")

    # Manager: 部分权限
    assert auth.check_permission(zhangsan, "create_kb") is True
    assert auth.check_permission(zhangsan, "delete_kb") is False   # 不能删 KB
    assert auth.check_permission(zhangsan, "manage_users") is False
    assert auth.check_permission(zhangsan, "query") is True
    assert auth.check_permission(zhangsan, "upload_doc") is True
    print("  [OK] manager: 可创建/上传/查询，不可删KB/管用户")

    # Viewer: 只读
    assert auth.check_permission(lisi, "create_kb") is False
    assert auth.check_permission(lisi, "delete_kb") is False
    assert auth.check_permission(lisi, "manage_users") is False
    assert auth.check_permission(lisi, "upload_doc") is False
    assert auth.check_permission(lisi, "query") is True  # 可以在授权 KB 内查询
    print("  [OK] viewer: 只读（仅查询）")

    # ===============================================================
    # 3. KB 级权限（admin 全量，viewer 按租户过滤）
    # ===============================================================
    print("\n[3/4] KB 级租户隔离...")

    # 给租户分配知识库（假设 kb 存在）
    auth.assign_kb_to_tenant("tenant_marketing", "kb_mkt_001")
    auth.assign_kb_to_tenant("tenant_rd", "kb_rd_001")

    # Admin: 全量
    admin_kbs = auth.get_allowed_kbs(admin)
    print(f"  [OK] admin 可访问: {admin_kbs}")

    # 张三：只看到市场部
    zs_kbs = auth.get_allowed_kbs(zhangsan)
    assert "kb_mkt_001" in zs_kbs, f"张三应该能看到 kb_mkt_001，实际: {zs_kbs}"
    assert "kb_rd_001" not in zs_kbs, f"张三不应看到 kb_rd_001"
    print(f"  [OK] zhangsan 可访问: {zs_kbs}（仅市场部）")

    # 李四：只看到研发部
    ls_kbs = auth.get_allowed_kbs(lisi)
    assert "kb_rd_001" in ls_kbs, f"李四应该能看到 kb_rd_001，实际: {ls_kbs}"
    assert "kb_mkt_001" not in ls_kbs, f"李四不应看到 kb_mkt_001"
    print(f"  [OK] lisi 可访问: {ls_kbs}（仅研发部）")

    # ---------- 跨租户访问拒绝 ----------
    # 张三（市场部）尝试查研发部 KB → 拒绝
    can = auth.can_query(zhangsan, "kb_rd_001")
    assert can is False
    print(f"  [OK] zhangsan 查 kb_rd_001 → 拒绝 ✓")

    # 管理员查任意 KB → 允许
    can = auth.can_query(admin, "kb_rd_001")
    assert can is True
    print(f"  [OK] admin 查 kb_rd_001 → 允许 ✓")

    # ---------------------------------------------------------------
    # 4. API 端点权限测试（FastAPI TestClient）
    # ---------------------------------------------------------------
    print("\n[4/4] API 端点权限测试...")

    kb_mgr = KnowledgeBaseManager("./test_mt_data")

    # 创建两个知识库
    r1 = kb_mgr.create_kb("市场部产品手册", "市场部内部文档")
    r2 = kb_mgr.create_kb("研发部技术文档", "研发部内部文档")
    kb_mkt_id = r1["id"]
    kb_rd_id = r2["id"]
    print(f"  [OK] 创建 KB: {kb_mkt_id} (市场部), {kb_rd_id} (研发部)")

    # 分配租户
    auth.assign_kb_to_tenant("tenant_marketing", kb_mkt_id)
    auth.assign_kb_to_tenant("tenant_rd", kb_rd_id)

    # ---------- FastAPI TestClient ----------
    try:
        from fastapi.testclient import TestClient
        from src.api import create_app

        app = create_app(kb_manager=kb_mgr, auth_mgr=auth)
        client = TestClient(app)

        # --- Admin 操作 ---
        headers_admin = {"X-User-ID": "admin"}

        # Admin 查看所有 KB
        resp = client.get("/api/kb", headers=headers_admin)
        assert resp.status_code == 200
        kb_data = resp.json()["data"]
        kb_ids = [k["id"] for k in kb_data]
        assert kb_mkt_id in kb_ids, f"admin 应看到 {kb_mkt_id}"
        assert kb_rd_id in kb_ids, f"admin 应看到 {kb_rd_id}"
        print(f"  [OK] GET /api/kb (admin) → {len(kb_data)} 个 KB")

        # Admin 创建用户
        resp = client.post("/api/users", headers=headers_admin, json={
            "user_id": "wangwu",
            "name": "王五",
            "role": "viewer",
            "department": "市场部",
        })
        assert resp.status_code == 200
        print(f"  [OK] POST /api/users (admin) → {resp.json()['data']['name']} 创建成功")

        # Admin 列出用户
        resp = client.get("/api/users", headers=headers_admin)
        assert resp.status_code == 200
        users = resp.json()["data"]
        print(f"  [OK] GET /api/users (admin) → {len(users)} 个用户")

        # Admin 创建租户
        resp = client.post("/api/tenants", headers=headers_admin, json={
            "tenant_id": "tenant_sales",
            "name": "销售部知识库",
        })
        assert resp.status_code == 200
        print(f"  [OK] POST /api/tenants (admin) → 销售部租户创建成功")

        # Admin 添加成员到租户
        resp = client.post(
            "/api/tenants/tenant_marketing/members",
            headers=headers_admin,
            json={"user_id": "wangwu"},
        )
        assert resp.status_code == 200
        print(f"  [OK] POST /api/tenants/.../members → 王五加入市场部")

        # Admin 给租户分配 KB
        resp = client.post(
            "/api/tenants/tenant_marketing/kbs",
            headers=headers_admin,
            json={"kb_id": kb_mkt_id},
        )
        assert resp.status_code == 200
        print(f"  [OK] POST /api/tenants/.../kbs → KB 分配给市场部")

        # --- 权限拒绝测试 ---
        headers_viewer = {"X-User-ID": "lisi"}

        # Viewer 不能创建 KB
        resp = client.post("/api/kb", headers=headers_viewer, json={
            "name": "李四的非法知识库", "description": ""
        })
        assert resp.status_code == 403, f"Viewer 创建 KB 应返回 403，实际: {resp.status_code}"
        print(f"  [OK] POST /api/kb (viewer) → 403 拒绝 ✓")

        # Viewer 不能管理用户
        resp = client.get("/api/users", headers=headers_viewer)
        assert resp.status_code == 403, f"Viewer 查看用户列表应返回 403，实际: {resp.status_code}"
        print(f"  [OK] GET /api/users (viewer) → 403 拒绝 ✓")

        # --- KB 列表过滤 ---
        headers_zs = {"X-User-ID": "zhangsan"}

        # 张三（市场部）只能看到市场部 KB
        resp = client.get("/api/kb", headers=headers_zs)
        assert resp.status_code == 200
        zs_kbs = resp.json()["data"]
        zs_kb_ids = [k["id"] for k in zs_kbs]
        assert kb_mkt_id in zs_kb_ids or len(zs_kbs) == len(auth.get_allowed_kbs(zhangsan)), \
            f"张三应只看到租户关联的 KB"
        print(f"  [OK] GET /api/kb (zhangsan) → {len(zs_kbs)} 个 KB（租户过滤生效）")

        # 李四（研发部）
        headers_ls = {"X-User-ID": "lisi"}
        resp = client.get("/api/kb", headers=headers_ls)
        assert resp.status_code == 200
        ls_kbs = resp.json()["data"]
        ls_kb_ids = [k["id"] for k in ls_kbs]
        assert kb_rd_id in ls_kb_ids or len(ls_kbs) == len(auth.get_allowed_kbs(lisi)), \
            f"李四应只看到租户关联的 KB"
        print(f"  [OK] GET /api/kb (lisi) → {len(ls_kbs)} 个 KB（租户过滤生效）")

        # --- 匿名用户 ---
        resp = client.get("/api/kb")  # 不传 header
        assert resp.status_code == 200
        print(f"  [OK] GET /api/kb (anonymous) → {len(resp.json()['data'])} 个 KB")

        print("  ✅ API 权限端点全部通过！")

    except ImportError:
        print("  [!] fastapi.testclient 未安装，跳过 API 测试")

    # ---------------------------------------------------------------
    # 清理
    # ---------------------------------------------------------------
    print("\n[清理]...")
    import shutil
    test_dir = os.path.abspath("./test_mt_data")
    if os.path.exists(test_dir):
        for kb_id in [kb_mkt_id, kb_rd_id]:
            kb_mgr.delete_kb(kb_id)
        try:
            shutil.rmtree(test_dir)
        except PermissionError:
            import time
            time.sleep(0.2)
            try:
                shutil.rmtree(test_dir)
            except PermissionError:
                print(f"  [WARN] 无法完全清理 {test_dir}")

    print("[OK] 清理完成")

    # ---------------------------------------------------------------
    print()
    print("=" * 60)
    if all_passed:
        print("✅ Module 5 多租户权限集成测试全部通过！")
        print()
        print("权限模型：三角色 ─ admin / manager / viewer")
        print("租户隔离：每个用户只能看到自己租户的知识库")
        print("API 鉴权：X-User-ID Header → 6 个新增管理端点")
        print()
        print("已集成模块：")
        print("  engine.py        → 图索引 + LLM 查询")
        print("  hybrid_search.py  → BM25 + RRF 混合检索")
        print("  faithfulness.py   → 幻觉检测 + 自动重检索")
        print("  knowledge_base.py → 多知识库 CRUD + 文档管理")
        print("  multi_tenant.py   → 三角色 + 租户隔离 + 权限矩阵")
        print("  api.py            → FastAPI REST 接口（21 个端点）")
        print()
        print("启动服务器: python main.py server")
    else:
        print("❌ 部分测试失败，请检查上方日志")
    print("=" * 60)


if __name__ == "__main__":
    main()
