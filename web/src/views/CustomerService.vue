<template>
  <div class="page-container">
    <PageHeader
      title="运营 AI 助手与舆情"
      subtitle="管理后台专用：问商品档案 / 库存 / 紧急预警 / 订单 / 评论，数据全部来自库表；顾客客服在小程序端，不在此页"
    >
      <template #tag>
        <span class="badge" :class="llmReady ? 'badge-success' : 'badge-warn'">
          <span class="pulse" :class="{ ok: llmReady }" />
          {{ llmReady ? `${llmModel} 已接入` : '未接入大模型' }}
        </span>
      </template>
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="reloadAll">刷新</el-button>
        <el-button type="primary" :icon="Upload" @click="openImport">一键导入评论</el-button>
        <el-button plain :icon="Delete" :disabled="!opinion.total" @click="clearOpinions">清空舆情</el-button>
      </template>
    </PageHeader>

    <div v-if="!llmReady && configLoaded" class="notice notice-warn" style="margin-bottom: 16px">
      <span>
        后端未配置 <code>LLM_API_KEY</code>，问询由模板作答（数字仍然来自库表）。
        在 <code>server/.env</code> 填 Key 并重启后，同一套接口自动改由大模型组织语言。
      </span>
    </div>

    <el-row :gutter="16">
      <!-- 左：舆情 -->
      <el-col :xs="24" :lg="8">
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">舆情概览</div>
              <div class="card-sub">已分析 {{ opinion.total }} 条真实评论</div>
            </div>
            <span class="badge badge-neutral">{{ pendingReviews }} 条待导入</span>
          </div>

          <div class="senti-hero">
            <div class="senti-ring" :style="ringStyle">
              <div class="senti-inner">
                <div class="senti-num">{{ negativePct }}<small>%</small></div>
                <div class="senti-cap">负向占比</div>
              </div>
            </div>
            <div class="senti-legend">
              <div class="lg-item"><span class="dot-s" style="background:#12b76a" />正向 <strong>{{ opinion.counts['正向'] }}</strong></div>
              <div class="lg-item"><span class="dot-s" style="background:#c3cad9" />中性 <strong>{{ opinion.counts['中性'] }}</strong></div>
              <div class="lg-item"><span class="dot-s" style="background:#f04438" />负向 <strong>{{ opinion.counts['负向'] }}</strong></div>
              <div class="lg-item total"><span />总计 <strong>{{ opinion.total }}</strong></div>
            </div>
          </div>

          <div class="kw-block" v-if="opinion.bySource.length">
            <div class="kw-title">来源分布</div>
            <div class="kw-tags">
              <span v-for="s in opinion.bySource" :key="s.source" class="kw-tag">
                {{ s.source }}<em>{{ s.count }}</em>
              </span>
            </div>
          </div>

          <div class="kw-block" v-if="opinion.byProduct.length">
            <div class="kw-title">按商品分布</div>
            <div class="kw-tags">
              <span v-for="p in opinion.byProduct" :key="p.productId + p.title" class="kw-tag">
                {{ p.title }}<em>{{ p.count }}</em>
              </span>
            </div>
          </div>

          <div class="kw-block" v-if="topics.length">
            <div class="kw-title">负向问题归类</div>
            <div class="kw-tags">
              <span v-for="t in topics" :key="t.word" class="kw-tag danger">
                {{ t.word }}<em>{{ t.count }}</em>
              </span>
            </div>
          </div>
        </div>

        <div class="card" style="margin-top: 16px">
          <div class="card-head">
            <div>
              <div class="card-title">负向评论</div>
              <div class="card-sub">点「让助手分析」把这条交给右侧运营助手解读</div>
            </div>
          </div>
          <div v-for="n in pagedNegativeSamples" :key="n.id" class="neg-item">
            <div class="neg-head">
              <span class="badge badge-danger">负向</span>
              <span v-if="n.rating" class="badge badge-neutral">{{ n.rating }} 星</span>
              <span class="badge badge-neutral">{{ n.source }}</span>
              <span v-if="n.reviewedBy === 'llm'" class="badge badge-success">模型复核</span>
              <span class="muted" style="font-size: 11.5px">{{ n.createdAt }}</span>
            </div>
            <div class="neg-text">{{ n.content }}</div>
            <div class="neg-foot">
              <span class="muted" style="font-size: 11.5px">
                {{ n.nickname || '匿名' }} · {{ n.productTitle || '未关联商品' }}
                <template v-if="n.topic"> · {{ n.topic }}</template>
              </span>
              <el-button link type="primary" size="small" @click="analyzeNegative(n)">让助手分析</el-button>
            </div>
          </div>
          <TablePager
            v-if="opinion.negativeSamples.length > negPageSize"
            v-model:page="negPage"
            v-model:pageSize="negPageSize"
            :total="opinion.negativeSamples.length"
            :page-sizes="[5, 10, 20]"
            compact
            label="条差评"
          />
          <el-empty
            v-if="!opinion.negativeSamples.length"
            :description="opinion.total ? '没有负向评论' : '还没有导入评论，点右上角「一键导入评论」'"
            :image-size="56"
          />
        </div>
      </el-col>

      <!-- 右：运营助手 -->
      <el-col :xs="24" :lg="16">
        <div class="card workbench">
          <div class="card-head">
            <div>
              <div class="card-title">运营问询助手</div>
              <div class="card-sub">数字全部取自商品库 / 库存测算 / 订单库 / 评论库，模型只负责组织语言</div>
            </div>
            <el-select v-model="productId" size="small" clearable placeholder="指定商品（可留空）" style="width: 220px">
              <el-option v-for="p in products" :key="p.id" :label="p.title" :value="p.id" />
            </el-select>
          </div>

          <div ref="chatRef" class="chat-area">
            <div v-if="!messages.length" class="chat-empty">
              <div class="chat-empty-icon">运</div>
              <div class="chat-empty-title">问点运营关心的事</div>
              <div class="chat-empty-sub">商品档案、还有多少货、有多少紧急要补、订单情况、评论口碑</div>
            </div>

            <div v-for="m in messages" :key="m.id" class="msg-row" :class="m.role">
              <div v-if="m.role !== 'user'" class="avatar-ai">运</div>
              <div class="msg-body">
                <div class="chat-bubble" :class="m.role">{{ m.content }}<span v-if="m.streaming" class="stream-cursor">▍</span><span v-if="m.streaming && !m.content" class="stream-status">{{ m.statusText || '正在思考...' }}</span></div>

                <!-- 事实卡片 -->
                <template v-if="m.role === 'ai' && m.cards?.length">
                  <div v-for="(c, i) in m.cards" :key="i" class="fact-card">
                    <!-- 商品档案 -->
                    <template v-if="c.type === 'product'">
                      <div class="fc-head">
                        <img v-if="c.image" :src="c.image" class="fc-thumb" alt="" />
                        <div class="fc-title-wrap">
                          <div class="fc-title">{{ c.title }}</div>
                          <div class="fc-tags">
                            <span class="badge badge-neutral">{{ c.platform }}</span>
                            <span class="badge" :class="c.status === '在售' ? 'badge-success' : 'badge-neutral'">{{ c.status }}</span>
                            <span v-if="c.level" class="badge" :class="levelBadge(c.level)">{{ c.level }}</span>
                            <span v-if="c.velocity" class="badge badge-neutral">{{ c.velocity }}</span>
                          </div>
                        </div>
                      </div>
                      <div class="fc-grid">
                        <div class="fc-cell"><label>售价</label><b>¥{{ c.price }}</b></div>
                        <div class="fc-cell"><label>成本</label><b>¥{{ c.cost }}</b></div>
                        <div class="fc-cell"><label>毛利率</label><b>{{ (c.margin * 100).toFixed(1) }}%</b></div>
                        <div class="fc-cell"><label>库存</label><b>{{ c.stock }} 件</b></div>
                        <div class="fc-cell"><label>累计销量</label><b>{{ c.sales }} 件</b></div>
                        <div class="fc-cell"><label>日均销量</label><b>{{ c.dailyAvg }} 件</b><i>{{ c.basis }}</i></div>
                        <div class="fc-cell"><label>可售天数</label><b>{{ c.daysLeft >= 999 ? '无销量' : c.daysLeft + ' 天' }}</b></div>
                        <div class="fc-cell"><label>建议补货</label><b>{{ c.restock }} 件</b></div>
                        <div class="fc-cell"><label>建议下单日</label><b>{{ c.suggestDate }}</b></div>
                      </div>
                      <div v-if="c.description" class="fc-desc">{{ c.description }}</div>
                      <div class="fc-meta">
                        <span>供应商：{{ c.supplier || '未登记' }}</span>
                        <a v-if="c.sourceUrl" :href="c.sourceUrl" target="_blank" rel="noreferrer">货源链接</a>
                      </div>
                    </template>

                    <!-- 库存预警 -->
                    <template v-else-if="c.type === 'alerts'">
                      <div class="fc-title">在售 {{ c.skuTotal }} 个 SKU 的库存健康度</div>
                      <div class="fc-levels">
                        <div v-for="lv in c.levels" :key="lv.name" class="lv-chip" :class="levelBadge(lv.name)">
                          <span>{{ lv.name }}</span><b>{{ lv.count }}</b>
                        </div>
                      </div>
                      <div class="fc-sub">缺货 + 紧急共 {{ c.urgentTotal }} 个，合计建议补货 {{ c.restockTotal }} 件</div>
                      <div v-for="u in c.urgent" :key="u.id" class="urgent-row">
                        <img v-if="u.image" :src="u.image" class="ur-thumb" alt="" />
                        <div class="ur-main">
                          <div class="ur-title">{{ u.title }}</div>
                          <div class="ur-meta">
                            库存 {{ u.stock }} 件 ·
                            {{ u.daysLeft >= 999 ? '无销量' : '可售 ' + u.daysLeft + ' 天' }} ·
                            日均 {{ u.dailyAvg }} 件（{{ u.basis }}）
                          </div>
                        </div>
                        <div class="ur-right">
                          <span class="badge" :class="levelBadge(u.level)">{{ u.level }}</span>
                          <b>补 {{ u.restock }} 件</b>
                        </div>
                      </div>
                    </template>

                    <!-- 订单 -->
                    <template v-else-if="c.type === 'orders'">
                      <div class="fc-grid">
                        <div class="fc-cell"><label>订单总数</label><b>{{ c.total }} 笔</b></div>
                        <div class="fc-cell"><label>成交金额</label><b>¥{{ c.gmv }}</b></div>
                        <div class="fc-cell"><label>客单价</label><b>¥{{ c.avgOrderValue }}</b></div>
                      </div>
                      <div class="fc-levels">
                        <div v-for="s in c.statusCounts" :key="s.status" class="lv-chip badge-neutral">
                          <span>{{ s.status }}</span><b>{{ s.count }}</b>
                        </div>
                      </div>
                      <div v-for="o in c.recent" :key="o.id" class="urgent-row">
                        <div class="ur-main">
                          <div class="ur-title">{{ o.product }} × {{ o.qty }}</div>
                          <div class="ur-meta">{{ o.id }} · {{ o.createdAt }}</div>
                        </div>
                        <div class="ur-right">
                          <span class="badge badge-neutral">{{ o.status }}</span>
                          <b>¥{{ o.amount }}</b>
                        </div>
                      </div>
                    </template>

                    <!-- 评论舆情 -->
                    <template v-else-if="c.type === 'reviews'">
                      <div class="fc-title">已分析 {{ c.total }} 条评论</div>
                      <div class="fc-levels">
                        <div class="lv-chip badge-success"><span>正向</span><b>{{ c.counts['正向'] }}</b></div>
                        <div class="lv-chip badge-neutral"><span>中性</span><b>{{ c.counts['中性'] }}</b></div>
                        <div class="lv-chip badge-danger"><span>负向</span><b>{{ c.counts['负向'] }}</b></div>
                      </div>
                      <div v-for="n in c.negativeSamples.slice(0, 6)" :key="n.id" class="neg-line">
                        <span class="badge badge-danger">负向</span>
                        <span class="neg-line-text">{{ n.content }}</span>
                      </div>
                    </template>

                    <!-- 全店概览 -->
                    <template v-else-if="c.type === 'kpi'">
                      <div class="fc-grid">
                        <div v-for="k in c.items" :key="k.label" class="fc-cell" :class="k.tone">
                          <label>{{ k.label }}</label><b>{{ k.value }} {{ k.unit }}</b>
                        </div>
                      </div>
                    </template>
                  </div>
                </template>

                <div v-if="m.role === 'ai' && m.routerBadge" class="router-pill" :class="m.routerTone || 'onnx'">
                  <span>{{ m.routerBadge }}</span>
                  <span v-if="m.routerLatency !== undefined" class="router-lat">{{ m.routerLatency }}ms</span>
                </div>
                <div v-if="m.role === 'ai' && m.meta" class="chat-meta">{{ m.meta }}</div>
              </div>
            </div>

            <div v-if="sending && !messages.some((x) => x.streaming)" class="msg-row ai">
              <div class="avatar-ai">运</div>
              <div class="chat-bubble ai typing"><span /><span /><span /></div>
            </div>
          </div>

          <div class="quick-row">
            <span class="quick-label">快捷问句</span>
            <button v-for="q in quickAsk" :key="q" class="chip" @click="sendText(q)">{{ q }}</button>
          </div>
          <div class="input-row">
            <el-input
              v-model="input"
              placeholder="问运营的事，例如：保温杯的详细情况 / 有多少紧急要补货"
              @keyup.enter="sendText(input)"
            />
            <el-button type="primary" :loading="sending" @click="sendText(input)">问助手</el-button>
          </div>
        </div>
      </el-col>
    </el-row>

    <!-- 一键导入多平台评论弹窗 -->
    <el-dialog v-model="importVisible" title="一键导入多平台评论" width="680px">
      <el-form label-position="top">
        <el-form-item label="评论来源（支持小程序、抖音/小红书/视频号/快手等多平台）">
          <el-radio-group v-model="importForm.source">
            <el-radio value="reviews">小程序真实评价（{{ pendingReviews }} 条）</el-radio>
            <el-radio value="platform">多平台获客评论（{{ pendingPlatformLeads }} 条）</el-radio>
            <el-radio value="paste">粘贴外部平台评论</el-radio>
            <el-radio value="excel">上传 Excel 表格</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="importForm.source === 'platform'" label="选择同步平台">
          <el-select v-model="importForm.platform" style="width: 100%">
            <el-option :label="`全部平台汇总（共 ${pendingPlatformLeads} 条）`" value="all" />
            <el-option :label="`抖音评论（${platformLeadCounts.douyin || 0} 条）`" value="douyin" />
            <el-option :label="`小红书评论（${platformLeadCounts.xiaohongshu || 0} 条）`" value="xiaohongshu" />
            <el-option :label="`微信视频号评论（${platformLeadCounts.video_account || 0} 条）`" value="video_account" />
            <el-option :label="`快手评论（${platformLeadCounts.kuaishou || 0} 条）`" value="kuaishou" />
            <el-option :label="`微信私域评论（${platformLeadCounts.wechat_private || 0} 条）`" value="wechat_private" />
          </el-select>
          <div class="hint">
            直接从「多平台自动获客中心」一键同步各平台公域评论进入舆情分析，自动去重并按平台标注来源。
          </div>
        </el-form-item>

        <el-form-item v-if="importForm.source === 'paste' || importForm.source === 'excel'" label="所属平台标签（用于舆情按渠道统计）">
          <el-select v-model="importForm.platform" style="width: 100%">
            <el-option label="抖音" value="douyin" />
            <el-option label="小红书" value="xiaohongshu" />
            <el-option label="微信视频号" value="video_account" />
            <el-option label="快手" value="kuaishou" />
            <el-option label="拼多多" value="pdd" />
            <el-option label="淘宝 / 天猫" value="taobao" />
            <el-option label="其他 / 默认来源" value="all" />
          </el-select>
        </el-form-item>

        <el-form-item v-if="importForm.source === 'excel'" label="评论表格（.xlsx）">
          <div class="excel-box">
            <el-upload
              drag
              action="#"
              :auto-upload="false"
              :show-file-list="false"
              accept=".xlsx,.xlsm"
              :on-change="onExcelPick"
            >
              <div class="excel-drop">
                <div class="excel-drop-title">把 Excel 拖到这里，或点击选择文件</div>
                <div class="excel-drop-sub">表头需含「评论内容」，可选「昵称 / 评分 / 商品名称」</div>
              </div>
            </el-upload>
            <div class="excel-picked" v-if="excelFile">
              <span class="excel-name">{{ excelFile.name }}</span>
              <span class="excel-size">{{ (excelFile.size / 1024).toFixed(1) }} KB</span>
              <el-button link type="danger" @click="excelFile = null">移除</el-button>
            </div>
            <div class="excel-actions">
              <el-button link type="primary" @click="downloadTemplate">下载空白模板</el-button>
              <span class="hint">少于 4 个字的行会被跳过并计数；同一条评论重复导入只算一次。</span>
            </div>
          </div>
        </el-form-item>

        <el-form-item label="关联商品（可选）">
          <el-select v-model="importForm.productId" clearable placeholder="不选则归为「未关联商品」" style="width: 100%">
            <el-option v-for="p in products" :key="p.id" :label="p.title" :value="p.id" />
          </el-select>
          <div v-if="importForm.source === 'excel'" class="hint">
            表里已经写了「商品名称」的行按表里为准；只有表里留空的行才用这里选的商品。
          </div>
        </el-form-item>

        <el-form-item v-if="importForm.source === 'paste'" label="评论内容（每行一条）">
          <el-input
            v-model="importForm.text"
            type="textarea"
            :rows="7"
            placeholder="支持多种写法，每行一条：&#10;保温杯保温效果很好&#10;张三｜5｜保温杯保温效果很好&#10;2分 包装破损严重"
          />
          <div class="hint">
            少于 4 个字的行会被跳过并计数；同一条评论重复导入只算一次，不会把统计刷大。
          </div>
        </el-form-item>

        <el-alert
          v-if="importResult"
          :title="importSummary"
          :type="importResult.imported ? 'success' : 'info'"
          :closable="false"
          show-icon
        />
        <ul v-if="importResult?.warnings?.length" class="warn-list">
          <li v-for="(w, i) in importResult.warnings" :key="i">{{ w }}</li>
        </ul>
      </el-form>
      <template #footer>
        <el-button @click="importVisible = false">关闭</el-button>
        <el-button
          type="primary"
          :loading="importing"
          :disabled="importForm.source === 'excel' && !excelFile"
          @click="submitImport"
        >
          {{ importForm.source === 'excel' ? '上传并分析' : importForm.source === 'reviews' ? '导入小程序评价' : importForm.source === 'platform' ? '一键同步平台评论' : '粘贴并分析' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Delete, Upload } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK, uploadExcel } from '@/api/client'
