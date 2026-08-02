<script setup lang="ts">
import { ref, onMounted, computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { getKBDetail, getDocList, deleteDoc, type KBDetail, type DocItem } from '@/api/knowledge'
import { formatDateTime, formatFileSize } from '@/utils/format'
import { useAuthStore } from '@/stores/auth'
import EmptyState from '@/components/common/EmptyState.vue'
import Skeleton from '@/components/common/Skeleton.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const kbId = route.params.id as string

// ======== 上传文档弹窗 ========
const uploadVisible = ref(false)
const uploadFile = ref<File | null>(null)
const uploading = ref(false)
const uploadRef = ref<any>(null)

function handleFileChange(file: any) {
  // Element Plus upload 组件传入的是 UploadFile 实例
  uploadFile.value = file?.raw || file
}

async function handleUpload() {
  if (!uploadFile.value) { ElMessage.warning('请选择文件'); return }
  uploading.value = true
  try {
    const form = new FormData()
    form.append('file', uploadFile.value)
    const http = (await import('@/api/request')).default
    await http.post(`/api/kb/${kbId}/upload-file`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 120000,
    })
    ElMessage.success(`「${uploadFile.value.name}」上传成功，正在索引...`)
    uploadVisible.value = false
    uploadFile.value = null
    fetchDocs()
  } catch { /* 拦截器已提示 */ }
  finally { uploading.value = false }
}

// ======== KB 元数据 ========
const kb = ref<KBDetail | null>(null)
const loading = ref(false)

// ======== 文档列表 ========
const docs = ref<DocItem[]>([])
const docsLoading = ref(false)
const selectedDocs = ref<string[]>([])

// ======== 索引进度 ========
const indexingCount = ref(0) // 后端暂时没有实时状态，先预留
const indexingVisible = computed(() => indexingCount.value > 0)

// ======== 健康评分 ========
const healthScore = ref<any>(null)
async function loadHealth() {
  try {
    const http = (await import('@/api/request')).default
    const res = await http.get(`/api/kb/${kbId}/health`)
    healthScore.value = res.data
  } catch { /* */ }
}

function scoreColor(v: number): string {
  return v >= 80 ? 'var(--color-success)' : v >= 60 ? 'var(--color-warning)' : 'var(--color-danger)'
}

// ======== 列设置 ========
const columnOptions = [
  { key: 'name', label: '文档名', fixed: true },
  { key: 'size_kb', label: '大小', fixed: false },
  { key: 'modified', label: '上传时间', fixed: false },
]
const visibleColumns = ref(['name', 'size_kb', 'modified'])

// ======== 状态模拟（后端暂不支持，前端预置） ========
type DocStatus = 'ready' | 'uploading' | 'parsing' | 'indexing' | 'failed'
const docStatuses = ref<Record<string, { status: DocStatus; reason?: string }>>({})

function getStatus(docName: string): { status: DocStatus; reason?: string } {
  return docStatuses.value[docName] || { status: 'ready' }
}

const statusLabel: Record<DocStatus, string> = {
  ready: '就绪', uploading: '上传中', parsing: '解析中', indexing: '索引中', failed: '失败'
}
const statusColor: Record<DocStatus, string> = {
  ready: 'success', uploading: 'info', parsing: 'warning', indexing: 'warning', failed: 'danger'
}

// ======== 初始化 ========
onMounted(async () => {
  loading.value = true
  try {
    const res = await getKBDetail(kbId)
    kb.value = res.data
  } catch { /* ignore */ }
  loading.value = false

  fetchDocs()
  loadHealth()
})

async function fetchDocs() {
  docsLoading.value = true
  try {
    const res = await getDocList(kbId)
    docs.value = res.data || []
  } catch { /* ignore */ }
  finally { docsLoading.value = false }
}

// ======== 操作 ========
function goBack() { router.push('/knowledge') }

