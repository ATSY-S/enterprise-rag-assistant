<script setup lang="ts">
import { ref, onMounted, reactive, computed } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { getKBList, createKB, deleteKB, type KBItem } from '@/api/knowledge'
import { formatDateTime } from '@/utils/format'
import { useAuthStore } from '@/stores/auth'
import EmptyState from '@/components/common/EmptyState.vue'
import Skeleton from '@/components/common/Skeleton.vue'

const router = useRouter()
const auth = useAuthStore()

// ======== 数据 ========
const loading = ref(false)
const list = ref<KBItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const searchKeyword = ref('')

// ======== 新建弹窗 ========
const createVisible = ref(false)
const createForm = reactive({ name: '', description: '', chunk_size: 512, chunk_overlap: 50 })
const creating = ref(false)

// ======== 列设置 ========
const columnOptions = [
  { key: 'name', label: '知识库名称', fixed: true },
  { key: 'description', label: '描述', fixed: false },
  { key: 'doc_count', label: '文档数', fixed: false },
  { key: 'query_count', label: '查询次数', fixed: false },
  { key: 'created_at', label: '创建时间', fixed: false },
]
const visibleColumns = ref(['name', 'description', 'doc_count', 'query_count', 'created_at'])
const isColumnVisible = (key: string) => visibleColumns.value.includes(key)

// ======== 初始化 ========
onMounted(fetchList)

async function fetchList() {
  loading.value = true
  try {
    const res = await getKBList()
    list.value = res.data || []
    total.value = list.value.length
  } catch {
    list.value = []
  } finally {
    loading.value = false
  }
}

// ======== 筛选后的列表 ========
const filteredList = computed(() => {
  if (!searchKeyword.value) return list.value
  const kw = searchKeyword.value.toLowerCase()
  return list.value.filter(
    k => k.name.toLowerCase().includes(kw) || k.description.toLowerCase().includes(kw)
  )
})

// ======== 空态文案 ========
// 「列表为空」有两种完全不同的原因：真的没建，或者没被授权。
// 后者如果只写「点击新建开始使用」，会让人以为自己把数据搞丢了，
// 甚至反复刷新。按角色把两种情况说清。
const ROLE_LABEL: Record<string, string> = { admin: '管理员', manager: '部门经理', viewer: '普通员工' }
const canCreateKB = computed(() => auth.isAdmin || auth.isManager)

const emptyDescription = computed(() => {
  if (searchKeyword.value) return '请尝试其他关键词'
  if (canCreateKB.value) return '点击「新建知识库」开始使用'
  if (auth.isViewer) {
    return `你当前是${ROLE_LABEL[auth.role] || '普通员工'}，只能看到被授权的知识库。若确信这里应有数据，请联系管理员为你分配权限。`
  }
  return '暂无可访问的知识库'
})

// ======== 操作 ========
function goDetail(id: string) {
  router.push(`/knowledge/${id}`)
}

/** 带库 id 跳到评测看板，落地就选中这个库，不用再手动选一遍 */
function goEval(id: string) {
  router.push({ path: '/eval', query: { kb: id } })
}

