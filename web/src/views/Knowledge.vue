<template>
  <div class="page-container">
    <PageHeader title="爆款知识库" subtitle="多格式素材入库 → 向量化 → RAG 检索，让创作有据可循">
      <template #actions>
        <el-button :icon="Link" @click="linkDialog = true">小红书链接入库</el-button>
        <el-button type="primary" :icon="Plus" @click="openCreate">新增素材</el-button>
      </template>
    </PageHeader>

    <el-row :gutter="16">
      <el-col :span="6">
        <div class="card">
          <div class="card-title">RAG 检索测试</div>
          <p class="muted" style="font-size: 12px; margin-top: 0">输入关键词，验证向量召回效果</p>
          <el-input v-model="query" placeholder="例：保温杯 场景化 文案" clearable :prefix-icon="Search" @keyup.enter="doSearch" />
          <el-button type="primary" style="width: 100%; margin-top: 12px" :loading="searching" @click="doSearch">检索</el-button>

          <div v-if="hits.length" style="margin-top: 18px">
            <div class="card-title" style="font-size: 13px">召回结果 · {{ hits.length }} 条</div>
            <div v-for="hit in hits" :key="hit.assetId" class="hit-item">
              <div class="hit-head">
                <span class="hit-title">{{ hit.title }}</span>
                <el-tooltip content="综合分 = 向量分 × 0.72 + 关键词覆盖率 × 0.28；门槛只看原始向量分" placement="top">
                  <el-tag size="small" type="success">{{ hit.vectorScore.toFixed(2) }}</el-tag>
                </el-tooltip>
              </div>
              <div class="muted" style="font-size: 12px; line-height: 1.5">{{ hit.excerpt }}</div>
              <div class="muted" style="font-size: 11px; margin-top: 4px">来源：{{ hit.platform }}</div>
            </div>
          </div>
          <el-empty v-else-if="searched" :description="`没有达到相似度门槛（原始向量分 < 0.55）的片段——说明知识库里确实没有相关内容，宁可不召回也不拿低分条目凑数`" :image-size="70" />
          <el-empty v-else description="输入关键词开始检索" :image-size="70" />
        </div>
      </el-col>

      <el-col :span="18">
        <div class="card" style="margin-bottom: 16px">
          <div class="flex-between">
            <div>
              <div class="big-number">{{ assets.length }}</div>
              <div class="muted" style="font-size: 12px">文档总数</div>
            </div>
            <div style="text-align: center">
              <div class="big-number">{{ stats.vectorCount }}</div>
              <div class="muted" style="font-size: 12px">可检索向量</div>
            </div>
            <el-progress type="dashboard" :percentage="indexedRate" :width="72" :stroke-width="7">
              <template #default="{ percentage }"><span style="font-size: 15px; font-weight: 700">{{ percentage }}%</span></template>
            </el-progress>
          </div>
          <el-alert
            v-if="stats.orphanCount > 0"
            type="warning"
            :closable="false"
            style="margin-top: 14px"
          >
            <template #title>
              检测到 {{ stats.orphanCount }} 条残留向量：素材已删除，但向量还留在库里，检索时仍可能命中。
              <el-button link type="primary" :loading="cleaning" @click="cleanupOrphans">立即清理</el-button>
            </template>
          </el-alert>
        </div>

        <div class="card">
          <div class="toolbar">
            <el-input v-model="keyword" placeholder="搜索标题 / 标签" clearable style="width: 220px" :prefix-icon="Search" />
            <el-select v-model="platform" placeholder="平台" clearable style="width: 120px">
              <el-option v-for="p in ['小红书', '抖音', '微信公众号', '知乎']" :key="p" :label="p" :value="p" />
            </el-select>
            <div class="toolbar-spacer" />
            <span class="muted">共 {{ filtered.length }} 条素材</span>
          </div>
          <el-table :data="pagedAssets" stripe>
            <el-table-column label="标题 / 内容摘要" min-width="214">
              <template #default="{ row }">
                <div style="font-weight: 600">{{ row.title }}</div>
                <div class="muted" style="font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 250px">{{ row.format }} · {{ row.content }}</div>
              </template>
            </el-table-column>
            <el-table-column prop="platform" label="平台" width="82">
              <template #default="{ row }"><el-tag size="small" effect="plain">{{ row.platform }}</el-tag></template>
            </el-table-column>
            <el-table-column prop="score" label="热度分" width="85" sortable>
              <template #header>
                <el-tooltip content="内容质量参考分（0–10）：按正文体量、参数密度、结构算出，只用于列表排序；检索相关性由向量分决定，与它无关。" placement="top">
                  <span style="cursor: help; border-bottom: 1px dashed var(--el-border-color)">热度分</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">{{ row.score }}</template>
            </el-table-column>
            <el-table-column prop="status" label="状态" width="85">
              <template #default="{ row }">
                <el-tag :type="row.status === '已索引' ? 'success' : row.status === '索引中' ? 'warning' : 'info'" size="small">{{ row.status }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="152">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="viewDetail(row)">详情</el-button>
                <el-button link type="primary" size="small" @click="reindex(row)">重建</el-button>
                <el-button link type="danger" size="small" @click="remove(row.id)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
          <TablePager
            v-model:page="page"
            v-model:pageSize="pageSize"
            :total="filtered.length"
            :page-sizes="[10, 20, 50]"
            label="条素材"
          />
        </div>
      </el-col>
    </el-row>

    <!-- 新增素材弹窗 -->
    <el-dialog v-model="createDialog" title="新增爆款素材" width="620px" destroy-on-close>
      <el-form :model="form" label-width="88px">
        <el-form-item label="标题" required>
          <el-input v-model="form.title" placeholder="如：月销 10 万的保温杯文案是怎么写的" />
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="平台">
              <el-select v-model="form.platform" style="width: 100%">
                <el-option v-for="p in ['小红书', '抖音', '微信公众号', '知乎', '今日头条']" :key="p" :label="p" :value="p" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="体裁">
              <el-select v-model="form.format" style="width: 100%">
                <el-option v-for="f in ['图文笔记', '短视频脚本', '长图文']" :key="f" :label="f" :value="f" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="行业"><el-input v-model="form.industry" placeholder="家居日用" /></el-form-item>
        <el-form-item label="热度分">
          <el-slider v-model="form.score" :min="0" :max="10" :step="0.1" show-input />
          <div class="muted" style="font-size: 12px">
            0–10 的内容质量参考（参数密度、结构、体量），只影响列表排序，不参与检索相关性。
            填 0 表示由系统按正文自动估分。
          </div>
        </el-form-item>
        <el-form-item label="正文 / 脚本">
          <el-input v-model="form.content" type="textarea" :rows="5" placeholder="粘贴爆款文案，系统会自动切分并向量化" />
        </el-form-item>
        <el-form-item label="商品图片">
          <el-upload action="#" :auto-upload="false" :limit="5" list-type="picture-card" accept="image/jpeg,image/png,image/webp,image/gif,image/bmp,.jpg,.jpeg,.png,.webp,.gif,.bmp">
            <el-icon><Plus /></el-icon>
          </el-upload>
          <div class="muted" style="font-size: 12px">jpg / jpeg / png / webp / gif / bmp，最多 5 张，用于素材封面与卖点解析</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createDialog = false">取消</el-button>
        <el-button type="primary" @click="submitAsset">入库并向量化</el-button>
      </template>
    </el-dialog>

    <!-- 小红书链接入库 -->
    <el-dialog v-model="linkDialog" title="从小红书链接入库" width="520px">
      <el-alert type="info" :closable="false" show-icon style="margin-bottom: 16px">
        可行方案：优先使用用户主动粘贴的笔记链接 / 文案，服务端解析后入库；不做自动化爬取，规避平台风控与合规风险。
      </el-alert>
      <el-input v-model="noteLink" placeholder="粘贴小红书笔记分享链接，或粘贴笔记文案" />
      <template #footer>
        <el-button @click="linkDialog = false">取消</el-button>
        <el-button type="primary" @click="submitLink">解析并入库</el-button>
      </template>
    </el-dialog>

    <!-- 素材详情 -->
    <el-dialog v-model="detailDialog" title="素材详情" width="560px">
      <template v-if="current">
        <h3 style="margin-top: 0">{{ current.title }}</h3>
        <div class="toolbar">
          <el-tag v-for="tag in current.tags" :key="tag" size="small" effect="plain">{{ tag }}</el-tag>
        </div>
        <p style="line-height: 1.8">{{ current.content }}</p>
        <div class="muted">入库时间：{{ current.indexedAt }} · 状态：{{ current.status }}</div>
      </template>
      <template #footer><el-button type="primary" @click="detailDialog = false">关闭</el-button></template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Search, Link } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK } from '@/api/client'
import { adaptAssets, adaptRagHits } from '@/api/adapters'
import { mockAssets, mockRagHits } from '@/api/mock'
import type { KnowledgeAsset, RagHit } from '@/types'

const assets = ref<KnowledgeAsset[]>([])
const hits = ref<RagHit[]>([])
const query = ref('')
const keyword = ref('')
const platform = ref('')
const page = ref(1)
const pageSize = ref(10)
const searching = ref(false)
const searched = ref(false)
const createDialog = ref(false)
const linkDialog = ref(false)
const detailDialog = ref(false)
const noteLink = ref('')
const current = ref<KnowledgeAsset | null>(null)
const cleaning = ref(false)
const stats = reactive({ vectorCount: 0, orphanCount: 0, degraded: false })

const form = reactive({ title: '', platform: '小红书', format: '图文笔记', industry: '家居日用', score: 0, content: '' })

async function load() {
  if (IS_MOCK) {
    assets.value = mockAssets
    return
  }
  const resp = await api<never>('/knowledge/assets?size=200')
  assets.value = adaptAssets(resp)
  await loadStats()
}

async function loadStats() {
  try {
    const s = await api<{
      vectorCount?: number
      vector_count?: number
      orphanCount?: number
      degraded?: boolean
    }>('/knowledge/stats')
    stats.vectorCount = s.vectorCount ?? s.vector_count ?? 0
    stats.orphanCount = s.orphanCount ?? 0
    stats.degraded = !!s.degraded
  } catch {
    // 统计失败不影响素材列表展示
  }
}

async function cleanupOrphans() {
  cleaning.value = true
  try {
    const r = await api<{ removed: number; remaining: number }>('/knowledge/cleanup', { method: 'POST' })
    ElMessage.success(`已清理 ${r.removed} 条残留向量，当前可检索 ${r.remaining} 条`)
    await loadStats()
  } finally {
    cleaning.value = false
  }
}

onMounted(load)

const indexedRate = computed(() => {
  if (!assets.value.length) return 0
  return Math.round((assets.value.filter((a) => a.status === '已索引').length / assets.value.length) * 100)
})

const filtered = computed(() => assets.value.filter((a) => {
  if (keyword.value && !a.title.includes(keyword.value)) return false
  if (platform.value && a.platform !== platform.value) return false
  return true
}))

const pagedAssets = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filtered.value.slice(start, start + pageSize.value)
})

