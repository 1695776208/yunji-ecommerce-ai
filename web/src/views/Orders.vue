<template>
  <div class="page-container">
    <PageHeader title="订单与售后" subtitle="订单履约、物流轨迹、退货退款与转人工全流程">
      <template #actions>
        <el-button :icon="Refresh" @click="load">刷新</el-button>
      </template>
    </PageHeader>

    <div class="stat-grid">
      <StatCard label="全部订单" :value="orders.length" icon="ShoppingCart" tone="default" hint="真实库表聚合" />
      <StatCard label="待发货" :value="counts['已付款'] ?? 0" icon="Van" tone="warn" hint="买家已付款待发" />
      <StatCard label="退款中" :value="counts['退款中'] ?? 0" icon="WarningFilled" tone="danger" hint="需今日优先处理" />
      <StatCard label="已完成" :value="counts['已完成'] ?? 0" icon="CircleCheck" tone="success" hint="已履约闭环订单" />
    </div>

    <div class="card">
      <div class="toolbar">
        <div class="seg">
          <button
            v-for="tab in statusTabs"
            :key="tab.value"
            type="button"
            class="seg-item"
            :class="{ active: status === tab.value }"
            @click="status = tab.value"
          >
            {{ tab.label }}
            <span class="seg-count">{{ tab.count }}</span>
          </button>
        </div>
        <div class="toolbar-spacer" />
        <el-input v-model="keyword" placeholder="搜索订单号 / 客户 / 商品" clearable style="width: 260px" :prefix-icon="Search" />
      </div>
      <el-table :data="pagedOrders" stripe>
        <el-table-column prop="id" label="订单号" width="170" />
        <el-table-column prop="customer" label="客户" width="90" />
        <el-table-column prop="product" label="商品" min-width="180" />
        <el-table-column prop="channel" label="来源" width="92">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" :type="row.channel === '种子' ? 'info' : 'success'">{{ row.channel || '后台' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="amount" label="金额" width="90"><template #default="{ row }">¥{{ row.amount }}</template></el-table-column>
        <el-table-column prop="status" label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small">{{ row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="logistics" label="物流" min-width="180" />
        <el-table-column prop="createdAt" label="下单时间" width="170" />
        <el-table-column label="操作" width="260" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="view(row)">详情</el-button>
            <el-button v-if="row.status === '待付款'" link type="warning" size="small" @click="goPay(row)">收款</el-button>
            <el-button v-if="row.status === '已付款'" link type="primary" size="small" @click="ship(row)">发货</el-button>
            <el-button v-if="row.status === '已付款'" link type="danger" size="small" @click="refund(row)">退款</el-button>
            <el-button v-if="row.status === '退款中'" link type="success" size="small" @click="approve(row)">同意退款</el-button>
          </template>
        </el-table-column>
      </el-table>
      <TablePager
        v-model:page="page"
        v-model:pageSize="pageSize"
        :total="filtered.length"
        :page-sizes="[10, 20, 50]"
        label="笔订单"
      />
    </div>

    <!-- 收款 / 演示支付 -->
    <el-dialog v-model="payVisible" title="订单收款" width="520px">
      <template v-if="payTarget">
        <el-alert
          v-if="payMode === 'mock'"
          type="warning"
          :closable="false"
          show-icon
          title="当前是演示支付（未配置微信支付商户号）"
          style="margin-bottom: 14px"
        >
          <div style="font-size: 12px; line-height: 1.8">
            不会产生真实扣款。缺：{{ payBlockers.join('、') }}。<br />
            在 server/.env 补齐后重启后端，这里会自动切到真实微信支付。
          </div>
        </el-alert>

        <el-descriptions :column="1" border size="small">
          <el-descriptions-item label="订单号">{{ payTarget.id }}</el-descriptions-item>
          <el-descriptions-item label="商品">{{ payTarget.product }}</el-descriptions-item>
          <el-descriptions-item label="应收金额">¥{{ payTarget.amount }}</el-descriptions-item>
        </el-descriptions>

        <template v-if="codeUrl">
          <div class="card-title" style="margin-top: 16px">微信扫码支付</div>
          <el-input v-model="codeUrl" readonly type="textarea" :rows="3" style="margin-top: 8px" />
          <div class="muted" style="font-size: 12px; margin-top: 6px; line-height: 1.7">
            把这段 code_url 生成二维码即可扫码付款（本页面不内置二维码渲染）。
            支付结果以微信回调为准，收到后订单会自动变「已付款」。
          </div>
        </template>

        <el-alert
          v-if="payError"
          type="error"
          :closable="false"
          :title="payError"
          style="margin-top: 14px"
        />
      </template>
      <template #footer>
        <el-button @click="payVisible = false">关闭</el-button>
        <el-button
          v-if="payMode === 'mock'"
          type="primary"
          :loading="paying"
          @click="mockPay"
        >模拟已付款（不扣款）</el-button>
        <el-button
          v-else
          type="primary"
          :loading="paying"
          @click="createNativePay"
        >生成支付链接</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="detailVisible" title="订单详情" width="560px">
      <template v-if="current">
        <el-descriptions :column="2" border>
          <el-descriptions-item label="订单号">{{ current.id }}</el-descriptions-item>
          <el-descriptions-item label="客户">{{ current.customer }}</el-descriptions-item>
          <el-descriptions-item label="商品">{{ current.product }}</el-descriptions-item>
          <el-descriptions-item label="金额">¥{{ current.amount }}</el-descriptions-item>
          <el-descriptions-item label="状态">{{ current.status }}</el-descriptions-item>
          <el-descriptions-item label="物流">{{ current.logistics }}</el-descriptions-item>
        </el-descriptions>
        <div class="card-title" style="margin-top: 18px">物流轨迹</div>
        <el-timeline>
          <el-timeline-item timestamp="2026-12-11 09:30" placement="top"><p style="margin: 0">已发货，包裹已揽收</p></el-timeline-item>
          <el-timeline-item timestamp="2026-12-10 12:03" placement="top"><p style="margin: 0">买家已付款</p></el-timeline-item>
          <el-timeline-item timestamp="2026-12-10 12:00" placement="top"><p style="margin: 0">订单创建</p></el-timeline-item>
        </el-timeline>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search, Refresh } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import StatCard from '@/components/StatCard.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK } from '@/api/client'
