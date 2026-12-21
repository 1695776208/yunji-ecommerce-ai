<template>
  <div class="kpi-card" :class="toneClass">
    <div class="kpi-icon" :style="iconStyle">
      <el-icon><component :is="icon" /></el-icon>
    </div>
    <div class="kpi-label">{{ label }}</div>
    <div class="kpi-value">
      {{ value }}<span v-if="unit" class="kpi-unit">{{ unit }}</span>
    </div>
    <div v-if="hint || delta !== undefined" class="kpi-foot">
      <span v-if="delta !== undefined" :class="deltaClass">{{ deltaText }}</span>
      <span v-if="hint">{{ hint }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  label: string
  value: string | number
  hint?: string
  icon: string
  /** 语义色调：默认蓝，danger 缺货、warn 预警、success 健康、info 中性 */
  tone?: 'default' | 'danger' | 'warn' | 'success' | 'info'
  unit?: string
  /** 环比变化（百分比数值），正数绿、负数红 */
  delta?: number
}>()

const TONES: Record<string, { color: string; bg: string }> = {
  default: { color: '#2f6bff', bg: '#eef4ff' },
  danger: { color: '#f04438', bg: '#fdeceb' },
  warn: { color: '#f79009', bg: '#fff6e8' },
  success: { color: '#12b76a', bg: '#e9f9f1' },
  info: { color: '#7a5af8', bg: '#f1edff' },
}

const toneClass = computed(() => (props.tone && props.tone !== 'default' ? `tone-${props.tone}` : ''))

const iconStyle = computed(() => {
  const t = TONES[props.tone ?? 'default'] ?? TONES.default
  return { color: t.color, background: t.bg }
})

const deltaClass = computed(() => {
  if (props.delta === undefined || props.delta === 0) return 'delta-flat'
  return props.delta! > 0 ? 'delta-up' : 'delta-down'
})

const deltaText = computed(() => {
  if (props.delta === undefined) return ''
  const v = props.delta
  if (v === 0) return '持平'
  return `${v > 0 ? '▲' : '▼'} ${Math.abs(v).toFixed(1)}%`
})
</script>
