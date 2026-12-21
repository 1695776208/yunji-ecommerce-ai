<template>
  <div v-if="total > 0" class="pager-bar" :class="{ compact }">
    <div class="pager-summary">
      <template v-if="compact">
        共 <strong>{{ total }}</strong> {{ label }} · 第 <strong>{{ page }}</strong>/{{ totalPages }} 页
      </template>
      <template v-else>
        显示第 <strong>{{ rangeStart }}–{{ rangeEnd }}</strong> {{ label }}，共 <strong>{{ total }}</strong> {{ label }}
      </template>
    </div>
    <el-pagination
      :current-page="page"
      :page-size="pageSize"
      :page-sizes="pageSizes"
      :total="total"
      :small="compact"
      :pager-count="compact ? 5 : 7"
      background
      :layout="compact ? 'prev, pager, next' : 'sizes, prev, pager, next, jumper'"
      @update:current-page="onPage"
      @update:page-size="onSize"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    total: number
    page: number
    pageSize: number
    pageSizes?: number[]
    compact?: boolean
    label?: string
  }>(),
  {
    pageSizes: () => [10, 20, 50],
    compact: false,
    label: '条',
  },
)

const emit = defineEmits<{
  'update:page': [value: number]
  'update:pageSize': [value: number]
}>()

const totalPages = computed(() => Math.max(1, Math.ceil(props.total / Math.max(1, props.pageSize))))
const rangeStart = computed(() => (props.total === 0 ? 0 : (props.page - 1) * props.pageSize + 1))
const rangeEnd = computed(() => Math.min(props.total, props.page * props.pageSize))

// 删除条目或筛选变窄导致当前页越界时，自动夹回合法末页
watch(
  () => [props.total, props.pageSize],
  () => {
    if (props.page > totalPages.value) {
      emit('update:page', totalPages.value)
    }
  },
)

function onPage(val: number) {
  emit('update:page', val)
}

function onSize(val: number) {
  emit('update:pageSize', val)
  emit('update:page', 1)
}
</script>

<style scoped>
.pager-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
}

.pager-bar.compact {
  margin-top: 12px;
  padding-top: 10px;
}

.pager-summary {
  font-size: 12.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.pager-summary strong {
  color: var(--text);
  font-weight: 600;
}
</style>
