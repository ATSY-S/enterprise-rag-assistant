# 部署手册

> 目标：把本机能跑的项目，变成一个别人点开就能用的链接。
> 结论先行：**用 Hugging Face Spaces（Docker SDK），单镜像单端口，免费 16GB 内存**。
> Render 免费层（512MB）跑不动这个项目，原因见下面的实测数据。

---

## 零、最快路径：临时公网链接（本机 + 隧道，5 分钟，零账号）

适合「现在就要发个链接给面试官看」，不需要 Docker、不需要平台账号、代码不用改。
代价：**你的电脑必须开着**，关掉窗口链接立即失效，域名每次重启都变。

```bash
# 1) 生产模式起服务（必须设强密码，见下方安全说明）
PORT=8000 APP_ENV=production DEMO_PASSWORD='换成你的强密码' SERVE_FRONTEND=true \
  ./.venv/Scripts/python.exe main.py server

# 2) 另开一个终端，建隧道（Windows 可直接双击 scripts/expose_public.bat）
./tools/cloudflared.exe tunnel --url http://127.0.0.1:8000 --no-autoupdate --protocol http2
# 输出里找 https://xxx-xxx-xxx.trycloudflare.com
```

### 为什么是 cloudflared，不是 ngrok / localhost.run

实测过，不是拍脑袋：

| 方案 | 结果 |
|---|---|
| **localhost.run**（免费 ssh 隧道） | 能连上，但免费层把请求延迟到 **59 秒**，1 分钟后就 `tunnel activity timeout` 断开。**不可用** |
| **ngrok** | 延迟正常，但要注册拿 authtoken；免费层每 40 连接/分钟限流，页面里资源一多就 429 |
| **cloudflared quick tunnel** | **零账号**，实测 `lax01` 节点往返 1.5s，静态资源约 100KB/s（受本机上行带宽限制，不是隧道限速），SSE 正常 |
| HF Spaces | 最稳，但要账号 + 构建 8~15 分钟（见第四节） |

`--protocol http2` 不是可选项：QUIC（UDP 7844）在国内网络常被 QoS，
不写这个参数会出现「连上了但一直 loading」，日志里停在 `Registered tunnel connection` 之后无响应。

### 安全：暴露公网前必须做的三件事

1. **改演示密码**：`DEMO_PASSWORD` 必须设，且不能是 `demo1234`。
   演示账号是 `admin`，用默认密码挂公网等于把管理后台送人。
   验证：`curl -X POST .../api/auth/login -d "username=admin&password=demo1234"` 必须返回 **401**。
2. **确认 `APP_ENV=production`**：local 模式下密码有默认值、错误信息更详细。
3. **演示完就关窗口**：隧道进程一停，链接立即 404，不会留在公网上。

### 已知限制（要提前跟对方说）

- 域名是随机的、每次启动都变，**不要印在简历上**；
- 首次打开约 3~6 秒（386KB gzip 的 JS 走 100KB/s 上行），之后有缓存会快；
- 电脑休眠 / 断网 → 链接失效。长期展示请走第四节的 HF Spaces。

---

## 一、为什么不是"随便找个免费平台"

这个项目不是普通的 CRUD 服务，它要在进程里加载一个中文向量模型。
内存实测（`python scripts/measure_memory.py`，可复现）：

| 阶段 | 累计工作集 | 本步增量 |
|------|-----------|---------|
| 空 Python 进程 | 23 MB | — |
| `import torch` | 201 MB | +178 MB |
| 加载 embedding 模型 | 414 MB | +212 MB |
| 加载知识库索引 | 442 MB | +29 MB |
| 实际服务运行（含 uvicorn/BM25/jieba） | **675 MB** | — |

再叠加交叉编码器重排模型（fp32 权重 1.1GB）就是 1.8GB 起。

对照各平台免费额度：

| 平台 | 免费内存 | 判断 |
|------|---------|------|
| Render Web Service | 512 MB | **不可行**，加载模型那一步就被 OOM kill，表现为"部署成功但一直 502" |
| Railway | 试用额度，之后按量计费 | 可行但不长久 |
| Fly.io | 256MB~1GB（按配置） | 1GB 可行，配置麻烦 |
| **HF Spaces（CPU basic）** | **16 GB / 2 vCPU / 50 GB 磁盘** | **可行且最宽裕** |

> 一个附带好处：HF Spaces 的磁盘在 Space 生命周期内保留，
> 加上本文第六节的"种子快照"，重启后知识库也是满的。

---

## 二、为什么合成单镜像

旧方案是「后端 web + 前端 static site」两个服务 + 一条 CORS 白名单。三个真实问题：

1. **基址漂移**：前端要区分 dev（vite proxy）和 prod（绝对 URL）。实测踩过——把
   baseURL 改成相对路径后，静态站点上的请求打到了自己的域名，整站 404。
