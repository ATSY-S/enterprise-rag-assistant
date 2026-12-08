<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import SideMenu from '@/components/Layout/SideMenu.vue'
import TopBar from '@/components/Layout/TopBar.vue'

const route = useRoute()
const router = useRouter()
const sidebarCollapsed = ref(false)

/** 登录页是全屏页面，不套侧边栏和顶栏 */
const isBlankLayout = computed(() => route.meta.public === true)

/** 越权访问被路由守卫弹回时会带上 denied=1，这里给用户一个明确原因 */
watch(
  () => route.query.denied,
  (denied) => {
    if (!denied) return
    ElMessage.warning('当前角色无权访问该页面，已返回可访问的首页')
    const { denied: _drop, ...rest } = route.query
    router.replace({ path: route.path, query: rest })
  },
  { immediate: true },
)
</script>

<template>
  <router-view v-if="isBlankLayout" />
  <div v-else class="app-layout">
    <SideMenu :collapsed="sidebarCollapsed" />
    <div class="app-main" :class="{ full: sidebarCollapsed }">
      <TopBar @toggle-sidebar="sidebarCollapsed = !sidebarCollapsed" />
      <div class="app-content">
        <router-view />
      </div>
    </div>
  </div>
</template>