watch([keyword, platform], () => {
  page.value = 1
})

function openCreate() {
  Object.assign(form, { title: '', platform: '小红书', format: '图文笔记', industry: '家居日用', score: 0, content: '' })
  createDialog.value = true
}

async function submitAsset() {
  if (!form.title.trim()) return ElMessage.warning('请填写标题')
  if (IS_MOCK) {
    assets.value.unshift({
      id: `K${Date.now()}`, title: form.title, platform: form.platform as KnowledgeAsset['platform'],
      format: form.format as KnowledgeAsset['format'], industry: form.industry, score: form.score,
      content: form.content, tags: ['新入库'], status: '索引中',
      indexedAt: new Date().toLocaleString('zh-CN'),
    })
    createDialog.value = false
    ElMessage.success('素材已入库（Mock）')
    return
  }
  await api('/knowledge/assets', {
    method: 'POST',
    body: JSON.stringify({
      title: form.title, platform: form.platform, format: form.format,
      industry: form.industry, score: form.score, content: form.content, tags: ['新入库'],
    }),
  })
  createDialog.value = false
  ElMessage.success('素材已入库，后台正在切分与向量化')
  await load()
  // 后台索引有延迟，轮询几次拿到「已索引」状态
  setTimeout(load, 2500)
  setTimeout(load, 6000)
}