import { adaptProducts } from '@/api/adapters'

interface OpinionStats {
  counts: Record<string, number>
  total: number
  negativeRate: number
  negativeSamples: any[]
  byProduct: { productId: string; title: string; count: number }[]
  bySource: { source: string; count: number }[]
}

const loading = ref(false)
const llmReady = ref(false)
const llmModel = ref('')
const configLoaded = ref(false)
const products = ref<any[]>([])
const productId = ref('')

const opinion = ref<OpinionStats>({
  counts: { 正向: 0, 中性: 0, 负向: 0 },
  total: 0,
  negativeRate: 0,
  negativeSamples: [],
  byProduct: [],
  bySource: [],
})
const pendingReviews = ref(0)
const pendingPlatformLeads = ref(0)
const platformLeadCounts = ref<Record<string, number>>({})
const negPage = ref(1)
const negPageSize = ref(5)
const pagedNegativeSamples = computed(() => {
  const start = (negPage.value - 1) * negPageSize.value
  return opinion.value.negativeSamples.slice(start, start + negPageSize.value)
})

interface OpsMessage {
  id: string
  role: 'user' | 'ai'
  content: string
  meta?: string
  cards?: any[]
  routerBadge?: string
  routerTone?: string
  routerLatency?: number
  streaming?: boolean
  statusText?: string
}
const messages = ref<OpsMessage[]>([])
const input = ref('')
const sending = ref(false)
const chatRef = ref<HTMLElement | null>(null)
const quickAsk = [
  '怕下周爆单掉链子，哪几个链接得赶紧叫工厂加急',
  '不是问顾客差评，我要看因为货不够导致停售的风险名单',
  '最近哪些货最急着补，顺便看看差评都在骂什么',
  '能便宜五块钱吗我学生党',
  '昨天一共收了多少钱，成单了几笔',
  '全店整体运营情况怎么样',
]

