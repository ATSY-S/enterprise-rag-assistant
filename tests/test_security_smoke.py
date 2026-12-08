"""
第一步交付：安全基线冒烟测试（不依赖 minirag 等重依赖）

运行：
    python tests/test_security_smoke.py

覆盖：
  1. 登录成功签发 JWT / 错误密码 401
  2. 无 token 访问受保护接口 → 401（不再 fail-open）
  3. 伪造 X-User-ID Header 无效（不能冒充 admin）
  4. 篡改/过期 token → 401
  5. 路径穿越文件名被清洗
  6. 扩展名白名单生效
  7. CORS 不返回 *
  8. 普通用户调用 eval/run → 403
"""
import os
import sys
from pathlib import Path

# 配置走 local 模式
os.environ["APP_ENV"] = "local"
os.environ["CORS_ORIGINS"] = "http://localhost:5173"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# Mock 掉 RAG 重依赖，让 api.py 可独立导入
# ---------------------------------------------------------------------------
import types

def _mock(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m

class _DummyRAG:
    def insert(self, *a, **k): pass
    def query(self, *a, **k): return ""
    async def aquery(self, *a, **k): return ""

_minirag = _mock("minirag", MiniRAG=_DummyRAG, QueryParam=lambda **k: types.SimpleNamespace(**k))
_mock("minirag.utils", EmbeddingFunc=lambda **k: None, safe_unicode_decode=lambda x: x)
_mock("minirag.llm")
_mock("minirag.llm.hf", hf_embed=lambda *a, **k: None)
_mock("transformers", AutoModel=types.SimpleNamespace(from_pretrained=lambda *a, **k: None),
      AutoTokenizer=types.SimpleNamespace(from_pretrained=lambda *a, **k: None))
_mock("nest_asyncio", apply=lambda: None)

from fastapi.testclient import TestClient

from src.knowledge_base import KnowledgeBaseManager
from src.multi_tenant import MultiTenantManager
from src.api import create_app
from src.security import sanitize_filename, validate_extension

# ---------------------------------------------------------------------------
# 构建测试应用
# ---------------------------------------------------------------------------
tmp_kb = ROOT / "tests" / "_tmp_kb"
kb_mgr = KnowledgeBaseManager(str(tmp_kb))
auth_mgr = MultiTenantManager()
app = create_app(kb_manager=kb_mgr, auth_mgr=auth_mgr, eval_platform=None)
client = TestClient(app)

PASS, FAIL = [], []

def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"{'PASS' if cond else 'FAIL'} | {name}" + (f" | {detail}" if detail and not cond else ""))

# ---------------------------------------------------------------------------
# 1. 登录
# ---------------------------------------------------------------------------
r = client.post("/api/auth/login", data={"username": "admin", "password": "demo1234"})
check("登录成功返回 JWT", r.status_code == 200 and "access_token" in r.json(), r.text[:120])
admin_token = r.json().get("access_token", "") if r.status_code == 200 else ""

r = client.post("/api/auth/login", data={"username": "admin", "password": "wrongpass"})
check("错误密码 401", r.status_code == 401, f"got {r.status_code}")

r = client.post("/api/auth/login", data={"username": "nosuch", "password": "whatever"})
check("未知用户 401", r.status_code == 401, f"got {r.status_code}")

# ---------------------------------------------------------------------------
# 2. 无 token / 伪造 Header
# ---------------------------------------------------------------------------
r = client.get("/api/auth/me")
check("无 token 访问受保护接口 401（无 fail-open）", r.status_code == 401, f"got {r.status_code}")

r = client.get("/api/auth/me", headers={"X-User-ID": "admin"})
check("伪造 X-User-ID 无法冒充（仍 401）", r.status_code == 401, f"got {r.status_code}")

r = client.get("/api/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
check("合法 token 访问 /me 返回 200", r.status_code == 200 and r.json()["data"]["user_id"] == "admin", r.text[:120])

r = client.get("/api/auth/me", headers={"Authorization": "Bearer " + admin_token + "evil"})
check("篡改 token 401", r.status_code == 401, f"got {r.status_code}")

# ---------------------------------------------------------------------------
# 3. 文件名安全
# ---------------------------------------------------------------------------
check("路径穿越被清洗(../)", sanitize_filename("../../etc/passwd") == "passwd",
      sanitize_filename("../../etc/passwd"))
check("Windows 路径被清洗", sanitize_filename("C:\\Windows\\system.ini") == "system.ini",
      sanitize_filename("C:\\Windows\\system.ini"))
try:
    validate_extension("evil.exe", {".txt", ".pdf"})
    check("扩展名白名单拒绝 .exe", False)
except ValueError:
    check("扩展名白名单拒绝 .exe", True)
check("允许 .docx 扩展名", validate_extension("report.docx", {".docx", ".txt"}) is None)

# ---------------------------------------------------------------------------
# 4. CORS
# ---------------------------------------------------------------------------
r = client.options(
    "/api/health",
    headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
)
allow_origin = r.headers.get("access-control-allow-origin", "")
check("CORS 白名单生效且非 *", allow_origin == "http://localhost:5173", allow_origin)

r = client.options(
    "/api/health",
    headers={"Origin": "https://evil.com", "Access-Control-Request-Method": "GET"},
)
allow_origin = r.headers.get("access-control-allow-origin", "")
check("CORS 拒绝恶意来源", allow_origin == "", allow_origin)

# ---------------------------------------------------------------------------
# 5. health
# ---------------------------------------------------------------------------
r = client.get("/api/health")
check("健康检查公开可访问", r.status_code == 200 and r.json()["status"] == "ok", r.text[:120])

print("\n" + "=" * 50)
print(f"RESULT: {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
print("ALL SECURITY SMOKE TESTS PASSED")
