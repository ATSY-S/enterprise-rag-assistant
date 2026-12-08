<script setup lang="ts">
/**
 * 空态组件。
 *
 * 为什么要有 action 插槽：只写一句「暂无数据」等于把用户丢在原地。
 * 空态必须回答两个问题——「这里本该有什么」和「我现在该做什么」，
 * 后者需要一个可点的主操作。
 */
defineProps<{
  icon?: string
  title: string
  description?: string
}>()
</script>

<template>
  <div class="empty-state">
    <el-icon class="empty-icon"><component :is="icon || 'FolderOpened'" /></el-icon>
    <div class="empty-title">{{ title }}</div>
    <div v-if="description" class="empty-desc">{{ description }}</div>
    <div v-if="$slots.action" class="empty-actions">
      <slot name="action" />
    </div>
    <slot />
  </div>
</template>
