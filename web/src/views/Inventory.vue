<template>
  <div class="page-container">
    <PageHeader
      title="库存预测与供销"
      :subtitle="`基于历史销量的备货测算：提前期 ${LEAD_TIME} 天、95% 服务水平。数据每 60 秒可手动刷新，口径在表格里逐行标注。`"
    >
      <template #tag>
        <span class="badge badge-info">数据源 · MySQL</span>
      </template>
      <template #actions>
        <el-button :icon="Download" @click="exportList">导出补货清单</el-button>
        <el-button type="primary" :icon="MagicStick" :loading="loading" @click="load">
          重新计算备货
        </el-button>
      </template>
    </PageHeader>

    <div v-if="IS_MOCK" class="notice notice-warn" style="margin-bottom: 16px">
      <span>当前处于 Mock 演示模式（VITE_USE_MOCK=true），页面不会读真实库存。关闭后即可看到 MySQL 实数据。</span>
    </div>

    <!-- KPI -->
    <div class="kpi-grid">
      <StatCard label="在售 SKU" :value="kpi.skuTotal" icon="Goods" hint="按商品状态=在售统计" />
      <StatCard
        label="缺货 / 紧急"
        :value="`${kpi.outOfStock} / ${kpi.urgent - kpi.outOfStock}`"
        icon="WarningFilled"
        tone="danger"
        :hint="`可用天数 ≤ ${LEAD_TIME} 天即为紧急`"
      />
      <StatCard
        label="建议补货"
        :value="kpi.restockTotal"
        unit="件"
        icon="Box"
        tone="warn"
        :hint="`采购金额约 ${money(kpi.restockAmount)}`"
      />
      <StatCard
        label="库存资金占用"
        :value="money(kpi.stockValue)"
        icon="Money"
        tone="info"
        :hint="`当前在库 ${kpi.stockTotal} 件 × 成本价`"
      />
      <StatCard
        label="整体可维持"
        :value="kpi.coverDays ?? '—'"
        unit="天"
        icon="Timer"
        :hint="`未来 7 天预计出货 ${kpi.forecast7d} 件（估算）`"
      />
      <StatCard
        label="动销率"
        :value="(kpi.sellThrough * 100).toFixed(1)"
        unit="%"
        icon="TrendCharts"
        :hint="`已售 / (已售 + 在库)`"
      />
    </div>

    <el-row :gutter="16">
      <!-- 备货预警列表 -->
      <el-col :xs="24" :lg="17">
        <div class="card table-card">
          <div class="card-head">
            <div>
              <div class="card-title">备货预警清单</div>
              <div class="card-sub">按紧急度排序，点行展开单个 SKU 的补货测算过程</div>
            </div>
          </div>

          <div class="filter-row">
            <div class="seg">
              <button
                v-for="lv in levelTabs"
                :key="lv.name"
                class="seg-item"
                :class="{ active: activeLevel === lv.value }"
                @click="activeLevel = lv.value"
              >
                {{ lv.label }}
                <span class="seg-count">{{ lv.count }}</span>
              </button>
            </div>
            <div class="toolbar-spacer" />
            <el-select v-model="platform" placeholder="全部平台" clearable size="default" style="width: 128px">
              <el-option v-for="p in platformOptions" :key="p" :label="p" :value="p" />
            </el-select>
            <el-input
              v-model="keyword"
              placeholder="搜索商品名"
              clearable
              :prefix-icon="Search"
              style="width: 190px"
            />
          </div>

          <el-table
            v-loading="loading"
            :data="pagedItems"
            row-key="id"
            :row-class-name="rowClass"
            @row-click="openDetail"
            style="width: 100%"
          >
            <el-table-column label="商品" min-width="260">
              <template #default="{ row }">
                <div class="cell-product">
                  <img v-if="row.image" :src="row.image" class="thumb" alt="" />
                  <div v-else class="thumb-fallback">{{ row.title.slice(0, 1) }}</div>
                  <div style="min-width: 0">
                    <div class="t">{{ row.title }}</div>
                    <div class="s">
                      {{ row.platform }} · {{ money(row.price) }}
                      <span class="dot-sep">·</span>
                      <span class="num">库存 {{ row.stock }}</span>
                    </div>
                  </div>
                </div>
              </template>
            </el-table-column>

            <el-table-column label="预警" width="88">
              <template #default="{ row }">
                <span class="badge" :class="levelBadge(row.level)">{{ row.level }}</span>
              </template>
            </el-table-column>

            <el-table-column label="可维持" width="92" align="right">
              <template #default="{ row }">
                <span class="num" :class="row.daysLeft <= LEAD_TIME ? 'text-danger' : ''">
                  {{ row.daysLeft >= 999 ? '—' : row.daysLeft + ' 天' }}
                </span>
              </template>
            </el-table-column>

            <el-table-column label="日均销量" width="120" align="right">
              <template #default="{ row }">
                <div class="num">{{ row.dailyAvg }}</div>
                <span class="basis" :title="basisTip(row.basis)">{{ row.basis }}</span>
              </template>
            </el-table-column>

            <el-table-column label="建议补货" width="96" align="right">
              <template #default="{ row }">
                <strong class="num">{{ row.restock }}</strong>
                <div class="basis">件</div>
              </template>
            </el-table-column>

            <el-table-column label="建议下单日" width="124">
              <template #default="{ row }">
                <span class="num" :class="row.suggestDate <= today ? 'text-danger' : ''">{{ row.suggestDate }}</span>
                <div class="basis">{{ row.suggestDate <= today ? '已到必须下单' : '提前期前' }}</div>
              </template>
            </el-table-column>

            <el-table-column label="动销 / 趋势" width="132">
              <template #default="{ row }">
                <span class="badge" :class="velocityBadge(row.velocity)">{{ row.velocity }}</span>
                <div class="trend" :class="trendClass(row.trend)">
                  {{ trendIcon(row.trend) }} {{ row.trend }}
                  <span v-if="row.trend !== '平稳' && row.trendRate" class="num">
                    {{ (row.trendRate * 100).toFixed(0) }}%
                  </span>
                </div>
              </template>
            </el-table-column>

            <el-table-column label="置信度" width="110">
              <template #default="{ row }">
                <el-progress
                  :percentage="Math.round(row.confidence * 100)"
                  :stroke-width="6"
                  :show-text="false"
                  :color="confColor(row.confidence)"
                />
                <div class="basis">{{ (row.confidence * 100).toFixed(0) }}% · {{ row.daysWithData }} 天实单</div>
              </template>
            </el-table-column>

            <el-table-column label="操作" width="76" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click.stop="openDetail(row)">测算</el-button>
              </template>
            </el-table-column>

            <template #empty>
              <el-empty :description="emptyText" :image-size="70" />
            </template>
          </el-table>
          <TablePager
            v-model:page="page"
            v-model:pageSize="pageSize"
            :total="filtered.length"
            :page-sizes="[10, 20, 50]"
            label="个 SKU"
          />
        </div>
      </el-col>

      <!-- 右侧：曲线 + 结构 -->
      <el-col :xs="24" :lg="7">
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">近 14 天实单销量</div>
              <div class="card-sub">来自 orders 表逐日汇总，未做任何平滑</div>
            </div>
          </div>
          <div ref="trendRef" class="trend-chart" />
          <div class="chart-foot">
            总计 <strong>{{ trendTotal }}</strong> 件 ·
            {{ hasRealOrders ? '有实单样本，单 SKU 日均优先取实单' : '近 14 天无实单，日均改用「累计销量 / 90 天」估算' }}
          </div>
        </div>

        <div class="card" style="margin-top: 16px">
          <div class="card-title">平台库存结构</div>
          <div v-for="p in overview.platforms" :key="p.name" class="plat-row">
            <div class="plat-head">
              <span>{{ p.name }}</span>
              <span class="muted">{{ p.sku }} SKU · {{ money(p.stockValue) }}</span>
            </div>
            <div class="plat-bar">
              <div class="plat-bar-fill" :style="{ width: barWidth(p.stockValue) }" />
            </div>
          </div>
          <el-empty v-if="!overview.platforms.length" description="暂无数据" :image-size="56" />
        </div>

        <div class="card" style="margin-top: 16px">
          <div class="card-title">动销分级</div>
          <div class="vel-grid">
            <div v-for="v in overview.velocity" :key="v.name" class="vel-cell">
              <div class="vel-num">{{ v.count }}</div>
              <div class="vel-name">{{ v.name }}</div>
            </div>
          </div>
          <div class="card-sub" style="margin-top: 10px">
            爆款/畅销优先保供，滞销建议做限时折扣清库存。
          </div>
        </div>
      </el-col>
    </el-row>

    <!-- 促销建议 -->
    <div class="card" style="margin-top: 16px">
      <div class="card-head">
        <div>
          <div class="card-title">动销建议</div>
          <div class="card-sub">规则来自 forecast.promotion_hint：滞销清货 / 爆款追加 / 高库存低动销</div>
        </div>
      </div>
      <div v-if="promotions.length">
        <div class="promo-grid">
          <div v-for="p in pagedPromotions" :key="p.id" class="promo-item">
            <span class="badge" :class="promoBadge(p.promotion)">{{ promoTag(p.promotion) }}</span>
            <div class="promo-title">{{ p.title }}</div>
            <div class="promo-text">{{ p.promotion }}</div>
          </div>
        </div>
        <TablePager
          v-model:page="promoPage"
          v-model:pageSize="promoSize"
          :total="promotions.length"
          :page-sizes="[6, 12, 24]"
          label="条建议"
        />
      </div>
      <el-empty v-else description="当前没有触发促销规则的 SKU" :image-size="60" />
    </div>

    <!-- 单 SKU 测算抽屉 -->
    <el-drawer v-model="drawer" title="备货测算" size="440px">
      <div v-if="detail" class="detail">
        <div class="detail-head">
          <img v-if="detail.image" :src="detail.image" class="thumb-lg" alt="" />
          <div v-else class="thumb-lg thumb-fallback">{{ detail.title.slice(0, 1) }}</div>
          <div>
            <div class="detail-title">{{ detail.title }}</div>
            <div class="card-sub">
              {{ detail.platform }} · {{ money(detail.price) }} · 库存 {{ detail.stock }}
            </div>
          </div>
        </div>

        <div class="explain">{{ detail.explain }}</div>

        <div class="detail-grid">
          <div class="dg-item"><span>日均销量</span><strong>{{ detail.dailyAvg }}</strong></div>
          <div class="dg-item"><span>口径</span><strong>{{ detail.basis }}</strong></div>
          <div class="dg-item"><span>安全库存</span><strong>{{ detail.safetyStock }}</strong></div>
          <div class="dg-item"><span>目标库存</span><strong>{{ detail.targetStock }}</strong></div>
          <div class="dg-item"><span>可维持</span><strong>{{ detail.daysLeft >= 999 ? '—' : detail.daysLeft + ' 天' }}</strong></div>
          <div class="dg-item"><span>建议补货</span><strong class="text-danger">{{ detail.restock }}</strong></div>
          <div class="dg-item"><span>采购金额</span><strong>{{ money(detail.restockAmount) }}</strong></div>
          <div class="dg-item"><span>建议下单日</span><strong>{{ detail.suggestDate }}</strong></div>
          <div class="dg-item"><span>动销分级</span><strong>{{ detail.velocity }}</strong></div>
          <div class="dg-item"><span>置信度</span><strong>{{ (detail.confidence * 100).toFixed(0) }}%</strong></div>
        </div>

        <div v-if="detail.promotion" class="notice notice-warn" style="margin-top: 14px">
          {{ detail.promotion }}
        </div>
      </div>
      <el-skeleton v-else :rows="6" animated />
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Download, MagicStick, Search } from '@element-plus/icons-vue'
import * as echarts from 'echarts'
import PageHeader from '@/components/PageHeader.vue'
import StatCard from '@/components/StatCard.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK } from '@/api/client'