async function handleDeleteDoc(docName: string) {
  try {
    await ElMessageBox.confirm(
      `确定删除文档「${docName}」？此操作不可恢复。`,
      '删除确认',
      { confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch { return }

  try {
    await deleteDoc(kbId, docName)
    ElMessage.success('已删除')
    selectedDocs.value = selectedDocs.value.filter(n => n !== docName)
    fetchDocs()
  } catch { /* ignore */ }
}

async function handleBatchDelete() {
  if (selectedDocs.value.length === 0) {
    ElMessage.warning('请先选择文档')
    return
  }
  try {
    await ElMessageBox.confirm(
      `确定删除选中的 ${selectedDocs.value.length} 个文档？此操作不可恢复。`,
      '批量删除',
      { confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch { return }

  let success = 0
  for (const name of selectedDocs.value) {
    try { await deleteDoc(kbId, name); success++ } catch { /* skip */ }
  }
  ElMessage.success(`已删除 ${success} 个文档`)
  selectedDocs.value = []
  fetchDocs()
}

async function handleReParse(docName: string) {
  docStatuses.value[docName] = { status: 'indexing' }
  ElMessage.info(`正在重新解析「${docName}」...`)
  try {
    const http = (await import('@/api/request')).default
    await http.post(`/api/kb/${kbId}/documents/${encodeURIComponent(docName)}/reparse`)
    docStatuses.value[docName] = { status: 'ready' }
    ElMessage.success(`「${docName}」重新解析完成`)
  } catch {
    docStatuses.value[docName] = { status: 'failed', reason: '解析失败，请重试' }
  }
}

function handleBatchReParse() {
  if (selectedDocs.value.length === 0) {
    ElMessage.warning('请先选择文档')
    return
  }
  selectedDocs.value.forEach(name => handleReParse(name))
  selectedDocs.value = []
}

const isColumnVisible = (key: string) => visibleColumns.value.includes(key)
</script>

<template>
  <div>
    <!-- 面包屑 + 操作 -->
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <div style="display:flex;align-items:center;gap:8px">
        <el-button text @click="goBack"><el-icon><ArrowLeft /></el-icon> 返回</el-button>
        <el-divider direction="vertical" />
        <h2 style="font-size:20px;font-weight:600">{{ kb?.name || '加载中...' }}</h2>
        <el-tag v-if="kb" size="small" type="info">{{ kb.doc_count }} 篇文档</el-tag>
        <el-tooltip
          v-if="healthScore"
          placement="bottom"
        >
          <template #content>
            <div style="font-size:12px;line-height:1.8">
              <div v-for="(v, k) in healthScore.scores" :key="k" style="display:flex;justify-content:space-between;gap:16px">
                <span>{{ {docs:'文档覆盖',activity:'使用活跃',index:'索引完整',success_rate:'查询成功率'}[k]||k }}</span>
                <span :style="{color:scoreColor(v)}">{{ v }}%</span>
              </div>
            </div>
          </template>
          <el-tag
            size="small"
            :color="scoreColor(healthScore.overall)"
            effect="dark"
            style="cursor:help"
          >
            健康 {{ healthScore.overall }} 分
          </el-tag>
        </el-tooltip>
      </div>
      <div style="display:flex;gap:12px">
        <el-dropdown trigger="click">
          <el-button>列设置 <el-icon><ArrowDown /></el-icon></el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-for="col in columnOptions" :key="col.key">
                <el-checkbox
                  :model-value="isColumnVisible(col.key)"
                  :disabled="col.fixed"
                  @change="(v: boolean) => {
                    if (v) { if (!visibleColumns.includes(col.key)) visibleColumns.push(col.key) }
                    else { visibleColumns = visibleColumns.filter(k => k !== col.key) }
                  }"
                >{{ col.label }}</el-checkbox>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button
          v-if="auth.isAdmin || auth.isManager"
          type="primary"
          @click="uploadVisible = true"
        >
          <el-icon><Upload /></el-icon> 上传文档
        </el-button>
      </div>
    </div>

    <!-- 索引进度提示条 -->
    <el-alert
      v-if="indexingVisible"
      title="索引构建中"
      :description="`当前有 ${indexingCount} 个文档正在构建索引，预计 1 分钟后可查询`"
      type="info"
      show-icon
      closable
      style="margin-bottom:16px"
    />

    <!-- 批量操作栏 -->
    <div
      v-if="selectedDocs.length > 0 && (auth.isAdmin || auth.isManager)"
      style="display:flex;align-items:center;gap:12px;padding:12px 16px;background:var(--color-primary-light);border-radius:8px;margin-bottom:16px"
    >
      <span style="font-size:13px;color:var(--color-text-secondary)">
        已选 <strong>{{ selectedDocs.length }}</strong> 项
      </span>
      <el-button size="small" type="danger" plain @click="handleBatchDelete">批量删除</el-button>
      <el-button size="small" plain @click="handleBatchReParse">批量重新解析</el-button>
      <el-button size="small" text @click="selectedDocs = []">取消选择</el-button>
    </div>

    <!-- 文档表格 -->
    <div class="page-card">
      <div class="page-card-body" style="padding:0">
        <el-table
          v-if="!docsLoading || docs.length > 0"
          :data="docs"
          v-loading="docsLoading"
          stripe
          style="width:100%"
          empty-text=" "
          @selection-change="(rows: any[]) => selectedDocs = rows.map((r: any) => r.name)"
        >
          <el-table-column
            v-if="auth.isAdmin || auth.isManager"
            type="selection"
            width="44"
          />
          <el-table-column v-if="isColumnVisible('name')" prop="name" label="文档名" min-width="220" show-overflow-tooltip />
          <el-table-column v-if="isColumnVisible('size_kb')" label="大小" width="100" align="center">
            <template #default="{ row }">{{ formatFileSize(row.size_kb) }}</template>
          </el-table-column>
          <el-table-column v-if="isColumnVisible('modified')" label="上传时间" width="170">
            <template #default="{ row }">{{ formatDateTime(row.modified) }}</template>
          </el-table-column>

          <!-- 状态列 -->
          <el-table-column label="状态" width="100" align="center">
            <template #default="{ row }">
              <el-tooltip
                v-if="getStatus(row.name).status === 'failed'"
                :content="getStatus(row.name).reason || '解析失败'"
                placement="top"
              >
                <el-tag :type="statusColor[getStatus(row.name).status]" size="small">
                  {{ statusLabel[getStatus(row.name).status] }}
                </el-tag>
              </el-tooltip>
              <el-tag v-else :type="statusColor[getStatus(row.name).status]" size="small">
                {{ statusLabel[getStatus(row.name).status] }}
              </el-tag>
            </template>
          </el-table-column>

          <!-- 操作列 -->
          <el-table-column label="操作" width="160" fixed="right">
            <template #default="{ row }">
              <el-button
                v-if="getStatus(row.name).status === 'failed' && (auth.isAdmin || auth.isManager)"
                text
                type="warning"
                size="small"
                @click="handleReParse(row.name)"
              >重新解析</el-button>
              <el-button
                v-if="auth.isAdmin || auth.isManager"
                text
                type="danger"
                size="small"
                @click="handleDeleteDoc(row.name)"
              >删除</el-button>
            </template>
          </el-table-column>

          <template #empty>
            <EmptyState
              v-if="!docsLoading"
              title="暂无文档"
              description="点击右上角「上传文档」开始导入"
            />
          </template>
        </el-table>

        <!-- 首次加载骨架屏 -->
        <Skeleton v-if="docsLoading && docs.length === 0" type="table" :rows="4" />
      </div>
    </div>

    <!-- 上传文档弹窗 -->
    <el-dialog v-model="uploadVisible" title="上传文档" width="460px">
      <el-upload
        ref="uploadRef"
        drag
        :auto-upload="false"
        :limit="1"
        accept=".txt,.md,.pdf,.docx,.pptx"
        :on-change="handleFileChange"
      >
        <el-icon style="font-size:48px;color:var(--color-text-tertiary)"><UploadFilled /></el-icon>
        <div style="font-size:14px;margin-top:8px">拖拽文件到此处，或点击上传</div>
        <template #tip>
          <div style="font-size:12px;color:var(--color-text-tertiary);margin-top:8px">
            支持 TXT / Markdown / PDF / Word / PPT，单个文件不超过 10MB
          </div>
        </template>
      </el-upload>
      <template #footer>
        <el-button @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" :disabled="!uploadFile" @click="handleUpload">
          开始上传
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
