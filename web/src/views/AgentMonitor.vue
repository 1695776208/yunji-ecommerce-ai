<template>
  <div class="page-container">
    <PageHeader title="Agent 观测看板" subtitle="实时查看四层架构状态、三态熔断器、LangGraph 拓扑与调用 Trace 明细">
      <template #actions>
        <el-select v-model="scene" placeholder="全部场景" clearable style="width: 170px" @change="loadTraces">
          <el-option label="全部场景" value="" />
          <el-option label="customer_graph" value="customer_graph" />
          <el-option label="customer_agent" value="customer_agent" />
          <el-option label="ops_agent" value="ops_agent" />
          <el-option label="approval_graph" value="approval_graph" />
          <el-option label="llm_chat" value="llm_chat" />
          <el-option label="llm_structured" value="llm_structured" />
        </el-select>
        <el-button :loading="loading" type="primary" @click="loadAll">刷新</el-button>
        <el-popconfirm title="确定清空内存中的追踪记录吗？（不会删 JSONL 日志）" @confirm="onClear">
          <template #reference>
            <el-button plain type="danger">清空内存</el-button>
          </template>
        </el-popconfirm>
      </template>
    </PageHeader>

    <!-- 核心 KPI 卡片 -->
    <div class="kpi-grid">
      <StatCard label="追踪调用数" :value="summary.count" hint="内存缓冲最近 500 条" icon="DataLine" tone="default" />
      <StatCard label="P50 延迟" :value="summary.p50LatencyMs" unit="ms" :hint="`均耗 ${summary.avgLatencyMs} ms`" icon="Timer" tone="info" />
      <StatCard label="P95 延迟" :value="summary.p95LatencyMs" unit="ms" hint="长尾响应监控" icon="Stopwatch" :tone="summary.p95LatencyMs > 5000 ? 'warn' : 'success'" />
      <StatCard label="累计 Token" :value="summary.totalTokens.toLocaleString()" :hint="`入 ${summary.totalPromptTokens} / 出 ${summary.totalCompletionTokens}`" icon="Coin" tone="default" />
      <StatCard label="降级 / 错误率" :value="`${pct(summary.fallbackRate)} / ${pct(summary.errorRate)}`" hint="主备切换与异常占比" icon="Warning" :tone="summary.errorRate > 0.05 ? 'danger' : 'warn'" />
      <StatCard label="缓存命中 / 拦截率" :value="`${pct(summary.cacheHitRate)} / ${pct(summary.blockRate)}`" hint="语义缓存与合规门禁" icon="Checked" tone="success" />
    </div>

    <!-- 四层架构拓扑与组件状态 -->
    <el-row v-if="topology" :gutter="16" style="margin-top: 16px">
      <el-col :span="8">
        <div class="card h-full">
          <div class="flex-between">
            <div class="card-title" style="margin: 0">模型网关 &amp; 熔断器</div>
            <el-tag :type="breakerTagType" effect="dark" size="small">
              {{ topology.modelGateway.circuitBreaker?.state || 'CLOSED' }}
            </el-tag>
          </div>
          <div class="kv-list">
            <div class="kv"><span>执行引擎</span><b>{{ topology.modelGateway.engine }}</b></div>
            <div class="kv"><span>主模型</span><b>{{ topology.modelGateway.primaryModel }}</b></div>
            <div class="kv"><span>备用模型</span><b>{{ topology.modelGateway.fallbackConfigured ? topology.modelGateway.fallbackModel : '未配置' }}</b></div>
            <div class="kv"><span>网关最大重试</span><b>{{ topology.modelGateway.maxRetries }} 次</b></div>
            <div class="kv"><span>熔断连续失败</span><b>{{ topology.modelGateway.circuitBreaker?.failures ?? 0 }} / {{ topology.modelGateway.circuitBreaker?.threshold ?? 3 }}</b></div>
          </div>
        </div>
      </el-col>

      <el-col :span="8">
        <div class="card h-full">
          <div class="card-title">能力层组件</div>
          <div class="kv-list">
            <div class="kv"><span>Cross-Encoder 精排</span><el-tag size="small" :type="topology.capabilities.reranker?.enabled ? 'success' : 'info'">{{ topology.capabilities.reranker?.enabled ? '已开启' : '未开启' }}</el-tag></div>
            <div class="kv"><span>语义缓存</span><b>{{ topology.capabilities.semanticCache?.entries ?? 0 }} 条（命中 {{ pct(topology.capabilities.semanticCache?.hitRate ?? 0) }}）</b></div>
            <div class="kv"><span>滑窗记忆</span><b>{{ topology.capabilities.memory?.cachedSessions ?? 0 }} 个摘要缓存</b></div>
            <div class="kv"><span>ReAct 运维工具</span><b>{{ topology.capabilities.opsTools?.length ?? 0 }} 个</b></div>
          </div>
          <div class="tag-wrap">
            <el-tag v-for="t in topology.capabilities.opsTools || []" :key="t.name" size="small" effect="plain">
              {{ t.name }}
            </el-tag>
          </div>
        </div>
      </el-col>

      <el-col :span="8">
        <div class="card h-full">
          <div class="card-title">LangGraph 三图编排</div>
          <div v-for="(g, key) in graphList" :key="key" class="graph-block">
            <div class="graph-head">
              <b>{{ g.label }}</b>
              <span class="muted">{{ (g.data?.nodes || []).length }} 节点 · {{ g.data?.engine || 'langgraph' }}</span>
            </div>
            <div class="tag-wrap">
              <el-tag v-for="n in g.data?.nodes || []" :key="n" size="small" type="info" effect="light">{{ n }}</el-tag>
            </div>
          </div>
        </div>
      </el-col>
    </el-row>

    <!-- Trace 明细表 -->
    <div class="card" style="margin-top: 16px">
      <div class="flex-between" style="margin-bottom: 12px">
        <div class="card-title" style="margin: 0">最近调用轨迹（Trace 明细）</div>
        <span class="muted" style="font-size: 12px">共 {{ traces.length }} 条 · 持久化文件：server/data/traces/llm_traces.jsonl</span>
      </div>

      <el-table :data="traces" size="small" stripe empty-text="暂无追踪记录（触发一次客服/运营助手/审批接口后刷新）">
        <el-table-column label="时间" width="160">
          <template #default="{ row }">{{ fmtTime(row.timestamp) }}</template>
        </el-table-column>
        <el-table-column prop="traceId" label="Trace ID" width="145" />
        <el-table-column prop="scene" label="场景" width="135">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ row.scene }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="route" label="路由" width="140" show-overflow-tooltip />
        <el-table-column prop="model" label="模型" width="135" show-overflow-tooltip />
        <el-table-column label="状态 / 标记" width="210">
          <template #default="{ row }">
            <el-tag size="small" :type="statusTag(row.status)">{{ row.status }}</el-tag>
            <el-tag v-if="row.blocked" size="small" type="danger" style="margin-left: 4px">合规拦截</el-tag>
            <el-tag v-if="row.fallbackUsed" size="small" type="warning" style="margin-left: 4px">已降级</el-tag>
            <el-tag v-if="row.cacheHit" size="small" type="success" style="margin-left: 4px">缓存命中</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="Token (入/出)" width="120" align="right">
          <template #default="{ row }">{{ row.totalTokens ? `${row.promptTokens}/${row.completionTokens}` : '-' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="95" align="right">
          <template #default="{ row }">{{ row.latencyMs }} ms</template>
        </el-table-column>
        <el-table-column label="工具 / 执行步骤 / 错误" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.error" style="color: #dc2626">{{ row.error }}</span>
            <span v-else-if="row.toolsCalled?.length">工具：{{ row.toolsCalled.join(', ') }}</span>
            <span v-else-if="row.meta?.steps?.length">{{ row.meta.steps.join(' → ') }}</span>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
      </el-table>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import PageHeader from '@/components/PageHeader.vue'