const LEAD_TIME = 7
const today = new Date().toISOString().slice(0, 10)

interface Item {
  id: string
  title: string
  image: string
  platform: string
  status: string
  price: number
  cost: number
  stock: number
  sales: number
  dailyAvg: number
  basis: string
  safetyStock: number
  targetStock: number
  daysLeft: number
  restock: number
  level: string
  trend: string
  trendRate: number
  confidence: number
  velocity: string
  sellThrough: number
  stockValue: number
  restockAmount: number
  dailyRevenue: number
  suggestDate: string
  promotion: string
  daysWithData: number
  levelNote?: string
}

interface Overview {
  kpi: {
    skuTotal: number
    outOfStock: number
    urgent: number
    warning: number
    healthy: number
    stockTotal: number
    stockValue: number
    restockTotal: number
    restockAmount: number
    coverDays: number | null
    dailyAvgTotal: number
    forecast7d: number
    sellThrough: number
    avgDaysLeft: number
  }
  levels: { name: string; count: number }[]
  platforms: { name: string; sku: number; stock: number; stockValue: number }[]
  trend: { date: string; qty: number }[]
  velocity: { name: string; count: number }[]
  basisNote: string
  generatedAt: string
}

const emptyKpi = {
  skuTotal: 0, outOfStock: 0, urgent: 0, warning: 0, healthy: 0, stockTotal: 0,
  stockValue: 0, restockTotal: 0, restockAmount: 0, coverDays: null as number | null,
  dailyAvgTotal: 0, forecast7d: 0, sellThrough: 0, avgDaysLeft: 0,
}

