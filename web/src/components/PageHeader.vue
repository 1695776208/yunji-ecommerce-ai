<template>
  <div class="page-header">
    <div class="left">
      <div class="title-line">
        <h1 class="page-title">{{ title }}</h1>
        <slot name="tag" />
      </div>
      <p v-if="subtitle" class="page-subtitle">{{ subtitle }}</p>
    </div>
    <div class="actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<script setup lang="ts">
defineProps<{ title: string; subtitle?: string }>()
</script>

<style scoped>
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 20px;
}
.title-line { display: flex; align-items: center; gap: 10px; }
.actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
</style>