async function doSearch() {
  if (!query.value.trim()) return ElMessage.warning('请输入检索关键词')
  searching.value = true
  try {
    if (IS_MOCK) {
      hits.value = mockRagHits
    } else {
      const resp = await api<never>('/knowledge/search', {
        method: 'POST',
        body: JSON.stringify({ query: query.value, topK: 5 }),
      })
      hits.value = adaptRagHits(resp)
    }
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    searching.value = false
    searched.value = true
  }
}

function viewDetail(row: KnowledgeAsset) { current.value = row; detailDialog.value = true }

async function reindex(row: KnowledgeAsset) {
  if (IS_MOCK) return ElMessage.success('已重新向量化（Mock）')
  await api(`/knowledge/assets/${row.id}/index`, { method: 'POST' })
  ElMessage.success('已提交重建索引')
  await load()
  setTimeout(load, 3000)
}

async function remove(id: string) {
  await ElMessageBox.confirm('确认删除该素材？会同时清除向量索引。', '提示', { type: 'warning' })
  if (IS_MOCK) {
    assets.value = assets.value.filter((a) => a.id !== id)
    return ElMessage.success('已删除（Mock）')
  }
  await api(`/knowledge/assets/${id}`, { method: 'DELETE' })
  ElMessage.success('已删除')
  await load()
}