const items = ref<Item[]>([])
const overview = ref<Overview>({
  kpi: { ...emptyKpi }, levels: [], platforms: [], trend: [], velocity: [], basisNote: '', generatedAt: '',
})
const loading = ref(false)
const activeLevel = ref('全部')
const platform = ref('')
const keyword = ref('')
const page = ref(1)
const pageSize = ref(10)
const promoPage = ref(1)
const promoSize = ref(6)
const drawer = ref(false)
const detail = ref<(Item & { explain: string }) | null>(null)
const trendRef = ref<HTMLElement>()
let chart: echarts.ECharts | null = null

const kpi = computed(() => overview.value.kpi)
const todayStr = today

const levelTabs = computed(() => {
  const map = new Map(overview.value.levels.map((l) => [l.name, l.count]))
  const total = items.value.length
  return [
    { name: '全部', label: '全部', value: '全部', count: total },
    ...['缺货', '紧急', '预警', '健康'].map((n) => ({
      name: n, label: n, value: n, count: map.get(n) ?? 0,
    })),
  ]
})

const platformOptions = computed(() => {
  const set = new Set(items.value.map((i) => i.platform).filter(Boolean))
  return Array.from(set)
})

const filtered = computed(() =>
  items.value.filter((i) => {
    if (activeLevel.value !== '全部' && i.level !== activeLevel.value) return false
    if (platform.value && i.platform !== platform.value) return false
    if (keyword.value && !i.title.includes(keyword.value)) return false
    return true
  }),
)

