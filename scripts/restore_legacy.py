"""
把 A1_audit 里的扁平备份（frontend__src__views__qa__QAPage.vue）
还原成可运行的目录结构（frontend/src/views/qa/QAPage.vue）。

扁平命名规则：路径分隔符被替换成 "__"，所以还原时按 "__" 切分，
倒数第一段是文件名，其余是目录。特例：src____init__.py = src/__init__.py。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

# 一次性历史恢复工具：输入是旧版扁平备份目录，不在本仓库里。
# 早先写死了 C:\Users\...\2026-11-11-16-02-55\A1_audit，项目一旦搬到别的盘就全废。
# 改成「环境变量优先，默认取项目同级目录」，位置自由。
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_WORKSPACE = _PROJECT_ROOT.parent

SRC = Path(os.environ.get("LEGACY_SRC") or (_WORKSPACE / "A1_audit"))
DST = Path(os.environ.get("LEGACY_DST") or (_WORKSPACE / "A1_legacy"))

# 需要还原的扁平文件（目录结构直接写死，避免猜错）
LAYOUT = {
    "README.md": "README.md",
    ".env": ".env",
    "main.py": "main.py",
    "requirements.txt": "requirements.txt",
    "render.yaml": "render.yaml",
    "start.bat": "start.bat",
    "启动说明.md": "启动说明.md",
    "docs__DECISIONS.md": "docs/DECISIONS.md",
    "docs__INTERVIEW_QA.md": "docs/INTERVIEW_QA.md",
    "src____init__.py": "src/__init__.py",
    "src__api.py": "src/api.py",
    "src__engine.py": "src/engine.py",
    "src__eval_platform.py": "src/eval_platform.py",
    "src__faithfulness.py": "src/faithfulness.py",
    "src__hybrid_search.py": "src/hybrid_search.py",
    "src__knowledge_base.py": "src/knowledge_base.py",
    "src__multi_tenant.py": "src/multi_tenant.py",
    "tests__test_engine.py": "tests/test_engine.py",
    "frontend__package.json": "frontend/package.json",
    "frontend__vite.config.ts": "frontend/vite.config.ts",
    "frontend__src__App.vue": "frontend/src/App.vue",
    "frontend__src__main.ts": "frontend/src/main.ts",
    "frontend__src__style.css": "frontend/src/style.css",
    "frontend__src__api__knowledge.ts": "frontend/src/api/knowledge.ts",
    "frontend__src__api__request.ts": "frontend/src/api/request.ts",
    "frontend__src__components__Layout__SideMenu.vue": "frontend/src/components/Layout/SideMenu.vue",
    "frontend__src__components__Layout__TopBar.vue": "frontend/src/components/Layout/TopBar.vue",
    "frontend__src__router__index.ts": "frontend/src/router/index.ts",
    "frontend__src__stores__auth.ts": "frontend/src/stores/auth.ts",
    "frontend__src__utils__permission.ts": "frontend/src/utils/permission.ts",
    "frontend__src__views__Dashboard.vue": "frontend/src/views/Dashboard.vue",
    "frontend__src__views__eval__EvalDashboard.vue": "frontend/src/views/eval/EvalDashboard.vue",
    "frontend__src__views__knowledge__KnowledgeDetail.vue": "frontend/src/views/knowledge/KnowledgeDetail.vue",
    "frontend__src__views__knowledge__KnowledgeList.vue": "frontend/src/views/knowledge/KnowledgeList.vue",
    "frontend__src__views__qa__QAPage.vue": "frontend/src/views/qa/QAPage.vue",
    "frontend__src__views__settings__OperationLogs.vue": "frontend/src/views/settings/OperationLogs.vue",
    "frontend__src__views__settings__PromptManagement.vue": "frontend/src/views/settings/PromptManagement.vue",
    "frontend__src__views__settings__TenantManagement.vue": "frontend/src/views/settings/TenantManagement.vue",
    "frontend__src__views__settings__UserManagement.vue": "frontend/src/views/settings/UserManagement.vue",
}


def main() -> None:
    missing = []
    for src_name, rel in LAYOUT.items():
        src = SRC / src_name
        if not src.exists():
            missing.append(src_name)
            continue
        dst = DST / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # 旧版前端缺 index.html / tsconfig / public，从新版复制一份最小外壳，
    # 只补「构建脚手架」，不碰任何业务代码
    shell = _PROJECT_ROOT / "frontend"
    for name in ("index.html", "tsconfig.json", "tsconfig.app.json", "tsconfig.node.json"):
        s = shell / name
        if s.exists():
            shutil.copy2(s, DST / "frontend" / name)
    pub = shell / "public"
    if pub.exists():
        shutil.copytree(pub, DST / "frontend" / "public", dirs_exist_ok=True)

    total = sum(1 for _ in DST.rglob("*") if _.is_file())
    print(f"还原完成：{total} 个文件 → {DST}")
    if missing:
        print("缺失（源包里就没有）:", missing)


if __name__ == "__main__":
    main()