const OPS_INTENT_LABELS: Record<string, string> = {
  alerts: '缺货补货预警',
  orders: '订单/GMV',
  reviews: '评论舆情',
  stock: '单品库存',
  product: '商品档案/毛利',
  overview: '全店大盘概览',
  multi_hop: '多维复合 ReAct',
  unsupported: '拦截买家口吻',
  about: '寒暄说明',
}

const importVisible = ref(false)
const importing = ref(false)
const importForm = ref({ source: 'platform', productId: '', text: '', platform: 'all' })
const importResult = ref<any>(null)
const excelFile = ref<File | null>(null)

const negativePct = computed(() => Math.round((opinion.value.negativeRate || 0) * 100))
const ringStyle = computed(() => ({
  background: `conic-gradient(#f04438 0 ${negativePct.value}%, #e8ecf3 ${negativePct.value}% 100%)`,
}))
const topics = computed(() => {
  const map: Record<string, number> = {}
  for (const n of opinion.value.negativeSamples) {
    if (n.topic) map[n.topic] = (map[n.topic] || 0) + 1
  }
  return Object.entries(map)
    .map(([word, count]) => ({ word, count }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 8)
})
const importSummary = computed(() => {
  const r = importResult.value
  if (!r) return ''
  const parts = [`解析 ${r.parsed} 条`, `新增 ${r.imported} 条`, `重复跳过 ${r.duplicated} 条`]
  if (r.skipped) parts.push(`过短跳过 ${r.skipped} 条`)
  if (r.blankRows) parts.push(`空行 ${r.blankRows} 行`)
  if (r.reviewed) parts.push(`模型复核负向 ${r.reviewed} 条`)
  return parts.join(' · ')
})

function levelBadge(level: string): string {
  if (level === '缺货' || level === '紧急') return 'badge-danger'
  if (level === '预警') return 'badge-warn'
  return 'badge-success'
}

async function loadConfig() {
  if (IS_MOCK) return
  try {
    const r = await api<{ llm: { configured: boolean; model: string } }>('/ops/config')
    llmReady.value = r.llm.configured
    llmModel.value = r.llm.model
    configLoaded.value = true
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function loadProducts() {
  if (IS_MOCK) return
  products.value = adaptProducts(await api<any>('/products?size=200'))
}

async function loadOpinions() {
  if (IS_MOCK) return
  const r = await api<OpinionStats & { pendingReviews: number; pendingPlatformLeads?: number; platformLeadCounts?: Record<string, number> }>('/ops/opinions')
  opinion.value = r
  pendingReviews.value = r.pendingReviews || 0
  pendingPlatformLeads.value = r.pendingPlatformLeads || 0
  platformLeadCounts.value = r.platformLeadCounts || {}
}

async function scrollBottom() {
  await nextTick()
  if (chatRef.value) chatRef.value.scrollTop = chatRef.value.scrollHeight
}

function formatOpsRouterBadge(rm?: { intent: string; isMultiHop?: boolean; source: string; confidence: number; latencyMs: number }) {
  if (!rm) return { routerBadge: '', routerTone: 'onnx', routerLatency: undefined as number | undefined }
  const lbl = OPS_INTENT_LABELS[rm.intent] || rm.intent
  const pct = Math.round(Number(rm.confidence || 0) * 100)
  if (rm.intent === 'unsupported') {
    return { routerBadge: `🛡️ 本地 INT8 路由 · ${lbl}（置信度 ${pct}%）`, routerTone: 'blocked', routerLatency: rm.latencyMs }
  }
  if (rm.isMultiHop || rm.intent === 'multi_hop') {
    return {
      routerBadge: `🔀 ${rm.source === 'l0_rule' ? 'L0 规则' : '本地 INT8'} · 升级 ReAct 多工具编排（${pct}%）`,
      routerTone: 'escalate',
      routerLatency: rm.latencyMs,
    }
  }
  if (rm.source === 'l0_rule') {
    return { routerBadge: `⚡ L0 规则快车道 · ${lbl}`, routerTone: 'l0', routerLatency: rm.latencyMs }
  }
  if (rm.source === 'l1_onnx') {
    return { routerBadge: `🧠 本地 INT8 ONNX · ${lbl}（置信度 ${pct}%）`, routerTone: 'onnx', routerLatency: rm.latencyMs }
  }
  return { routerBadge: `⚙️ 规则兜底 · ${lbl}`, routerTone: 'l0', routerLatency: rm.latencyMs }
}

async function sendText(text: string) {
  const q = (text || '').trim()
  if (!q || sending.value) return
  input.value = ''
  messages.value.push({ id: `u-${Date.now()}`, role: 'user', content: q })
  messages.value.push({
    id: `a-${Date.now()}`,
    role: 'ai',
    content: '',
    cards: [],
    streaming: true,
    statusText: '正在识别意图...',
  })
  const reactiveAi = messages.value[messages.value.length - 1]
  sending.value = true
  await scrollBottom()
  try {
    const resp = await fetch('/api/ops/ask/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      },
      body: JSON.stringify({ question: q, productId: productId.value }),
    })
    if (!resp.ok || !resp.body) {
      throw new Error(`HTTP ${resp.status}`)
    }
    const reader = resp.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''

    const handleFrame = (raw: string) => {
      const normalized = raw.replace(/\r\n/g, '\n')
      let evName = 'message'
      const dataLines: string[] = []
      for (const line of normalized.split('\n')) {
        if (line.startsWith('event:')) evName = line.slice(6).trim()
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
      }
      if (!dataLines.length) return
      let payload: any = {}
      try {
        payload = JSON.parse(dataLines.join('\n'))
      } catch {
        return
      }
      if (evName === 'router' && payload.routerMeta) {
        const b = formatOpsRouterBadge(payload.routerMeta)
        reactiveAi.routerBadge = b.routerBadge
        reactiveAi.routerTone = b.routerTone
        reactiveAi.routerLatency = b.routerLatency
        reactiveAi.statusText = '正在查库装配事实卡片...'
      } else if (evName === 'status') {
        reactiveAi.statusText = payload.text || '正在生成...'
      } else if (evName === 'cards' && Array.isArray(payload.cards)) {
        reactiveAi.cards = payload.cards
      } else if (evName === 'token') {
        reactiveAi.content += String(payload.delta || '')
      } else if (evName === 'done') {
        if (payload.answer) reactiveAi.content = payload.answer
        if (Array.isArray(payload.cards)) reactiveAi.cards = payload.cards
        if (payload.routerMeta) {
          const b = formatOpsRouterBadge(payload.routerMeta)
          reactiveAi.routerBadge = b.routerBadge
          reactiveAi.routerTone = b.routerTone
          reactiveAi.routerLatency = b.routerLatency
        }
        reactiveAi.meta = `${payload.generated ? '大模型流式生成' : '模板作答'} · 来源：${payload.sourceLabel} · ${payload.askedAt}`
        reactiveAi.streaming = false
      } else if (evName === 'error') {
        throw new Error(payload.message || '流式异常')
      }
      scrollBottom()
    }

    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let sepIdx = buffer.search(/\r?\n\r?\n/)
      while (sepIdx >= 0) {
        const sepLen = buffer.slice(sepIdx).startsWith('\r\n\r\n') ? 4 : 2
        const block = buffer.slice(0, sepIdx)
        buffer = buffer.slice(sepIdx + sepLen)
        if (block.trim()) handleFrame(block)
        sepIdx = buffer.search(/\r?\n\r?\n/)
      }
    }
    if (buffer.trim()) handleFrame(buffer)
    reactiveAi.streaming = false
    await scrollBottom()
  } catch (e) {
    reactiveAi.streaming = false
    if (!reactiveAi.content) reactiveAi.content = '流式响应中断，请稍后重试。'
    ElMessage.error((e as Error).message)
  } finally {
    sending.value = false
  }
}

function analyzeNegative(n: any) {
  sendText(`这条差评说明什么问题，怎么处理：${n.content}`)
}

function openImport() {
  importResult.value = null
  excelFile.value = null
  importForm.value = { source: 'platform', productId: '', text: '', platform: 'all' }
  importVisible.value = true
}

function onExcelPick(file: any) {
  const raw: File | undefined = file?.raw
  if (!raw) return
  if (!/\.(xlsx|xlsm)$/i.test(raw.name)) {
    ElMessage.warning('只支持 .xlsx 格式；.xls 或 .csv 请先在 Excel 里另存为 .xlsx')
    return
  }
  excelFile.value = raw
  importResult.value = null
}

function downloadTemplate() {
  window.open('/api/ops/opinions/template', '_blank')
}

async function submitImport() {
  importing.value = true
  try {
    let r: any
    if (importForm.value.source === 'excel') {
      if (!excelFile.value) {
        ElMessage.warning('请先选择 Excel 文件')
        return
      }
      r = await uploadExcel<any>('/ops/opinions/import-excel', excelFile.value, {
        productId: importForm.value.productId || '',
        platform: importForm.value.platform || '',
      })
    } else {
      r = await api<any>('/ops/opinions/import', {
        method: 'POST',
        body: JSON.stringify(importForm.value),
      })
    }
    importResult.value = r
    await loadOpinions()
    ElMessage.success(`已导入 ${r.imported} 条评论`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    importing.value = false
  }
}

async function clearOpinions() {
  try {
    await ElMessageBox.confirm('会删除全部已导入的舆情条目（评论原文仍在评价表里），不可恢复。', '清空舆情', { type: 'warning' })
  } catch {
    return
  }
  await api('/ops/opinions', { method: 'DELETE' })
  await loadOpinions()
  ElMessage.success('已清空')
}

async function reloadAll() {
  loading.value = true
  try {
    await Promise.all([loadConfig(), loadProducts(), loadOpinions()])
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await reloadAll()
})
</script>

<style scoped>
/* ---------- 左：舆情 ---------- */
.senti-hero { display: flex; align-items: center; gap: 18px; margin-bottom: 8px; }
.senti-ring { width: 104px; height: 104px; border-radius: 50%; display: grid; place-items: center; flex: none; }
.senti-inner { width: 78px; height: 78px; background: #fff; border-radius: 50%; display: grid; place-items: center; align-content: center; box-shadow: inset 0 0 0 1px var(--border); }
.senti-num { font-size: 21px; font-weight: 720; line-height: 1; }
.senti-num small { font-size: 12px; font-weight: 600; color: var(--muted); }
.senti-cap { font-size: 11px; color: var(--muted); margin-top: 3px; }
.senti-legend { flex: 1; display: grid; gap: 9px; }
.lg-item { display: flex; align-items: center; gap: 7px; font-size: 12.5px; color: var(--text-2); }
.lg-item strong { margin-left: auto; color: var(--text); font-variant-numeric: tabular-nums; }
.lg-item.total { border-top: 1px dashed var(--border); padding-top: 8px; margin-top: 2px; }
.dot-s { width: 8px; height: 8px; border-radius: 50%; }
.kw-block { margin-top: 14px; border-top: 1px solid var(--border); padding-top: 12px; }
.kw-title { font-size: 12px; color: var(--muted); margin-bottom: 8px; }
.kw-tags { display: flex; flex-wrap: wrap; gap: 6px; }
.kw-tag { background: #f4f6fb; border-radius: 7px; padding: 4px 9px; font-size: 12px; color: var(--text-2); }
.kw-tag em { font-style: normal; color: var(--brand); margin-left: 5px; font-weight: 650; }
.kw-tag.danger { background: var(--danger-bg); color: var(--danger); }
.kw-tag.danger em { color: var(--danger); }
.neg-item { border-bottom: 1px solid var(--border); padding: 11px 0; }
.neg-item:last-child { border-bottom: none; }
.neg-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 6px; }
.neg-text { font-size: 13px; line-height: 1.65; color: var(--text-2); margin-bottom: 4px; }
.neg-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; }

/* ---------- 右：运营助手 ---------- */
.workbench { display: flex; flex-direction: column; height: calc(100vh - 172px); min-height: 560px; }
.chat-area { flex: 1; overflow-y: auto; padding: 6px 4px 6px 0; border-radius: var(--radius-sm); background: linear-gradient(180deg, #fbfcff, #fff 120px); }
.chat-empty { text-align: center; padding: 60px 0; }
.chat-empty-icon { width: 46px; height: 46px; margin: 0 auto 12px; border-radius: 14px; background: var(--brand-50); color: var(--brand); display: grid; place-items: center; font-weight: 700; font-size: 15px; }
.chat-empty-title { font-weight: 600; margin-bottom: 4px; }
.chat-empty-sub { font-size: 12.5px; color: var(--muted); }
.msg-row { display: flex; align-items: flex-start; gap: 10px; margin-bottom: 14px; }
.msg-row.user { justify-content: flex-end; }
.msg-row.user .msg-body { display: flex; flex-direction: column; align-items: flex-end; max-width: 82%; }
.msg-body { flex: 1; min-width: 0; }
.avatar-ai {
  width: 30px;
  height: 30px;
  border-radius: 10px;
  background: var(--brand-50);
  color: var(--brand);
  display: grid;
  place-items: center;
  font-weight: 700;
  font-size: 13px;
  flex: none;
  margin-top: 2px;
}
.typing { display: flex; gap: 4px; align-items: center; }
.typing span { width: 6px; height: 6px; border-radius: 50%; background: #b6c0d6; animation: blink 1.2s infinite ease-in-out; }
.typing span:nth-child(2) { animation-delay: .15s; }
.typing span:nth-child(3) { animation-delay: .3s; }
@keyframes blink { 0%, 100% { opacity: .3; } 50% { opacity: 1; } }
.quick-row { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; padding: 10px 0 8px; border-top: 1px solid var(--border); }
.quick-label { font-size: 12px; color: var(--muted); }
.chip { border: 1px solid var(--border-strong); background: #fff; border-radius: 20px; padding: 5px 12px; font-size: 12.5px; color: var(--text-2); cursor: pointer; transition: all .15s; }
.chip:hover { border-color: var(--brand); color: var(--brand); background: var(--brand-50); }
.input-row { display: flex; gap: 10px; }
.pulse { width: 6px; height: 6px; border-radius: 50%; background: var(--warn); box-shadow: 0 0 0 3px rgba(247, 144, 9, .18); }
.pulse.ok { background: var(--success); box-shadow: 0 0 0 3px rgba(18, 183, 106, .18); }

/* ---------- 事实卡片 ---------- */
.fact-card { margin-top: 10px; border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; background: #fff; max-width: 660px; }
.fc-head { display: flex; gap: 12px; align-items: center; margin-bottom: 10px; }
.fc-thumb { width: 56px; height: 56px; border-radius: 10px; object-fit: cover; border: 1px solid var(--border); flex: none; }
.fc-title { font-weight: 650; font-size: 14px; margin-bottom: 6px; }
.fc-title-wrap { min-width: 0; }
.fc-tags { display: flex; gap: 6px; flex-wrap: wrap; }
.fc-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.fc-cell { background: #f7f9fd; border-radius: 9px; padding: 8px 10px; }
.fc-cell label { display: block; font-size: 11.5px; color: var(--muted); margin-bottom: 3px; }
.fc-cell b { font-size: 14px; font-variant-numeric: tabular-nums; }
.fc-cell i { display: block; font-style: normal; font-size: 11px; color: var(--muted); margin-top: 2px; }
.fc-cell.danger b { color: var(--danger); }
.fc-cell.success b { color: var(--success); }
.fc-desc { margin-top: 10px; font-size: 12.5px; line-height: 1.65; color: var(--text-2); }
.fc-meta { margin-top: 8px; display: flex; gap: 14px; font-size: 12px; color: var(--muted); }
.fc-meta a { color: var(--brand); text-decoration: none; }
.fc-levels { display: flex; gap: 8px; flex-wrap: wrap; margin: 10px 0 6px; }
.lv-chip { display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border-radius: 8px; font-size: 12.5px; }
.lv-chip b { font-variant-numeric: tabular-nums; }
.fc-sub { font-size: 12.5px; color: var(--text-2); margin-bottom: 8px; }
.urgent-row { display: flex; align-items: center; gap: 10px; padding: 9px 0; border-top: 1px dashed var(--border); }
.ur-thumb { width: 40px; height: 40px; border-radius: 8px; object-fit: cover; border: 1px solid var(--border); flex: none; }
.ur-main { flex: 1; min-width: 0; }
.ur-title { font-size: 13px; font-weight: 600; }
.ur-meta { font-size: 11.5px; color: var(--muted); margin-top: 2px; }
.ur-right { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; font-size: 12.5px; }
.neg-line { display: flex; gap: 8px; align-items: flex-start; padding: 7px 0; border-top: 1px dashed var(--border); }
.neg-line-text { font-size: 12.5px; color: var(--text-2); line-height: 1.55; }
.hint { font-size: 12px; color: var(--muted); margin-top: 6px; line-height: 1.6; }

/* ---------- Excel 上传 ---------- */
.excel-box { width: 100%; }
.excel-drop { padding: 18px 0 6px; }
.excel-drop-title { font-size: 14px; font-weight: 600; color: var(--text); margin-bottom: 6px; }
.excel-drop-sub { font-size: 12px; color: var(--muted); }
.excel-picked { display: flex; align-items: center; gap: 10px; margin-top: 10px; padding: 8px 12px; background: var(--brand-50); border-radius: 8px; font-size: 13px; }
.excel-name { font-weight: 600; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.excel-size { color: var(--muted); font-size: 12px; margin-left: auto; }
.excel-actions { display: flex; align-items: center; gap: 10px; margin-top: 8px; }
.excel-actions .hint { margin-top: 0; }
.warn-list { margin: 8px 0 0; padding-left: 18px; font-size: 12px; color: var(--muted); line-height: 1.7; }
.router-pill { display: inline-flex; align-items: center; gap: 10px; margin-top: 8px; padding: 3px 10px; border-radius: 8px; font-size: 11.5px; font-weight: 600; border: 1px solid transparent; max-width: 100%; }
.router-pill.onnx { background: #eff6ff; color: #1d4ed8; border-color: #bfdbfe; }
.router-pill.l0 { background: #ecfdf5; color: #047857; border-color: #a7f3d0; }
.router-pill.escalate { background: #fffbeb; color: #b45309; border-color: #fde68a; }
.router-pill.blocked { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
.router-lat { font-variant-numeric: tabular-nums; opacity: .85; flex: none; }
.stream-cursor { display: inline-block; color: var(--brand); margin-left: 2px; animation: curBlink 0.9s steps(2, start) infinite; }
.stream-status { color: var(--muted); font-size: 12px; margin-left: 4px; }
@keyframes curBlink { to { visibility: hidden; } }
</style>
