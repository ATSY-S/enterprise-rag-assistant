<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { User, Lock, Search, CircleCheck, Link } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()

const formRef = ref<FormInstance>()
const loading = ref(false)

const form = reactive({ username: '', password: '' })

const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

/** 演示账号：密码统一 demo1234（后端 seed 数据） */
const demoAccounts = [
  { username: 'admin', label: '管理员', desc: '全部功能' },
  { username: 'zhangsan', label: '部门经理', desc: '知识库 / 问答 / 评测' },
  { username: 'lisi', label: '普通员工', desc: '知识库 / 问答' },
]

function fill(username: string) {
  form.username = username
  form.password = 'demo1234'
}

async function onSubmit() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  loading.value = true
  try {
    await auth.login(form.username.trim(), form.password)
    ElMessage.success(`欢迎回来，${auth.user?.name ?? form.username}`)
    const redirect = route.query.redirect
    await router.replace(typeof redirect === 'string' && redirect ? redirect : '/knowledge')
  } catch {
    // 错误提示已由 request 拦截器统一处理，这里只负责恢复按钮状态
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="login-card">
      <!-- 左：品牌 -->
      <aside class="login-brand">
        <div class="brand-logo">R</div>
        <h1>Enterprise RAG</h1>
        <p class="brand-sub">带引用溯源与事实验证的企业知识问答系统</p>

        <ul class="brand-points">
          <li>
            <el-icon><Search /></el-icon>
            <span>混合检索：向量 + BM25 + 图谱</span>
          </li>
          <li>
            <el-icon><CircleCheck /></el-icon>
            <span>答案逐句校验，标注可信度</span>
          </li>
          <li>
            <el-icon><Link /></el-icon>
            <span>每条结论可回溯到原文片段</span>
          </li>
        </ul>

        <div class="brand-footer">Multi-tenant · JWT 鉴权 · 审计日志</div>
      </aside>

      <!-- 右：表单 -->
      <main class="login-form">
        <h2>登录</h2>
        <p class="form-sub">使用企业账号登录后即可访问知识库</p>

        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          size="large"
          @keyup.enter="onSubmit"
        >
          <el-form-item label="用户名" prop="username">
            <el-input v-model="form.username" placeholder="请输入用户名" :prefix-icon="User" autocomplete="username" />
          </el-form-item>
          <el-form-item label="密码" prop="password">
            <el-input
              v-model="form.password"
              type="password"
              placeholder="请输入密码"
              :prefix-icon="Lock"
              show-password
              autocomplete="current-password"
            />
          </el-form-item>

          <el-button type="primary" class="submit-btn" :loading="loading" @click="onSubmit">
            {{ loading ? '正在登录…' : '登录' }}
          </el-button>
        </el-form>

        <div class="demo-box">
          <div class="demo-title">演示账号（密码 demo1234）</div>
          <div class="demo-list">
            <button
              v-for="acc in demoAccounts"
              :key="acc.username"
              type="button"
              class="demo-item"
              @click="fill(acc.username)"
            >
              <span class="demo-name">{{ acc.label }}</span>
              <span class="demo-username">{{ acc.username }}</span>
              <span class="demo-desc">{{ acc.desc }}</span>
            </button>
          </div>
        </div>
      </main>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: linear-gradient(135deg, #eef3ff 0%, var(--color-bg) 55%, #f7f9fc 100%);
}

.login-card {
  width: 100%;
  max-width: 900px;
  display: grid;
  grid-template-columns: 1.05fr 1fr;
  background: var(--color-bg-white);
  border-radius: 16px;
  box-shadow: 0 8px 40px rgba(31, 35, 41, 0.1);
  overflow: hidden;
}

/* 左侧品牌区 */
.login-brand {
  padding: 48px 40px;
  color: #fff;
  background: linear-gradient(150deg, #3370ff 0%, #1f5fe6 55%, #164bc4 100%);
  display: flex;
  flex-direction: column;
}

.brand-logo {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.18);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 22px;
  font-weight: 700;
  margin-bottom: 20px;
}

.login-brand h1 {
  font-size: 26px;
  font-weight: 600;
  margin: 0 0 8px;
  letter-spacing: 0.3px;
}

.brand-sub {
  font-size: 14px;
  line-height: 1.6;
  opacity: 0.82;
  margin: 0 0 32px;
}

.brand-points {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
  font-size: 13.5px;
  opacity: 0.94;
}

.brand-points li {
  display: flex;
  align-items: center;
  gap: 10px;
}

.brand-points .el-icon {
  font-size: 16px;
  opacity: 0.9;
}

.brand-footer {
  margin-top: auto;
  padding-top: 32px;
  font-size: 12px;
  opacity: 0.6;
  letter-spacing: 0.4px;
}

/* 右侧表单区 */
.login-form {
  padding: 48px 40px;
  display: flex;
  flex-direction: column;
}

.login-form h2 {
  font-size: 22px;
  font-weight: 600;
  color: var(--color-text-primary);
  margin: 0 0 6px;
}

.form-sub {
  font-size: 13px;
  color: var(--color-text-secondary);
  margin: 0 0 24px;
}

.submit-btn {
  width: 100%;
  margin-top: 4px;
  height: 42px;
  font-size: 15px;
}

/* 演示账号 */
.demo-box {
  margin-top: 24px;
  padding-top: 18px;
  border-top: 1px dashed var(--color-border);
}

.demo-title {
  font-size: 12px;
  color: var(--color-text-tertiary);
  margin-bottom: 10px;
}

.demo-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.demo-item {
  display: grid;
  grid-template-columns: 76px 74px 1fr;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-sm);
  background: #fafbfc;
  cursor: pointer;
  text-align: left;
  font-size: 12.5px;
  transition: all 0.15s ease;
}

.demo-item:hover {
  border-color: var(--color-primary);
  background: var(--color-primary-light);
}

.demo-name {
  color: var(--color-text-primary);
  font-weight: 500;
}

.demo-username {
  color: var(--color-primary);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.demo-desc {
  color: var(--color-text-tertiary);
  text-align: right;
}

@media (max-width: 760px) {
  .login-card {
    grid-template-columns: 1fr;
  }
  .login-brand {
    padding: 28px 24px;
  }
  .brand-points,
  .brand-footer {
    display: none;
  }
  .login-form {
    padding: 28px 24px;
  }
}
</style>
