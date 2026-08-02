<script setup lang="ts">
defineProps<{
  /** 骨架屏类型 */
  type?: 'table' | 'card' | 'text' | 'detail'
  /** 行数（table/text 模式） */
  rows?: number
  /** 列数（card 模式） */
  cols?: number
}>()
</script>

<template>
  <!-- 表格行骨架 -->
  <div v-if="type === 'table' || !type" class="skeleton-table">
    <div
      v-for="i in (rows || 5)" :key="i"
      class="skeleton-table-row"
      :style="{ animationDelay: `${i * 0.08}s` }"
    >
      <div class="skeleton-cell" style="width:30%" />
      <div class="skeleton-cell" style="width:45%" />
      <div class="skeleton-cell" style="width:10%" />
      <div class="skeleton-cell" style="width:10%" />
    </div>
  </div>

  <!-- 卡片骨架 -->
  <div v-else-if="type === 'card'" class="skeleton-cards">
    <div
      v-for="i in (cols || 4)" :key="i"
      class="skeleton-card"
      :style="{ animationDelay: `${i * 0.1}s` }"
    >
      <div class="skeleton-row w-40" style="height:20px;margin-bottom:8px" />
      <div class="skeleton-row w-60" style="height:14px" />
    </div>
  </div>

  <!-- 文本骨架 -->
  <div v-else-if="type === 'text'" class="skeleton-text">
    <div
      v-for="i in (rows || 3)" :key="i"
      class="skeleton-row"
      :class="`w-${[80, 60, 40, 70, 50][(i-1) % 5]}0`"
      :style="{ animationDelay: `${i * 0.1}s`, height: '14px', marginBottom: '12px' }"
    />
  </div>

  <!-- 详情页骨架 -->
  <div v-else-if="type === 'detail'" class="skeleton-detail">
    <div class="skeleton-row w-30" style="height:20px;margin-bottom:16px" />
    <div class="skeleton-row" style="height:14px;margin-bottom:10px" />
    <div class="skeleton-row w-80" style="height:14px;margin-bottom:10px" />
    <div class="skeleton-row w-60" style="height:14px;margin-bottom:24px" />
    <div class="skeleton-row" style="height:14px;margin-bottom:10px" />
    <div class="skeleton-row w-70" style="height:14px;margin-bottom:10px" />
    <div class="skeleton-row w-40" style="height:14px;margin-bottom:10px" />
  </div>
</template>

<style scoped>
.skeleton-table {
  padding: 0;
}
.skeleton-table-row {
  display: flex; gap: 16px; padding: 14px 20px;
  border-bottom: 1px solid var(--color-border-light);
}
.skeleton-cell {
  height: 14px; border-radius: 4px;
  background: linear-gradient(90deg, #F2F3F5 25%, #E5E6EB 50%, #F2F3F5 75%);
  background-size: 200% 100%;
  animation: skeleton-shimmer 1.5s ease-in-out infinite;
}

.skeleton-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 16px;
}
.skeleton-card {
  padding: 20px; background: var(--color-bg-white);
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border);
}

.skeleton-text { padding: 8px 0; }
.skeleton-detail { padding: 8px 0; }

@keyframes skeleton-shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}
</style>
