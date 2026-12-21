<template>
  <div class="page-container">
    <PageHeader title="运营数据大盘" subtitle="订单、销量、会员、平台结构与 AI 预测一屏掌握" />

    <div class="stat-grid">
      <StatCard label="今日订单量" :value="data.orders" hint="MySQL orders 表聚合" icon="ShoppingCart" tone="default" />
      <StatCard label="销售额 (元)" :value="data.sales.toLocaleString()" hint="已付款及以上口径" icon="Money" tone="success" />
      <StatCard label="在售商品" :value="data.onSale" hint="当前在售 SKU 数" icon="Goods" tone="warn" />
      <StatCard label="客单价 (元)" :value="data.avgOrderValue.toFixed(2)" hint="销售额 / 已付款单数" icon="Star" tone="info" />
    </div>

    <el-row :gutter="16">
      <el-col :span="10">
        <div class="card">
          <div class="card-title">平台销售结构</div>
          <div ref="pieRef" style="height: 260px" />
        </div>
      </el-col>
      <el-col :span="14">
        <div class="card">
          <div class="card-title">未来货量预测（7 日滑移平均）</div>
          <div ref="lineRef" style="height: 260px" />
        </div>
      </el-col>
    </el-row>

    <div class="card" style="margin-top: 16px">
      <div class="card-title">舆情分布</div>
      <el-row :gutter="16">
        <el-col :span="8"><div class="sentiment positive">正向 {{ data.sentiment.positive }}%</div></el-col>
        <el-col :span="8"><div class="sentiment neutral">中性 {{ data.sentiment.neutral }}%</div></el-col>
        <el-col :span="8"><div class="sentiment negative">负向 {{ data.sentiment.negative }}%</div></el-col>
      </el-row>
      <p class="muted" style="margin-bottom: 0">
        口径：chat_messages 表中 role=user 的消息按情感词典判定后分组，负向率 {{ (data.negativeRate * 100).toFixed(0) }}%。
        判定规则可在 server/app/services/sentiment.py 查看，非人工标注。
      </p>
    </div>

    <div class="card" style="margin-top: 16px">
      <div class="flex-between">
        <div class="card-title" style="margin: 0">数据来源与存储位置</div>
        <el-button link type="primary" size="small" @click="loadSource">刷新</el-button>
      </div>
      <template v-if="source">
        <el-row :gutter="16" style="margin-top: 12px">
          <el-col :span="8">
            <div class="src-block">
              <div class="src-label">数据库</div>
              <div class="src-value">{{ source.storage.engine }} · {{ source.storage.database }}</div>
              <div class="muted" style="font-size: 12px">{{ source.storage.host }} · 共 {{ source.storage.totalRows }} 行</div>
            </div>
          </el-col>
          <el-col :span="8">
            <div class="src-block">
              <div class="src-label">向量库</div>
              <div class="src-value">Milvus · {{ source.vectorStore.collection }}</div>
              <div class="muted" style="font-size: 12px">
                {{ source.vectorStore.error ? '未连通：' + source.vectorStore.error : source.vectorStore.entities + ' 条向量' }}
              </div>
            </div>
          </el-col>
          <el-col :span="8">
            <div class="src-block">
              <div class="src-label">文件</div>
              <div class="src-value">{{ source.files.mediaCount }} 个成片 · {{ source.files.uploadCount }} 张上传图</div>
              <div class="muted" style="font-size: 12px">{{ source.files.uploadDir }}</div>
            </div>
          </el-col>
        </el-row>

        <el-table :data="pagedTables" size="small" style="margin-top: 14px">
          <el-table-column prop="table" label="表名" width="220" />
          <el-table-column prop="rows" label="行数" width="100" align="right" />
          <el-table-column prop="purpose" label="用途" />
        </el-table>
        <TablePager
          v-model:page="tablePage"
          v-model:pageSize="tablePageSize"
          :total="source.storage.tables.length"
          :page-sizes="[5, 10, 20]"
          compact
          label="张表"
        />

        <div class="muted" style="font-size: 12px; margin-top: 10px; line-height: 1.7">
          订单来源分布：<strong>{{ channelText }}</strong>；商品来源：<strong>{{ productSourceText }}</strong>。
          {{ source.seed.note }}
        </div>
      </template>
      <el-empty v-else description="加载中" :image-size="60" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import * as echarts from 'echarts'
import PageHeader from '@/components/PageHeader.vue'
import StatCard from '@/components/StatCard.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK } from '@/api/client'
import { adaptDashboard } from '@/api/adapters'
import { mockDashboard } from '@/api/mock'

interface DashData {
  orders: number
  sales: number
  onSale: number
  avgOrderValue: number
  videosDone: number
  knowledgeAssets: number
  negativeRate: number
  lowStock: number
  platforms: { name: string; value: number }[]
  sentiment: { positive: number; neutral: number; negative: number }
  forecast: { day: string; actual: number; forecast: number }[]
}

interface SourceInfo {
  storage: {
    engine: string
    host: string
    database: string
    totalRows: number
    tables: { table: string; rows: number; purpose: string }[]
  }
  ordersByChannel: Record<string, number>
  productsBySource: Record<string, number>
  vectorStore: { collection: string; entities: number; error: string }
  files: { mediaCount: number; uploadCount: number; uploadDir: string }
  seed: { writtenBy: string; note: string }
}