const pagedItems = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filtered.value.slice(start, start + pageSize.value)
})

const promotions = computed(() => items.value.filter((i) => i.promotion))

const pagedPromotions = computed(() => {
  const start = (promoPage.value - 1) * promoSize.value
  return promotions.value.slice(start, start + promoSize.value)
})

const trendTotal = computed(() =>
  overview.value.trend.reduce((s, p) => s + p.qty, 0).toFixed(0),
)

const hasRealOrders = computed(() => overview.value.trend.some((p) => p.qty > 0))

const emptyText = computed(() => {
  if (IS_MOCK) return 'Mock 模式不读真实库存'
  if (!items.value.length) return '暂无在售商品'
  return '该筛选条件下没有商品'
})

function money(v: number) {
  if (v === null || v === undefined) return '—'
  return `¥${Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`
}

function levelBadge(level: string) {
  return level === '缺货' ? 'badge-danger'
    : level === '紧急' ? 'badge-danger'
    : level === '预警' ? 'badge-warn'
    : 'badge-success'
}

function velocityBadge(v: string) {
  return v === '爆款' ? 'badge-danger' : v === '畅销' ? 'badge-warn'
    : v === '平销' ? 'badge-neutral' : 'badge-neutral'
}

function trendClass(t: string) {
  return t === '上升' ? 'delta-up' : t === '下降' ? 'delta-down' : 'delta-flat'
}

