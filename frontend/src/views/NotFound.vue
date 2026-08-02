<script setup lang="ts">
import { useRouter } from 'vue-router'
import EmptyState from '@/components/common/EmptyState.vue'
const router = useRouter()
</script>

<template>
  <EmptyState icon="WarningFilled" title="404 页面不存在" description="请检查地址是否正确">
    <el-button type="primary" @click="router.push('/knowledge')" style="margin-top:16px">返回首页</el-button>
  </EmptyState>
</template>
