# syntax=docker/dockerfile:1
# ============================================================================
# 单镜像部署：前端构建 + 后端托管，一个容器一个端口
#
# 为什么合成一个镜像（而不是前后端两个服务）：
#   1. 同源 → 不需要维护 CORS 白名单，也不会出现"前端请求打错域名"的整站白屏；
#   2. 同版本 → 不会出现前端已发、后端未发的几分钟窗口；
#   3. 免费平台实例数量有限，能省一个是一个。
#
# 两个阶段的意义：node 只用于 npm run build，运行镜像里不留 node_modules
# （Vue 项目的 node_modules 有 300MB+，塞进去纯属浪费）。
#
# 构建：
#   docker build -t rag-assistant .
# 运行：
#   docker run -p 8000:8000 --env-file .env -v rag_data:/data rag-assistant
#
# 内存提醒（实测，见 scripts/measure_memory.py）：
#   空进程 23MB → import torch 201MB → 加载 embedding 414MB → 含索引与框架约 675MB。
#   所以 512MB 的免费实例跑不起来，至少 1GB；HF Spaces 免费 CPU（16GB）最宽裕。
# ============================================================================

# ---------- 阶段 1：构建前端 ----------
FROM node:20-alpine AS frontend
WORKDIR /build

# 先只拷依赖清单：package.json 不变时这层走缓存，改源码不会重新 npm ci
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


# ---------- 阶段 2：运行时 ----------
FROM python:3.12-slim AS runtime

# 容器内三个环境差异：
#   WORKING_DIR=/data   数据落在挂载点，而不是代码目录
#   RERANK_ALLOWED=false 容器里没有 1.1GB 重排模型，先关掉避免预热接口白等
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    WORKING_DIR=/data \
    PORT=8000 \
    APP_ENV=production \
    SERVE_FRONTEND=true \
    RERANK_ALLOWED=false

# git：requirements 里 minirag 走 git+https 源码安装（PyPI 上的 0.0.2 是坏快照）
# curl：镜像 HEALTHCHECK 与平台探针都要用
RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# CPU 版 torch 必须先装：PyPI 的 torch 默认捆绑 CUDA，
# 光 wheel 就 2GB+，而这个项目全程 CPU 推理，那些 kernel 一次也用不上。
# 版本写死再加一级回退——版本号写错时不该让整个构建失败。
ARG TORCH_VERSION=2.5.1
RUN pip install --index-url https://download.pytorch.org/whl/cpu "torch==${TORCH_VERSION}" \
    || pip install --index-url https://download.pytorch.org/whl/cpu "torch"

COPY requirements.txt ./
RUN pip install -r requirements.txt

# 预下载 embedding 模型（约 95MB）：比首次查询时再下载体验好得多，
# 也保证离线/网络受限环境下能启动。失败不阻断构建（首次查询会兜底下载）。
ARG EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('${EMBEDDING_MODEL}')" \
    || echo "embedding 预下载失败，将在首次检索时下载"

# 应用代码
COPY src/ ./src/
COPY main.py ./
COPY kb_samples/ ./kb_samples/

# 演示种子：把仓库里已建好索引的种子快照放进来。
# 容器启动时若 /data 为空，会自动复制过去（零 LLM 调用、零等待），
# 这样即使平台没有持久磁盘，重启后点开也有内容可问。
# 注意源目录是 seed_kb_data 而不是 kb_data：
#   kb_data/ 是运行时目录（会被用户操作改动，已 gitignore），
#   seed_kb_data/ 是只读快照（入库，去除日志与探针文件），二者必须分开。
COPY seed_kb_data ./seed_kb_data

# 前端产物来自阶段 1
COPY --from=frontend /build/dist ./frontend/dist

# 非 root 运行：容器被攻破时降低影响面
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /data \
    && chown -R app:app /data /app
USER app

EXPOSE 8000

# liveness 探针：只问进程活没活，不碰外部依赖（见 src/preflight.py 的说明）
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD sh -c 'curl -fsS "http://127.0.0.1:${PORT}/api/health" || exit 1'

CMD ["python", "main.py", "server"]