import StatCard from '@/components/StatCard.vue'
import { api } from '@/api/client'

interface TraceSummary {
  count: number
  errorRate: number
  fallbackRate: number
  cacheHitRate: number
  blockRate: number
  p50LatencyMs: number
  p95LatencyMs: number
  avgLatencyMs: number
  totalPromptTokens: number
  totalCompletionTokens: number
  totalTokens: number
}

const emptySummary = (): TraceSummary => ({
  count: 0,
  errorRate: 0,
  fallbackRate: 0,
  cacheHitRate: 0,
  blockRate: 0,
  p50LatencyMs: 0,
  p95LatencyMs: 0,
  avgLatencyMs: 0,
  totalPromptTokens: 0,
  totalCompletionTokens: 0,
  totalTokens: 0,
})

const loading = ref(false)
const scene = ref('')
const summary = ref<TraceSummary>(emptySummary())
const traces = ref<any[]>([])
const topology = ref<any>(null)

const pct = (v: number) => `${((v || 0) * 100).toFixed(1)}%`

const fmtTime = (iso: string) => {
  if (!iso) return '-'
  return iso.replace('T', ' ').slice(0, 19)
}

const statusTag = (s: string) => {
  if (s === 'ok') return 'success'
  if (s === 'degraded' || s === 'interrupted') return 'warning'
  if (s === 'error') return 'danger'
  return 'info'
}