const data = ref<DashData>(adaptDashboard(null))
const source = ref<SourceInfo | null>(null)
const pieRef = ref<HTMLElement>()
const lineRef = ref<HTMLElement>()
const tablePage = ref(1)
const tablePageSize = ref(5)
let pieChart: echarts.ECharts | null = null
let lineChart: echarts.ECharts | null = null

const pagedTables = computed(() => {
  const rows = source.value?.storage.tables ?? []
  const start = (tablePage.value - 1) * tablePageSize.value
  return rows.slice(start, start + tablePageSize.value)
})

const channelText = computed(() => fmtCounts(source.value?.ordersByChannel))
const productSourceText = computed(() => fmtCounts(source.value?.productsBySource))

function fmtCounts(map?: Record<string, number>) {
  if (!map) return '—'
  const entries = Object.entries(map)
  if (!entries.length) return '暂无'
  return entries.map(([k, v]) => `${k} ${v}`).join(' / ')
}

async function loadSource() {
  if (IS_MOCK) {
    source.value = {
      storage: {
        engine: 'Mock', host: '—', database: '—', totalRows: 0,
        tables: [{ table: '（Mock 模式无真实库）', rows: 0, purpose: '关闭 VITE_USE_MOCK 后可查看真实表' }],
      },
      ordersByChannel: {},
      productsBySource: {},
      vectorStore: { collection: '—', entities: 0, error: 'Mock 模式' },
      files: { mediaCount: 0, uploadCount: 0, uploadDir: '—' },
      seed: { writtenBy: '—', note: 'Mock 模式不读库' },
    }
    return
  }
  source.value = await api<SourceInfo>('/system/data-source')
}

onMounted(async () => {
  if (IS_MOCK) {
    data.value = { ...data.value, ...(mockDashboard as unknown as DashData) }
    await loadSource()
  } else {
    const raw = await api<Record<string, unknown>>('/dashboard/overview')
    data.value = adaptDashboard(raw)
    await loadSource()
  }
  if (pieRef.value) {
    pieChart = echarts.init(pieRef.value)
    pieChart.setOption({
      color: ['#2563eb', '#0f9d58', '#7c3aed', '#d97706', '#0891b2', '#ec4899'],
      tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' },
      legend: { bottom: 0, icon: 'circle', itemWidth: 8, itemHeight: 8, textStyle: { color: '#64748b', fontSize: 12 } },
      series: [{
        type: 'pie',
        radius: ['50%', '74%'],
        center: ['50%', '44%'],
        itemStyle: { borderRadius: 6, borderColor: '#fff', borderWidth: 2 },
        label: { show: false },
        data: data.value.platforms.map((p) => ({ name: p.name, value: p.value })),
      }],
    })
  }
  if (lineRef.value) {
    lineChart = echarts.init(lineRef.value)
    lineChart.setOption({
      grid: { top: 18, right: 16, bottom: 36, left: 42 },
      tooltip: { trigger: 'axis' },
      legend: { data: ['实际', 'AI 预测'], bottom: 0, icon: 'roundRect', itemWidth: 12, itemHeight: 4, textStyle: { color: '#64748b', fontSize: 12 } },
      xAxis: {
        type: 'category',
        data: data.value.forecast.map((f) => f.day),
        axisLine: { lineStyle: { color: '#e2e8f0' } },
        axisTick: { show: false },
        axisLabel: { color: '#64748b', fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        splitLine: { lineStyle: { color: '#f1f5f9' } },
        axisLabel: { color: '#64748b', fontSize: 11 },
      },
      series: [
        {
          name: '实际',
          type: 'line',
          smooth: 0.35,
          symbolSize: 6,
          itemStyle: { color: '#2563eb' },
          lineStyle: { width: 2.5 },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: 'rgba(37, 99, 235, 0.18)' },
              { offset: 1, color: 'rgba(37, 99, 235, 0.01)' },
            ]),
          },
          data: data.value.forecast.map((f) => f.actual),
        },
        {
          name: 'AI 预测',
          type: 'line',
          smooth: 0.35,
          symbolSize: 5,
          itemStyle: { color: '#7c3aed' },
          lineStyle: { width: 2, type: 'dashed' },
          data: data.value.forecast.map((f) => f.forecast),
        },
      ],
    })
  }
  window.addEventListener('resize', onResize)
})

function onResize() {
  pieChart?.resize()
  lineChart?.resize()
}

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  pieChart?.dispose()
  lineChart?.dispose()
})
</script>

<style scoped>
.sentiment { padding: 12px 16px; border-radius: 8px; font-weight: 600; text-align: center; margin-bottom: 12px; }
.sentiment.positive { background: #eaf8f0; color: #27ae60; }
.sentiment.neutral { background: #eef1fb; color: #5b6cff; }
.sentiment.negative { background: #fdeeee; color: #e74c3c; }
.src-block { background: #f7f8fd; border-radius: 8px; padding: 10px 12px; }
.src-label { font-size: 12px; color: var(--muted); }
.src-value { font-weight: 700; margin-top: 2px; }
</style>