function trendIcon(t: string) {
  return t === '上升' ? '↑' : t === '下降' ? '↓' : '→'
}

function confColor(c: number) {
  return c >= 0.8 ? '#12b76a' : c >= 0.6 ? '#f79009' : '#98a1b8'
}

function basisTip(basis: string) {
  return basis === '近14天实单'
    ? '日均 = orders 表近 14 天该商品销量 / 14'
    : '日均 = 商品累计销量 / 90 天（无逐日流水时的估算口径）'
}

function promoTag(text: string) {
  if (text.includes('滞销')) return '清库存'
  if (text.includes('爆款')) return '追加备货'
  return '组合促销'
}

function promoBadge(text: string) {
  if (text.includes('滞销')) return 'badge-neutral'
  if (text.includes('爆款')) return 'badge-danger'
  return 'badge-warn'
}

function barWidth(v: number) {
  const max = Math.max(...overview.value.platforms.map((p) => p.stockValue), 1)
  return `${Math.max((v / max) * 100, 3)}%`
}

function rowClass({ row }: { row: Item }) {
  return row.level === '缺货' ? 'row-danger' : ''
}

async function load() {
  if (IS_MOCK) return
  loading.value = true
  try {
    const [ov, al] = await Promise.all([
      api<Overview>('/inventory/overview'),
      api<{ items: Item[]; levels: { name: string; count: number }[] }>('/inventory/alerts?size=300'),
    ])
    overview.value = ov
    items.value = al.items
    await nextTick()
    renderChart()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    loading.value = false
  }
}

async function openDetail(row: Item) {
  drawer.value = true
  detail.value = null
  try {
    detail.value = await api<Item & { explain: string }>(`/inventory/forecast/${row.id}`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

function renderChart() {
  if (!trendRef.value) return
  if (!chart) chart = echarts.init(trendRef.value)
  const trend = overview.value.trend
  chart.setOption(
    {
      grid: { top: 16, right: 12, bottom: 26, left: 36 },
      tooltip: {
        trigger: 'axis',
        valueFormatter: (v: number) => `${v} 件`,
      },
      xAxis: {
        type: 'category',
        data: trend.map((p) => p.date.slice(5)),
        axisLine: { lineStyle: { color: '#e6eaf3' } },
        axisTick: { show: false },
        axisLabel: { color: '#8a93a8', fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        minInterval: 1,
        splitLine: { lineStyle: { color: '#f0f3f9' } },
        axisLabel: { color: '#8a93a8', fontSize: 11 },
      },
      series: [
        {
          type: 'line',
          name: '实单销量',
          smooth: 0.3,
          symbol: 'circle',
          symbolSize: 5,
          data: trend.map((p) => p.qty),
          itemStyle: { color: '#2f6bff' },
          lineStyle: { width: 2.4 },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: 'rgba(47,107,255,0.22)' },
              { offset: 1, color: 'rgba(47,107,255,0.01)' },
            ]),
          },
        },
      ],
    },
    true,
  )
}