import { adaptOrders } from '@/api/adapters'
import { mockOrders } from '@/api/mock'
import type { Order } from '@/types'

const orders = ref<Order[]>([])
const keyword = ref('')
const status = ref('')
const page = ref(1)
const pageSize = ref(10)
const detailVisible = ref(false)
const current = ref<Order | null>(null)

async function load() {
  if (IS_MOCK) {
    orders.value = mockOrders
    return
  }
  const resp = await api<never>('/orders?size=200')
  orders.value = adaptOrders(resp)
}

onMounted(load)

const counts = computed(() => {
  const map: Record<string, number> = {}
  for (const o of orders.value) map[o.status] = (map[o.status] ?? 0) + 1
  return map
})

const statusTabs = computed(() => [
  { label: '全部', value: '', count: orders.value.length },
  { label: '待付款', value: '待付款', count: counts.value['待付款'] ?? 0 },
  { label: '已付款', value: '已付款', count: counts.value['已付款'] ?? 0 },
  { label: '已发货', value: '已发货', count: counts.value['已发货'] ?? 0 },
  { label: '已完成', value: '已完成', count: counts.value['已完成'] ?? 0 },
  { label: '退款中', value: '退款中', count: counts.value['退款中'] ?? 0 },
  { label: '已退款', value: '已退款', count: counts.value['已退款'] ?? 0 },
])

const filtered = computed(() => orders.value.filter((o) => {
  if (keyword.value && !o.id.includes(keyword.value) && !o.product.includes(keyword.value) && !o.customer.includes(keyword.value)) return false
  if (status.value && o.status !== status.value) return false
  return true
}))

const pagedOrders = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filtered.value.slice(start, start + pageSize.value)
})

watch([keyword, status], () => {
  page.value = 1
})