2. **跨域**：换域名、加域名都要改后端白名单，忘一次就白屏。
3. **版本错配**：前端发布了、后端没发布，中间几分钟线上是坏的。

现在 `Dockerfile` 里 node 阶段 build 出 `dist`，后端用 `src/static_site.py` 同域托管：

- `/assets/*` → 文件名带内容哈希 → `Cache-Control: max-age=31536000, immutable`
- `/index.html` → `no-cache`（否则 CDN 缓存住旧版本，用户永远拿不到新前端）
- 其他路径 → 先找真实文件，找不到交给前端路由（SPA fallback）
- `/api/*` 未命中 → 返回 **JSON 404**，不是 index.html
  （这一条踩过：通配参数 `full_path` 不带前导斜杠，和 `"/api"` 比较永远不相等，
  接口 404 变成了首页 200，调用方拿到 `Unexpected token '<'`）

---

## 三、本地不用 Docker 也能验证部署形态

本机没有 Docker 时，可以只验证"部署后会怎样"——这是部署前最该做的一步：

```bash
# 1) 构建前端（后端要托管它）
cd frontend && npm ci && npm run build && cd ..

# 2) 用生产模式 + 空数据目录 + 种子快照，起在 8099
WORKING_DIR=/tmp/demo_kb \
DEMO_SEED_DIR=./kb_data \
DEMO_PASSWORD=demo1234 \
PORT=8099 APP_ENV=production \
python main.py server
```

启动日志会先打印自检表：

```
====================================================================
 启动自检
====================================================================
 [OK] 数据目录可写         /tmp/demo_kb（剩余 164730MB）
 [OK] LLM 配置         deepseek-chat @ https://api.deepseek.com/v1（key=sk-d***3f1）
 [OK] JWT 密钥         来自环境变量/配置文件（长度 64）
 [OK] Embedding 模型   HF 缓存命中 BAAI/bge-small-zh-v1.5
 [OK] 前端托管           .../frontend/dist（2MB）
 [!!] 知识库数据          尚无知识库元数据，启动后将按需引导演示数据
--------------------------------------------------------------------
 结论：degraded（pass 5 / warn 0 / fail 1）
 可以对外服务，但存在降级项
====================================================================
  数据引导: seed_copy — ./kb_data -> /tmp/demo_kb
```

然后验证：

```bash
python scripts/verify_deploy.py --with-query      # 接口层 13 项
python scripts/verify_single_port.py             # 浏览器层 7 项（需 Edge 开 9222）
```

实测结果：接口 13/13、浏览器 7/7，问答 `802ms / 可信度 1.0`，
库里没有的问题正确拒答（`is_refusal=True`）。

---

## 四、HF Spaces 部署（推荐）

### 4.1 建 Space

1. https://huggingface.co/new-space
2. SDK 选 **Docker** → 模板 **Blank**
3. 硬件 **CPU basic · 2 vCPU · 16GB · 免费**
4. Visibility：**Public**（免费额度只给公开 Space；私有要付费）

### 4.2 推代码

```bash
git clone https://huggingface.co/spaces/<你的用户名>/<space 名>
# 把项目文件拷进去（.venv / node_modules / models / kb_data 的坑见 .dockerignore）
cp -r enterprise-rag-assistant/* <space 目录>/
cd <space 目录> && git add -A && git commit -m "init" && git push
```

### 4.3 README 顶部加 frontmatter

HF Spaces 靠 README 的 YAML 头识别 SDK 和端口。把下面这段放在 `README.md` 最前面：

```yaml
---
title: Enterprise RAG Assistant
emoji: 📚
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 8000
pinned: false
---
```

> 完整模板见 `deploy/hf-space-README.md`。
> `app_port` 必须和容器实际监听端口一致，否则 Space 会卡在 "Runtime error"。

### 4.4 配 Secrets

Space 页面 → Settings → Variables and secrets：

| 名称 | 类型 | 值 |
|------|------|-----|
| `OPENAI_API_KEY` | secret | 你的 DeepSeek Key |
| `JWT_SECRET` | secret | 32 位以上随机串（`openssl rand -hex 32`） |
| `DEMO_PASSWORD` | secret | 演示账号密码，**必填**，否则每次重启变随机密码 |
| `OPENAI_API_BASE` | variable | `https://api.deepseek.com/v1` |
| `APP_ENV` | variable | `production` |
| `RERANK_ALLOWED` | variable | `false`（容器里没放 1.1GB 重排模型） |

### 4.5 等构建

首次构建 8~15 分钟（装 torch + 预下载 embedding）。构建完访问：
`https://<用户名>-<space名>.hf.space`

---

## 五、Render（备选，需付费实例）

