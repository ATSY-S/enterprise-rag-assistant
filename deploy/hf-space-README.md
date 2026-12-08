---
title: Enterprise RAG Assistant
emoji: 📚
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 8000
pinned: false
---

# 用法

把本文件内容替换掉 Space 仓库里的 `README.md`（前 9 行 frontmatter 必须保留在最顶部，
HF 靠它识别这是 Docker Space 以及容器监听哪个端口）。

然后按 `docs/DEPLOY.md` 第 4.4 节配好 Secrets：

- `OPENAI_API_KEY`（secret）
- `JWT_SECRET`（secret，32 位以上随机串）
- `DEMO_PASSWORD`（secret，演示账号密码；不设会每次重启生成随机密码并打印在日志里）
- `OPENAI_API_BASE` = `https://api.deepseek.com/v1`
- `APP_ENV` = `production`
- `RERANK_ALLOWED` = `false`

演示账号：`admin` / `zhangsan`(部门经理) / `lisi`(普通员工)，密码见 `DEMO_PASSWORD`。