function statusType(s: Order['status']) {
  if (s === '已完成') return 'success'
  if (s === '退款中' || s === '已退款') return 'danger'
  if (s === '待付款') return 'info'
  return 'warning'
}
function view(row: Order) { current.value = row; detailVisible.value = true }

async function changeStatus(row: Order, target: Order['status'], tip: string) {
  if (IS_MOCK) {
    row.status = target
    if (target === '已发货') row.logistics = 'SF9876543210 · 运输中'
    return ElMessage.success(tip)
  }
  try {
    await api(`/orders/${row.id}/status`, {
      method: 'PATCH',
      body: JSON.stringify({ status: target }),
    })
    ElMessage.success(tip)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

const ship = (row: Order) => changeStatus(row, '已发货', '已发货，物流节点已生成')
const approve = (row: Order) => changeStatus(row, '已退款', '已同意退款，款项原路返回')

// ---------- 收款 / 退款 ----------
const payVisible = ref(false)
const payTarget = ref<Order | null>(null)
const payMode = ref<'wxpay' | 'mock' | ''>('')
const payBlockers = ref<string[]>([])
const codeUrl = ref('')
const payError = ref('')
const paying = ref(false)

async function loadPayConfig() {
  if (IS_MOCK) {
    payMode.value = 'mock'
    return
  }
  try {
    const cfg = await api<{ mode: 'wxpay' | 'mock'; blockers: string[] }>('/pay/config')
    payMode.value = cfg.mode
    payBlockers.value = cfg.blockers ?? []
  } catch {
    payMode.value = ''
  }
}

async function goPay(row: Order) {
  payTarget.value = row
  codeUrl.value = ''
  payError.value = ''
  payVisible.value = true
  if (!payMode.value) await loadPayConfig()
}

async function mockPay() {
  if (!payTarget.value) return
  if (IS_MOCK) {
    ElMessage.info('Mock 模式不写库')
    return
  }
  try {
    await ElMessageBox.confirm(
      '这会把订单标记为「已付款」，但不会产生任何真实扣款。继续？',
      '演示支付',
      { type: 'warning', confirmButtonText: '模拟已付款', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  paying.value = true
  try {
    await api('/pay/mock-pay', {
      method: 'POST',
      body: JSON.stringify({ orderId: payTarget.value.id }),
    })
    ElMessage.success('已标记为已付款（演示，无真实资金流水）')
    payVisible.value = false
    await load()
  } catch (e) {
    payError.value = (e as Error).message
  } finally {
    paying.value = false
  }
}

async function createNativePay() {
  if (!payTarget.value) return
  paying.value = true
  payError.value = ''
  try {
    const resp = await api<{ mode: string; codeUrl?: string; tip?: string }>('/pay/prepay', {
      method: 'POST',
      body: JSON.stringify({ orderId: payTarget.value.id, channel: 'native' }),
    })
    codeUrl.value = resp.codeUrl ?? ''
    if (!codeUrl.value) payError.value = resp.tip || '微信未返回支付链接'
  } catch (e) {
    payError.value = (e as Error).message
  } finally {
    paying.value = false
  }
}

async function refund(row: Order) {
  try {
    await ElMessageBox.confirm(
      `将对订单 ${row.id}（¥${row.amount}）发起全额退款。确定？`,
      '发起退款',
      { type: 'warning', confirmButtonText: '确认退款', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  if (IS_MOCK) {
    ElMessage.info('Mock 模式不写库')
    return
  }
  try {
    const resp = await api<{ orderStatus: string; warning?: string }>('/pay/refund', {
      method: 'POST',
      body: JSON.stringify({ orderId: row.id, reason: '后台发起退款' }),
    })
    if (resp.warning) ElMessage.warning(resp.warning)
    else ElMessage.success('退款已提交，最终状态以微信回调为准')
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

onMounted(loadPayConfig)
</script>

<style scoped>
.stat-card :deep(.stat-label) { color: var(--muted); font-size: 13px; }
.stat-card :deep(.stat-value) { font-size: 26px; font-weight: 700; margin-top: 10px; }
</style>
