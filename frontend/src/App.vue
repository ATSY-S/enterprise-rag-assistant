<script setup lang="ts">
import SideMenu from '@/components/Layout/SideMenu.vue'
import TopBar from '@/components/Layout/TopBar.vue'
import { ref } from 'vue'

const sidebarCollapsed = ref(false)
</script>

<template>
  <div class="app-layout">
    <SideMenu :collapsed="sidebarCollapsed" />
    <div class="app-main" :class="{ full: sidebarCollapsed }">
      <TopBar @toggle-sidebar="sidebarCollapsed = !sidebarCollapsed" />
      <div class="app-content">
        <router-view />
      </div>
    </div>
  </div>
</template>