function exportList() {
  const head = [
    '商品', '平台', '当前库存', '日均销量', '日均口径', '安全库存', '目标库存',
    '可维持天数', '建议补货', '建议下单日', '动销分级', '预警等级', '成本价',
    '库存金额', '采购金额', '促销建议',
  ]
  const rows = [head]
  for (const i of filtered.value) {
    rows.push([
      i.title, i.platform, String(i.stock), String(i.dailyAvg), i.basis,
      String(i.safetyStock), String(i.targetStock),
      i.daysLeft >= 999 ? '' : String(i.daysLeft),
      String(i.restock), i.suggestDate, i.velocity, i.level,
      String(i.cost), String(i.stockValue), String(i.restockAmount), i.promotion || '',
    ])
  }
  const csv = '\ufeff' + rows.map((r) => r.map((c) => `"${c.replace(/"/g, '""')}"`).join(',')).join('\n')
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = `补货清单_${today}.csv`
  a.click()
  URL.revokeObjectURL(url)
  ElMessage.success(`已导出 ${filtered.value.length} 条（含日均口径列，便于对账）`)
}

const onResize = () => chart?.resize()

onMounted(async () => {
  await load()
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})

watch([activeLevel, platform, keyword], () => {
  page.value = 1
})
</script>

<style scoped>
.table-card { padding-bottom: 8px; }

.filter-row { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }

.text-danger { color: var(--danger); }

.basis { font-size: 11px; color: var(--muted); margin-top: 2px; line-height: 1.4; }

.dot-sep { color: #d6dbe8; margin: 0 4px; }

.trend { font-size: 11.5px; margin-top: 3px; font-weight: 600; }

.trend-chart { height: 178px; }

.chart-foot { font-size: 11.5px; color: var(--muted); margin-top: 8px; line-height: 1.6; }

.plat-row { margin-bottom: 12px; }
.plat-head { display: flex; justify-content: space-between; font-size: 12.5px; margin-bottom: 5px; }
.plat-bar { height: 7px; border-radius: 4px; background: #f0f3f9; overflow: hidden; }
.plat-bar-fill {
  height: 100%;
  border-radius: 4px;
  background: linear-gradient(90deg, #7aa2ff, #2f6bff);
  transition: width 0.4s ease;
}

.vel-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
.vel-cell { background: #f8fafd; border-radius: 10px; padding: 10px 6px; text-align: center; }
.vel-num { font-size: 19px; font-weight: 700; }
.vel-name { font-size: 11.5px; color: var(--muted); margin-top: 2px; }

.promo-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
.promo-item { border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; background: #fcfdff; }
.promo-title { font-size: 13px; font-weight: 600; margin: 8px 0 4px; line-height: 1.45; }
.promo-text { font-size: 12.5px; color: var(--text-2); line-height: 1.6; }

.detail-head { display: flex; gap: 12px; align-items: center; margin-bottom: 14px; }
.thumb-lg { width: 56px; height: 56px; border-radius: 12px; object-fit: cover; border: 1px solid var(--border); }
.detail-title { font-weight: 650; line-height: 1.45; }

.explain {
  background: var(--brand-50);
  border-radius: 10px;
  padding: 12px 14px;
  font-size: 12.5px;
  line-height: 1.8;
  color: #1a3fa8;
}

.detail-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 14px; }
.dg-item { background: #f8fafd; border-radius: 10px; padding: 10px 12px; }
.dg-item span { display: block; font-size: 11.5px; color: var(--muted); }
.dg-item strong { font-size: 15px; margin-top: 3px; display: block; }

:deep(.row-danger) { background: #fffbfa; }
:deep(.el-table__row) { cursor: pointer; }
</style>