const breakerTagType = computed(() => {
  const st = topology.value?.modelGateway?.circuitBreaker?.state
  if (st === 'OPEN') return 'danger'
  if (st === 'HALF_OPEN') return 'warning'
  return 'success'
})

const graphList = computed(() => {
  const o = topology.value?.orchestration
  if (!o) return []
  return [
    { label: 'C 端客服状态图', data: o.customerGraph },
    { label: 'B 端运营 ReAct', data: o.opsReActGraph },
    { label: '高风险人工审批图', data: o.approvalGraph },
  ]
})

async function loadTopology() {
  topology.value = await api<any>('/agent/topology')
}

async function loadTraces() {
  const q = scene.value ? `?limit=100&scene=${encodeURIComponent(scene.value)}` : '?limit=100'
  const res = await api<{ summary: TraceSummary; traces: any[] }>(`/agent/traces${q}`)
  summary.value = res.summary || emptySummary()
  traces.value = res.traces || []
}

async function loadAll() {
  loading.value = true
  try {
    await Promise.all([loadTopology(), loadTraces()])
  } catch (err: any) {
    ElMessage.error(err?.message || '加载 Agent 观测数据失败，请确认后端已启动')
  } finally {
    loading.value = false
  }
}

async function onClear() {
  await api('/agent/traces/clear', { method: 'POST' })
  ElMessage.success('已清空内存缓冲')
  await loadTraces()
}

onMounted(loadAll)
</script>

<style scoped>
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}
.h-full { height: 100%; }
.flex-between { display: flex; justify-content: space-between; align-items: center; }
.kv-list { margin-top: 10px; display: flex; flex-direction: column; gap: 8px; }
.kv {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  color: #475569;
  border-bottom: 1px dashed #f1f5f9;
  padding-bottom: 6px;
}
.kv b { color: #0f172a; font-weight: 600; }
.tag-wrap { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.graph-block { margin-top: 10px; padding-bottom: 8px; border-bottom: 1px dashed #f1f5f9; }
.graph-block:last-child { border-bottom: none; padding-bottom: 0; }
.graph-head { display: flex; justify-content: space-between; font-size: 13px; color: #0f172a; }
.muted { color: #94a3b8; font-size: 12px; }
@media (max-width: 1200px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