`render.yaml` 已改成 Docker 单服务，`plan: starter`（≥512MB）。
**免费 plan 不要试**，会 OOM。若你只是想跑通流程，可以：

```bash
docker build -t rag-assistant .
docker run -p 8000:8000 --env-file .env -v rag_data:/data rag-assistant
```

---

## 六、"点开就有内容"：种子快照机制

免费平台没有持久磁盘，容器一重启 `kb_data` 就空了。面试官点开看到空列表，
大概率直接关掉。

`src/bootstrap.py` 的策略（`BOOTSTRAP_DEMO=true` 时生效，默认开）：

1. 工作目录里已有 `kb_metadata.json` → 什么都不做（幂等）
2. 存在 `seed_kb_data/` → **直接复制**（索引是纯 JSON，2.2MB，零 LLM 调用、零等待）
3. 都没有但有 `kb_samples/` → 后台线程现场导入（约 40 秒，需要 LLM Key）

镜像里通过 `COPY kb_data ./seed_kb_data` 带上快照。实测：整个快照无任何本机绝对路径，
可跨机器使用；恢复后立刻能答（`docs=3 chunks=39`）。

---

## 七、上线自检清单

部署完先跑这四条，再发给别人：

```bash
# 1) 存活
curl -s https://<域名>/api/health
# {"status":"ok","env":"production","uptime_s":12}

# 2) 就绪（逐项告诉你哪项没配好，比翻日志快）
curl -s https://<域名>/api/ready | python -m json.tool

# 3) 页面与接口同源
curl -s -o /dev/null -w "%{http_code}\n" https://<域名>/knowledge   # 期望 200 text/html
curl -s -o /dev/null -w "%{http_code}\n" https://<域名>/api/nope     # 期望 404 application/json

# 4) 端到端（登录 + 种子数据 + 真问答 + 拒答）
python scripts/verify_deploy.py --base https://<域名> --with-query
```

---

## 八、故障对照表

| 现象 | 大概率原因 | 处理 |
|------|-----------|------|
| 部署成功但一直 502 / 反复重启 | 内存超限被 kill | 换 1GB+ 实例，或确认没有加载重排模型 |
| 访问 `/` 是 404，但 `/docs` 正常 | 前端产物没进镜像 | 检查 Dockerfile 里 `COPY --from=frontend` 与 `SERVE_FRONTEND=true` |
| 页面能开，一点就白屏 | API 打到了错误域名 | 确认 `VITE_API_BASE` 为空（同域）；看 console 是否有 404 |
| 登录 401，账号密码看着没错 | 生产模式生成了随机密码 | 看启动日志里的"随机演示密码"，或设 `DEMO_PASSWORD` |
| 问答 500 | `OPENAI_API_KEY` 没配或用尽 | 看 `/api/ready` 的"LLM 配置"一项 |
| 首次查询卡 30 秒 | embedding 模型在下载 | Dockerfile 已预下载；否则等一次，之后走本地缓存 |
| 知识库列表是空的 | 种子没恢复 | 确认镜像里有 `seed_kb_data/`，且 `BOOTSTRAP_DEMO=true` |
| 上传后一直不出结果 | 建索引要调 LLM，慢或失败 | 看日志的 `index_file` 段；小文档先试 |

---

## 九、公开部署的安全清单

挂公网之前逐条确认——这几条都是这个项目真实存在的暴露面：

- [ ] `JWT_SECRET` 是 32 位以上随机串（生产模式不设会直接启动失败）
- [ ] `DEMO_PASSWORD` 已设置（否则每次重启变随机密码，且只打印在日志里）
- [ ] `OPENAI_API_KEY` 只放在平台 Secrets，**不在镜像里**（`.dockerignore` 已排除 `.env`）
- [ ] 演示账号是 `admin` 权限；若链接会给不特定的人，考虑用 `zhangsan`(manager) 演示
- [ ] `CORS_ORIGINS` 改成实际域名（同域部署时影响不大，但别留 `localhost`）
- [ ] 记住用户表在内存里：重启后新增用户会丢，演示用途可接受

---

## 十、已知限制（面试时被问到可以直说）

1. **单进程**：uvicorn 单 worker。多 worker 会让每个进程各加载一份模型（675MB × N），
   免费额度撑不住。要扩展得先做模型服务外置。
2. **无持久化**：知识库、用户、评测报告都在本地磁盘（重启回到种子状态）。
   生产化需要换 Postgres + 对象存储，属于下一步。
3. **重排默认关闭**：MRR 0.676 → 0.944，但单次 +5 秒、常驻 +1.1GB。
   放在请求级开关里，由用户决定（ADR-013 / ADR-025）。
4. **评测指标非标准**：faithfulness 走 LLM NLI 判定，不是 RAGAS 那套；
   relevancy/precision/recall 是关键词重合度近似，不能直接和论文数字比。