/** 小红书分享出来的是「点赞数 + 平台标题 + 口令 + 链接」，剥完没剩几个字就说明没正文 */
function stripShareNoise(text: string): { count: number; cleaned: string } {
  const cleaned = text
    .replace(/https?:\/\/\S+/gi, ' ')
    .replace(/【[^】]*】/g, ' ')
    .replace(/[\u{1F000}-\u{1FAFF}\u2600-\u27BF\uFE0F\u200d]/gu, ' ')
    // 口令：8 位以上且同时含大写字母和数字的随机串
    .replace(/(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{8,}/g, ' ')
    .replace(/^\s*\d{1,6}\s*/, '')
    .replace(/[ \t\u3000]+/g, ' ')
    .trim()
  const count = (cleaned.match(/[\u4e00-\u9fffA-Za-z0-9]/g) || []).length
  return { count, cleaned }
}

async function submitLink() {
  const text = noteLink.value.trim()
  if (!text) return ElMessage.warning('请粘贴链接或文案')
  if (IS_MOCK) {
    linkDialog.value = false
    return ElMessage.success('已提交解析（Mock）')
  }
  // 合规约定：不做自动爬取，只收用户自己粘贴的正文
  const { count, cleaned } = stripShareNoise(text)
  if (count < 20) {
    ElMessage.warning('这段只有标题和链接，没有笔记正文，入库后检索不到。请在小红书里点「复制文案」把正文一起粘贴进来')
    return
  }
  await api('/knowledge/assets', {
    method: 'POST',
    body: JSON.stringify({
      title: '',
      platform: '小红书',
      format: '图文笔记',
      industry: '',
      // 不传 score：后端按正文自动估分（这条以前写死 0，列表里一直是 0 分）
      content: cleaned,
      tags: ['链接导入'],
    }),
  })
  linkDialog.value = false
  noteLink.value = ''
  ElMessage.success('已入库并开始向量化')
  await load()
}
</script>

<style scoped>
.flex-between { display: flex; justify-content: space-between; align-items: center; }
.big-number { font-size: 30px; font-weight: 700; }
.hit-item { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
.hit-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 4px; }
.hit-title { font-size: 13px; font-weight: 600; line-height: 1.4; }
</style>