async function handleDelete(kb: KBItem) {
  try {
    await ElMessageBox.confirm(
      `确定删除知识库「${kb.name}」？此操作不可恢复，所有索引数据和文档将被删除。`,
      '删除确认',
      { confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch { return }

  try {
    await deleteKB(kb.id)
    ElMessage.success('已删除')
    fetchList()
  } catch { /* 拦截器已提示 */ }
}

async function handleCreate() {
  creating.value = true
  try {
    await createKB(createForm)
    ElMessage.success('知识库已创建')
    createVisible.value = false
    createForm.name = ''
    createForm.description = ''
    fetchList()
  } catch { /* 拦截器已提示 */ }
  finally { creating.value = false }
}
</script>

<template>
  <div>
    <!-- 操作栏 -->
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px">
      <h2 style="font-size:20px;font-weight:600">知识库管理</h2>
      <div style="display:flex;gap:12px">
        <el-input
          v-model="searchKeyword"
          placeholder="搜索知识库..."
          :prefix-icon="Search"
          clearable
          style="width:240px"
        />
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
        <el-button type="primary" @click="createVisible = true" v-if="auth.isAdmin || auth.isManager">
          <el-icon><Plus /></el-icon> 新建知识库
        </el-button>
      </div>
    </div>

    <!-- 表格卡片 -->
    <div class="page-card">
      <div class="page-card-body" style="padding:0">
        <el-table
          v-if="!loading || list.length > 0"
          :data="filteredList"
          v-loading="loading"
          stripe
          style="width:100%"
          empty-text=" "
        >
          <el-table-column v-if="isColumnVisible('name')" prop="name" label="知识库名称" min-width="180">
            <template #default="{ row }">
              <el-link type="primary" @click="goDetail(row.id)">{{ row.name }}</el-link>
            </template>
          </el-table-column>
          <el-table-column v-if="isColumnVisible('description')" prop="description" label="描述" min-width="200" show-overflow-tooltip />
          <el-table-column v-if="isColumnVisible('doc_count')" prop="doc_count" label="文档数" width="104" align="center" />
          <el-table-column v-if="isColumnVisible('query_count')" prop="query_count" label="查询次数" width="112" align="center" />
          <el-table-column v-if="isColumnVisible('created_at')" label="创建时间" width="170">
            <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="215" fixed="right">
            <template #default="{ row }">
              <el-button text type="primary" size="small" @click="goDetail(row.id)">查看</el-button>
              <el-button text type="primary" size="small" @click="goEval(row.id)">评测</el-button>
              <el-button
                v-if="auth.isAdmin"
                text
                type="danger"
                size="small"
                @click="handleDelete(row)"
              >删除</el-button>
            </template>
          </el-table-column>

          <!-- 空状态占位 -->
          <template #empty>
            <EmptyState
              v-if="!loading"
              :icon="!searchKeyword && !canCreateKB ? 'Lock' : 'FolderOpened'"
              :title="searchKeyword ? '未找到匹配的知识库' : '暂无知识库'"
              :description="emptyDescription"
            >
              <template #action>
                <!-- 搜索态给「清空搜索」，空库态给主操作——空态必须有一条出路 -->
                <el-button v-if="searchKeyword" @click="searchKeyword = ''">
                  清空搜索
                </el-button>
                <el-button
                  v-else-if="canCreateKB"
                  type="primary"
                  @click="createVisible = true"
                >
                  <el-icon><Plus /></el-icon> 新建知识库
                </el-button>
              </template>
            </EmptyState>
          </template>
        </el-table>

        <!-- 首次加载骨架屏 -->
        <Skeleton v-if="loading && list.length === 0" type="table" :rows="5" />

        <!-- 分页 -->
        <div style="display:flex;justify-content:flex-end;padding:16px" v-if="filteredList.length > 0">
          <el-pagination
            v-model:current-page="page"
            :page-size="pageSize"
            :total="filteredList.length"
            layout="total, prev, pager, next"
          />
        </div>
      </div>
    </div>

    <!-- 新建知识库弹窗 -->
    <el-dialog v-model="createVisible" title="新建知识库" width="480px">
      <el-form :model="createForm" label-position="top">
        <el-form-item label="知识库名称" required>
          <el-input v-model="createForm.name" placeholder="如：市场部产品手册" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="createForm.description" type="textarea" :rows="2" placeholder="简要描述知识库内容" />
        </el-form-item>
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="切片大小">
              <el-input-number v-model="createForm.chunk_size" :min="128" :max="2048" :step="128" style="width:100%" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="切片重叠">
              <el-input-number v-model="createForm.chunk_overlap" :min="0" :max="512" :step="10" style="width:100%" />
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" @click="handleCreate" :loading="creating" :disabled="!createForm.name">
          创建
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
