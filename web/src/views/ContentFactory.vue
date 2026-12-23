<template>
  <div class="page-container">
    <PageHeader title="AI 内容工厂" subtitle="基于爆款知识库（RAG）+ 商品图解析，一键生成多平台文案与 5 张免费商业海报并派发分镜">
      <template #actions>
        <el-button :icon="VideoCamera" @click="enterStoryboard" :loading="entering">进入分镜编辑</el-button>
        <el-button :icon="Clock" @click="historyVisible = true">生成历史</el-button>
      </template>
    </PageHeader>

    <el-row :gutter="16">
      <el-col :span="9">
        <div class="card">
          <div class="card-title">生成配置 <span class="muted" style="font-weight: 400">· 3 步完成</span></div>

          <div class="step-title">1 选择商品</div>
          <div class="product-picker" @click="pickerVisible = true">
            <el-image :src="selectedProduct.image" style="width: 52px; height: 52px; border-radius: 8px" fit="cover" />
            <div style="min-width: 0">
              <div style="font-weight: 600; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ selectedProduct.title }}</div>
              <div class="muted" style="font-size: 12px">¥{{ selectedProduct.price }} · {{ selectedProduct.platform }}</div>
            </div>
            <el-icon style="margin-left: auto; color: var(--muted)"><ArrowRight /></el-icon>
          </div>

          <div class="step-title">2 上传商品图片</div>
          <el-upload
            action="#"
            :auto-upload="false"
            :limit="4"
            :show-file-list="false"
            accept="image/jpeg,image/png,image/webp,image/gif,image/bmp,.jpg,.jpeg,.png,.webp,.gif,.bmp"
            :on-change="onUploadChange"
          >
            <div style="text-align: center">
              <el-icon><Plus /></el-icon>
              <div style="font-size: 12px; margin-top: 4px">拖图片到这里，或点击选择</div>
            </div>
          </el-upload>
          <div class="muted" style="font-size: 12px; margin-top: 6px">
            jpg / jpeg / png / webp / gif / bmp，每张 ≤ 10MB，最多 4 张
          </div>

          <div v-if="uploadPreview" style="margin-top: 8px">
            <img :src="uploadPreview" alt="上传预览" style="width: 100%; max-height: 160px; object-fit: contain; border-radius: 8px; background: #f6f7fb" />
          </div>

          <div v-if="analyzing" class="parse-box">
            <strong>正在解析图片…</strong>
            <div class="muted" style="font-size: 12px; margin-top: 6px">服务端用 PIL 真实读取像素，计算尺寸、主色、亮度、背景</div>
          </div>

          <div v-if="analysis" class="parse-box">
            <strong>图片实测特征（非推断）</strong>
            <div class="tag-row" style="margin-top: 6px">
              <el-tag v-for="t in analysis.tags" :key="t" size="small" effect="plain">{{ t }}</el-tag>
              <el-tag v-if="analysis.facts.flatBackground" size="small" type="success" effect="plain">纯色背景</el-tag>
              <el-tag v-if="analysis.facts.hasAlpha" size="small" type="success" effect="plain">含透明通道</el-tag>
              <el-tag size="small" type="info" effect="plain">{{ analysis.facts.layoutHint }}</el-tag>
            </div>
            <div class="muted" style="font-size: 12px; margin-top: 6px; line-height: 1.6">{{ analysis.summary }}</div>
            <div v-if="analysis.semanticTags.length" class="tag-row" style="margin-top: 6px">
              <el-tag v-for="t in analysis.semanticTags" :key="t" size="small" type="warning" effect="plain">{{ t }}</el-tag>
            </div>
            <div v-else class="muted" style="font-size: 12px; margin-top: 6px; color: #b8860b">
              语义标签（品类 / 材质 / 卖点）{{ analysis.semanticReason }}
            </div>
          </div>
          <div v-if="analyzeError" class="parse-box" style="border-color: #f0d5d5">
            <strong style="color: #e74c3c">解析失败</strong>
            <div class="muted" style="font-size: 12px; margin-top: 6px">{{ analyzeError }}</div>
          </div>

          <div class="step-title">3 选择目标平台</div>
          <div class="platform-list">
            <div v-for="p in platforms" :key="p.name" class="platform-item" :class="{ picked: picked.includes(p.name) }" @click="togglePlatform(p.name)">
              <el-icon :size="20" :color="p.color"><component :is="p.icon" /></el-icon>
              <div>
                <div style="font-weight: 600">{{ p.name }}</div>
                <div class="muted" style="font-size: 11px">{{ p.desc }}</div>
              </div>
              <el-icon v-if="picked.includes(p.name)" style="margin-left: auto; color: var(--brand)"><CircleCheckFilled /></el-icon>
            </div>
          </div>

          <el-button type="primary" size="large" style="width: 100%; margin-top: 16px" :loading="generating" @click="startGenerate">
            {{ generating ? 'AI 正在创作…' : '开始生成' }}
          </el-button>
        </div>
      </el-col>

      <el-col :span="15">
        <div class="card" style="min-height: 560px">
          <div class="flex-between" style="margin-bottom: 16px; flex-wrap: wrap; gap: 10px">
            <div class="seg">
              <button
                type="button"
                class="seg-item"
                :class="{ active: activeTab === 'posters' }"
                @click="activeTab = 'posters'"
              >
                免费 AI 海报组图
                <span class="seg-count">{{ posters.length }}</span>
              </button>
              <button
                type="button"
                class="seg-item"
                :class="{ active: activeTab === 'copy' }"
                @click="activeTab = 'copy'"
              >
                多平台种草文案
                <span class="seg-count">{{ results.length }}</span>
              </button>
            </div>
            <div v-if="activeTab === 'posters' && posters.length" style="display: flex; gap: 8px; flex-wrap: wrap">
              <el-button
                size="small"
                type="primary"
                :icon="VideoCamera"
                :loading="dispatching"
                @click="dispatchToStoryboardAndEdit"
              >
                按分镜派发到各镜头并生成视频
              </el-button>
            </div>
          </div>

          <!-- Tab 1: 免费 AI 海报组图（默认 5 张） -->
          <template v-if="activeTab === 'posters'">
            <div class="poster-toolbar">
              <el-select v-model="posterProvider" size="small" style="width: 248px">
                <el-option
                  v-for="p in posterProviderOptions"
                  :key="p.id"
                  :label="p.name"
                  :value="p.id"
                  :disabled="Boolean(p.disabled)"
                />
              </el-select>
              <el-select v-model="posterRatio" size="small" style="width: 118px">
                <el-option label="9:16 竖屏" value="9:16" />
                <el-option label="1:1 方形" value="1:1" />
                <el-option label="16:9 横屏" value="16:9" />
              </el-select>
              <el-select v-model="posterCount" size="small" style="width: 96px">
                <el-option :value="3" label="3 张" />
                <el-option :value="5" label="5 张(推荐)" />
                <el-option :value="6" label="6 张" />
              </el-select>
              <el-input
                v-model="posterStyle"
                size="small"
                clearable
                placeholder="可选风格，如：清爽极简 / 暖光露营"
                style="flex: 1; min-width: 150px"
              />
              <el-checkbox
                v-if="!selectedPosterProvider?.supportsReferenceImage"
                v-model="lockRealShots"
                size="small"
                border
                style="margin-right: 0"
              >
                实拍锁同款 (#2/#3)
              </el-checkbox>
              <el-tag v-else size="small" type="success" effect="light">已启用参考图锁同款</el-tag>
              <el-button
                type="primary"
                size="small"
                :icon="Picture"
                :loading="posterGenerating"
                @click="startGeneratePosters"
              >
                {{ posterGenerating ? `生成中 ${posterProgress}%` : `生成 ${posterCount} 张免费海报` }}
              </el-button>
            </div>

            <div class="notice notice-info" style="margin-bottom: 14px; font-size: 12.5px">
              <span>
                当前已接入 <strong>{{ selectedPosterProvider?.name || '智谱 CogView-3-Flash（免费）' }}</strong>：
                先用免费视觉模型提取商品外观特征，再生成 {{ posterCount }} 张风格统一、无乱码文字的商业海报图；
                随后可一键按分镜派发给不同镜头，用免费 <strong>CogVideoX</strong> 图生视频或极速运镜出片。
              </span>
            </div>

            <div v-if="posterGenerating" class="poster-progress-box">
              <div class="flex-between" style="margin-bottom: 6px; font-size: 12.5px">
                <strong>{{ posterNote || '正在免费生成商业海报…' }}</strong>
                <span class="muted">{{ posterProgress }}%</span>
              </div>
              <el-progress :percentage="posterProgress" :show-text="false" />
            </div>

            <div v-if="storyMeta.storyTheme || storyMeta.subjectLock" class="story-lock-box">
              <div v-if="storyMeta.storyTheme" class="story-lock-row">
                <span class="story-lock-badge">故事主线</span>
                <strong>{{ storyMeta.storyTheme }}</strong>
              </div>
              <div v-if="storyMeta.subjectLock" class="story-lock-row">
                <span class="story-lock-badge tone-sub">外观锁定</span>
                <span class="muted">{{ storyMeta.subjectLock }}</span>
              </div>
              <div v-if="storyMeta.styleBible" class="story-lock-row">
                <span class="story-lock-badge tone-style">统一影调</span>
                <span class="muted">{{ storyMeta.styleBible }}</span>
              </div>
            </div>

            <div v-if="posters.length">
              <div class="poster-grid">
                <div v-for="(p, idx) in pagedPosters" :key="p.id" class="poster-card">
                  <div class="poster-img-wrap" :class="`ratio-${(p.ratio || '9:16').replace(':', '-')}`">
                    <el-image
                      :src="p.imageUrl"
                      :preview-src-list="posterPreviewUrls"
                      :initial-index="(posterPage - 1) * posterPageSize + idx"
                      fit="cover"
                      preview-teleported
                      style="width: 100%; height: 100%"
                    />
                    <span class="poster-seq">#{{ p.seq }} · {{ p.role }}</span>
                    <span class="poster-cam">{{ p.camera }}</span>
                  </div>
                  <div class="poster-body">
                    <div class="poster-title" :title="p.title">{{ p.title }}</div>
                    <div class="poster-meta" :title="p.prompt">{{ p.provider }}/{{ p.model }} · {{ p.ratio }}</div>
                    <div class="poster-actions">
                      <el-button
                        link
                        type="primary"
                        size="small"
                        :loading="regeneratingPosterId === p.id"
                        :disabled="posterGenerating"
                        @click="regenerateOnePoster(p, false)"
                      >
                        重画
                      </el-button>
                      <el-button
                        link
                        type="success"
                        size="small"
                        :loading="regeneratingPosterId === p.id"
                        :disabled="posterGenerating"
                        @click="regenerateOnePoster(p, true)"
                      >
                        实拍
                      </el-button>
                      <a :href="p.imageUrl" :download="`poster-${p.seq}.jpg`" target="_blank" class="poster-link">下载</a>
                      <el-button
                        link
                        type="danger"
                        size="small"
                        :disabled="posterGenerating || regeneratingPosterId === p.id"
                        @click="removePoster(p)"
                      >
                        删除
                      </el-button>
                    </div>
                  </div>
                </div>
              </div>
              <TablePager
                v-if="posters.length > posterPageSize"
                v-model:page="posterPage"
                v-model:pageSize="posterPageSize"
                :total="posters.length"
                :page-sizes="[5, 10, 15]"
                compact
                label="张海报"
              />
            </div>

            <div v-else-if="!posterGenerating" class="ready-state" style="min-height: 360px">
              <div class="ready-icon"><el-icon :size="34"><Picture /></el-icon></div>
              <div style="font-size: 16px; font-weight: 700; margin-top: 14px">一键生成 5 张免费电商海报</div>
              <p class="muted" style="max-width: 460px">
                为「{{ selectedProduct.title }}」批量生成首图钩子、主体高光、细节特写、使用场景、氛围收尾 5 张商业海报，
                点击上方按钮即可零费用出图并派发到分镜各镜头。
              </p>
              <el-button type="primary" :icon="Picture" style="margin-top: 8px" @click="startGeneratePosters">
                立即生成 {{ posterCount }} 张免费海报
              </el-button>
            </div>
          </template>

          <!-- Tab 2: 多平台文案 -->
          <template v-else>
          <template v-if="!generating && !resultReady">
            <div class="ready-state">
              <div class="ready-icon"><el-icon :size="34"><MagicStick /></el-icon></div>
              <div style="font-size: 17px; font-weight: 700; margin-top: 14px">准备就绪</div>
              <p class="muted">选择商品与平台，AI 会自动检索爆款知识库，按平台调性生成内容</p>
              <div class="flow-steps">
                <span>① RAG 召回爆款片段</span>
                <span>② 平台化 Prompt 编辑</span>
                <span>③ 生成文案 / 5张免费海报 / 视频</span>
              </div>
            </div>
          </template>

          <template v-if="generating">
            <div class="ready-state">
              <el-icon class="is-loading" :size="40" color="#5b6cff"><Loading /></el-icon>
              <div style="font-size: 17px; font-weight: 700; margin-top: 14px">AI 正在创作…</div>
              <p class="muted">正在召回知识库片段 → 解析商品卖点 → 生成平台内容</p>
              <el-progress :percentage="progress" style="width: 70%; max-width: 420px" />
            </div>
          </template>

          <template v-if="resultReady">
            <div class="flex-between" style="margin-bottom: 12px">
              <div>
                <div style="font-size: 16px; font-weight: 700">生成结果</div>
                <div class="muted" style="font-size: 12px">{{ picked.join(' / ') }} · 基于 {{ hits }} 条知识库片段</div>
              </div>
              <div>
                <el-button size="small" :icon="Refresh" @click="startGenerate">重新生成</el-button>
                <el-button size="small" type="primary" :loading="entering" @click="enterStoryboard">进入分镜编辑</el-button>
              </div>
            </div>
            <div v-for="r in results" :key="r.platform" class="result-box" style="margin-bottom: 12px">
              <div class="flex-between" style="margin-bottom: 6px">
                <el-tag size="small" effect="plain">{{ r.platform }}</el-tag>
                <span v-if="r.quality" class="muted" style="font-size: 12px">自评质量分 {{ r.quality }}</span>
              </div>
              <div class="result-title">{{ r.title }}</div>
              <p style="white-space: pre-wrap">{{ r.body }}</p>
              <div v-if="r.tags?.length" class="tag-row">
                <el-tag v-for="t in r.tags" :key="t" size="small" type="success" effect="plain">#{{ t }}</el-tag>
              </div>
              <div v-if="r.citations?.length" class="muted" style="font-size: 12px; margin-top: 6px">
                召回依据：{{ r.citations.map((c) => `${c.title}（${c.score}）`).join('、') }}
              </div>
              <div v-if="r.error" style="color: #e74c3c; font-size: 12px">生成失败：{{ r.error }}</div>
            </div>
            <el-empty v-if="!results.length" description="暂无结果" :image-size="60" />
          </template>
          </template>
        </div>
      </el-col>
    </el-row>

    <!-- 商品选择 -->
    <el-dialog v-model="pickerVisible" title="选择商品" width="760px">
      <div class="toolbar" style="margin-bottom: 12px">
        <el-input v-model="pickerKeyword" placeholder="搜索商品名称 / 平台" clearable style="width: 280px" />
        <div class="toolbar-spacer" />
        <span class="muted">共 {{ filteredPickerProducts.length }} 件</span>
      </div>
      <el-table :data="pagedPickerProducts" @row-click="pickProduct" highlight-current-row>
        <el-table-column label="商品" min-width="280">
          <template #default="{ row }">
            <div style="display: flex; align-items: center; gap: 10px">
              <el-image :src="row.image" style="width: 42px; height: 42px; border-radius: 6px" fit="cover" />
              <span>{{ row.title }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="platform" label="平台" width="100" />
        <el-table-column prop="price" label="售价" width="90">
          <template #default="{ row }">¥{{ row.price }}</template>
        </el-table-column>
      </el-table>
      <TablePager
        v-model:page="pickerPage"
        v-model:pageSize="pickerPageSize"
        :total="filteredPickerProducts.length"
        :page-sizes="[8, 15, 30]"
        compact
        label="件商品"
      />
    </el-dialog>

    <!-- 生成历史 -->
    <el-drawer v-model="historyVisible" title="生成历史" size="460px">
      <!-- 26 条里同名商品会重复多次，不分类根本找不到「逐镜 AI」那一条 -->
      <div class="history-filter">
        <el-radio-group v-model="modeFilter" size="small">
          <el-radio-button value="all">全部</el-radio-button>
          <el-radio-button value="ai">逐镜 AI</el-radio-button>
          <el-radio-button value="image">图片动效</el-radio-button>
        </el-radio-group>
        <span class="muted" style="font-size: 12px">{{ filteredTasks.length }} 条</span>
      </div>
      <div v-for="task in pagedHistoryTasks" :key="task.id" class="history-item">
        <div style="display: flex; gap: 12px">
          <el-image :src="task.cover" style="width: 62px; height: 62px; border-radius: 6px" fit="cover" />
          <div style="flex: 1">
            <div style="font-weight: 600; font-size: 13px">{{ task.productTitle }}</div>
            <div class="muted" style="font-size: 12px; margin: 4px 0">
              {{ task.createdAt }} · {{ task.duration }}s · {{ task.id }}
            </div>
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
              <el-tag
                :type="task.status === '已完成' ? 'success' : task.status === '失败' ? 'danger' : 'warning'"
                size="small"
              >{{ task.status }}</el-tag>
              <el-tag v-if="task.renderMode === 'ai'" type="warning" size="small" effect="dark">逐镜 AI</el-tag>
              <el-tag v-else-if="task.renderMode === 'image'" size="small" effect="plain">图片动效</el-tag>
            </div>
          </div>
        </div>
        <div style="display: flex; gap: 12px; margin-top: 8px">
          <el-button v-if="task.output" link type="primary" size="small" @click="playVideo(task)">播放成片</el-button>
          <el-button link type="primary" size="small" @click="$router.push('/storyboard/' + (task.storyboardId || task.id))">查看 / 编辑分镜</el-button>
        </div>
      </div>
      <TablePager
        v-if="filteredTasks.length > historyPageSize"
        v-model:page="historyPage"
        v-model:pageSize="historyPageSize"
        :total="filteredTasks.length"
        :page-sizes="[6, 12, 24]"
        compact
        label="条记录"
      />
      <el-empty v-if="!filteredTasks.length" description="这个分类下还没有出片记录" :image-size="80" />
    </el-drawer>

    <!-- 成片播放 -->
    <el-dialog v-model="playerVisible" :title="playing?.productTitle || '成片'" width="420px" destroy-on-close>
      <video
        v-if="playing?.output"
        :src="playing.output"
        controls
        autoplay
        playsinline
        style="width: 100%; background: #000; border-radius: 8px"
      />
      <div class="muted" style="font-size: 12px; margin-top: 8px">
        {{ playing?.id }} · {{ playing?.createdAt }} · {{ playing?.duration }}s
        <a v-if="playing?.output" :href="playing.output" target="_blank" style="margin-left: 8px">下载 MP4</a>
      </div>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Plus, ArrowRight, CircleCheckFilled, MagicStick, Clock, Loading, Refresh, Picture, VideoCamera } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK } from '@/api/client'
import { adaptProducts, adaptVideoTasks } from '@/api/adapters'
import { mockProducts, mockVideoTasks } from '@/api/mock'
import type { PosterAsset, PosterCapability, PosterProviderInfo, Product, VideoTask } from '@/types'

interface ResultItem {
  platform: string
  title: string
  body: string
  tags?: string[]
  quality?: number
  error?: string
  citations?: { title: string; score: number }[]
}

interface ImageFacts {
  size: string
  format: string
  fileSize: number
  width: number
  height: number
  flatBackground: boolean
  hasAlpha: boolean
  backgroundColor: string
  backgroundKind: string
  layoutHint: string
  brightness: number
  tone: string
  dominantColorName: string
  dominantColor: { hex: string; ratio: number }
  subject: { areaRatio: number; centered: boolean } | null
}

interface AnalysisResult {
  facts: ImageFacts
  tags: string[]
  summary: string
  semanticTags: string[]
  semanticReason: string
}

const DEFAULT_POSTER_PROVIDERS: PosterProviderInfo[] = [
  {
    id: 'zhipu',
    name: '智谱 CogView-3-Flash（免费推荐）',
    model: 'cogview-3-flash',
    configured: true,
    free: true,
    supportsReferenceImage: false,
    reason: '',
    note: '智谱免费生图，国内直连无需充值',
  },
  {
    id: 'google',
    name: 'Google Nano Banana 2.1（需绑定结算）',
    model: 'gemini-nano-banana-2.1',
    configured: false,
    free: false,
    supportsReferenceImage: true,
    reason: 'Google Free Tier 配额为 0',
    note: '绑定海外结算后可用',
  },
]

const activeTab = ref<'posters' | 'copy'>('posters')
const posterCap = ref<PosterCapability | null>(null)
const posterProvider = ref<string>('zhipu')
const posterRatio = ref<string>('9:16')
const posterCount = ref<number>(5)
const posterStyle = ref<string>('')
const posters = ref<PosterAsset[]>([])
const posterGenerating = ref(false)
const lockRealShots = ref(false)
const posterProgress = ref(0)
const posterNote = ref('')
const storyMeta = ref<{ storyTheme: string; subjectLock: string; styleBible: string }>({
  storyTheme: '',
  subjectLock: '',
  styleBible: '',
})
const regeneratingPosterId = ref('')
const dispatching = ref(false)
const posterPage = ref(1)
const posterPageSize = ref(5)
const pickerKeyword = ref('')
const pickerPage = ref(1)
const pickerPageSize = ref(8)
const historyPage = ref(1)
const historyPageSize = ref(6)

const posterProviderOptions = computed(() =>
  posterCap.value?.providers?.length ? posterCap.value.providers : DEFAULT_POSTER_PROVIDERS,
)
const selectedPosterProvider = computed(() =>
  posterProviderOptions.value.find((p) => p.id === posterProvider.value) ?? posterProviderOptions.value[0],
)
const posterPreviewUrls = computed(() => posters.value.map((p) => p.imageUrl))
const pagedPosters = computed(() => {
  const start = (posterPage.value - 1) * posterPageSize.value
  return posters.value.slice(start, start + posterPageSize.value)
})

const products = ref<Product[]>([])
const tasks = ref<VideoTask[]>([])
const selectedProduct = ref<Product>(mockProducts[0])
const picked = ref<string[]>(['小红书', '抖音'])
const analyzing = ref(false)
const analysis = ref<AnalysisResult | null>(null)
const analyzeError = ref('')
const uploadPreview = ref('')
const uploadUrl = ref('')
const generating = ref(false)
const resultReady = ref(false)
const progress = ref(0)
const hits = ref(4)
const pickerVisible = ref(false)
const historyVisible = ref(false)
const modeFilter = ref<'all' | 'ai' | 'image'>('all')
const playerVisible = ref(false)
const playing = ref<VideoTask | null>(null)
function playVideo(t: VideoTask) {
  playing.value = t
  playerVisible.value = true
}
const results = ref<ResultItem[]>([])

/** 历史列表按画面来源筛：全部 / 逐镜 AI / 图片动效 */
const filteredTasks = computed(() =>
  modeFilter.value === 'all' ? tasks.value : tasks.value.filter((t) => t.renderMode === modeFilter.value)
)

const pagedHistoryTasks = computed(() => {
  const start = (historyPage.value - 1) * historyPageSize.value
  return filteredTasks.value.slice(start, start + historyPageSize.value)
})

const filteredPickerProducts = computed(() => {
  const kw = pickerKeyword.value.trim().toLowerCase()
  if (!kw) return products.value
  return products.value.filter((p) => p.title.toLowerCase().includes(kw) || p.platform.toLowerCase().includes(kw))
})

const pagedPickerProducts = computed(() => {
  const start = (pickerPage.value - 1) * pickerPageSize.value
  return filteredPickerProducts.value.slice(start, start + pickerPageSize.value)
})

watch(modeFilter, () => { historyPage.value = 1 })
watch(pickerKeyword, () => { pickerPage.value = 1 })

const platforms = [
  { name: '微信公众号', desc: '深度长图文 · 1200-1800 字', icon: 'Document', color: '#2aae67' },
  { name: '今日头条', desc: '资讯图文 · 800-1200 字', icon: 'Newspaper', color: '#e74c3c' },
  { name: '知乎', desc: '问答体 · 1000-1400 字', icon: 'ChatLineSquare', color: '#3b82f6' },
  { name: '小红书', desc: '种草笔记 + 商品海报', icon: 'Reading', color: '#ff2e4d' },
  { name: '抖音', desc: '口播视频 + 分镜脚本', icon: 'VideoCamera', color: '#1f2437' },
]

async function loadPosterCapability() {
  if (IS_MOCK) return
  try {
    const cap = await api<PosterCapability>('/posters/capability')
    posterCap.value = cap
    if (cap.provider) posterProvider.value = cap.provider
  } catch {
    // 能力探测失败不影响主流程
  }
}

async function loadProductPosters(productId?: string) {
  if (IS_MOCK || !productId) {
    posters.value = []
    return
  }
  try {
    const list = await api<PosterAsset[]>(`/posters?product_id=${encodeURIComponent(productId)}&limit=20`)
    posters.value = list || []
  } catch {
    posters.value = []
  }
}

onMounted(async () => {
  if (IS_MOCK) {
    products.value = mockProducts
    tasks.value = mockVideoTasks
    return
  }
  await loadPosterCapability()
  const p = await api<never>('/products?size=200')
  products.value = adaptProducts(p)
  if (products.value.length) {
    selectedProduct.value = products.value[0]
    await loadProductPosters(selectedProduct.value.id)
  }
  const t = await api<never>('/video-tasks')
  tasks.value = adaptVideoTasks(t)
})

function togglePlatform(name: string) {
  picked.value = picked.value.includes(name) ? picked.value.filter((p) => p !== name) : [...picked.value, name]
}
function pickProduct(row: Product) {
  selectedProduct.value = row
  pickerVisible.value = false
  storyMeta.value = { storyTheme: '', subjectLock: '', styleBible: '' }
  loadProductPosters(row.id)
}

async function startGeneratePosters() {
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：请连接真实后端以免费生成商业海报')
    return
  }
  if (!selectedProduct.value?.id) {
    ElMessage.warning('请先选择一个商品')
    return
  }
  activeTab.value = 'posters'
  posterGenerating.value = true
  posterProgress.value = 5
  posterNote.value = '正在提交免费海报生成任务…'
  try {
    const { taskId } = await api<{ taskId: string }>('/posters/generate', {
      method: 'POST',
      retries: 0,
      body: JSON.stringify({
        productId: selectedProduct.value.id,
        referenceImage: uploadUrl.value || '',
        count: posterCount.value,
        ratio: posterRatio.value,
        provider: posterProvider.value,
        style: posterStyle.value.trim(),
        autoDispatch: false,
        lockRealShots: selectedPosterProvider.value?.supportsReferenceImage ? false : lockRealShots.value,
      }),
    })
    storyMeta.value = { storyTheme: '', subjectLock: '', styleBible: '' }
    for (let i = 0; i < 150; i++) {
      await new Promise((r) => setTimeout(r, 2000))
      const t = await api<{
        status: string
        progress: number
        note: string
        error: string
        storyTheme?: string
        subjectLock?: string
        styleBible?: string
        posters: PosterAsset[]
      }>(`/posters/tasks/${taskId}`)
      posterProgress.value = t.progress || posterProgress.value
      posterNote.value = t.note || posterNote.value
      if (t.storyTheme || t.subjectLock || t.styleBible) {
        storyMeta.value = {
          storyTheme: t.storyTheme || storyMeta.value.storyTheme,
          subjectLock: t.subjectLock || storyMeta.value.subjectLock,
          styleBible: t.styleBible || storyMeta.value.styleBible,
        }
      }
      if (t.posters?.length) {
        posters.value = t.posters
      }
      if (t.status === '已完成') {
        posterProgress.value = 100
        if (t.error) ElMessage.warning(t.error)
        else ElMessage.success(t.note || `已免费生成 ${posters.value.length} 张海报`)
        await loadProductPosters(selectedProduct.value.id)
        return
      }
      if (t.status === '失败') {
        throw new Error(t.error || '海报生成失败')
      }
    }
    throw new Error('海报生成超时，请刷新后查看已生成的图片')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    posterGenerating.value = false
  }
}

async function regenerateOnePoster(p: PosterAsset, useRealPhoto = false) {
  if (IS_MOCK) return
  regeneratingPosterId.value = p.id
  try {
    const res = await api<{ poster: PosterAsset; syncedShots: number }>(`/posters/${p.id}/regenerate`, {
      method: 'POST',
      timeoutMs: 90_000,
      retries: 0,
      body: JSON.stringify({
        ratio: posterRatio.value,
        provider: posterProvider.value,
        syncShots: true,
        useRealPhoto,
        referenceImage: useRealPhoto ? (uploadUrl.value || '') : '',
      }),
    })
    const idx = posters.value.findIndex((item) => item.id === p.id)
    if (idx >= 0) posters.value[idx] = res.poster
    ElMessage.success(
      `第 ${p.seq} 张海报已${useRealPhoto ? '替换为实拍精修图' : '重新免费生成'}${res.syncedShots ? `，并同步更新 ${res.syncedShots} 个分镜镜头` : ''}`,
    )
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    regeneratingPosterId.value = ''
  }
}

async function removePoster(p: PosterAsset) {
  if (IS_MOCK) return
  try {
    await api(`/posters/${p.id}`, { method: 'DELETE' })
    posters.value = posters.value.filter((item) => item.id !== p.id)
    ElMessage.success('已删除海报')
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function dispatchToStoryboardAndEdit() {
  if (IS_MOCK) {
    router.push('/storyboard/sb-demo01')
    return
  }
  if (!posters.value.length) {
    ElMessage.warning('请先生成免费海报')
    return
  }
  dispatching.value = true
  try {
    const sb = await api<{ id: string; shots?: unknown[] }>('/storyboards/ensure', {
      method: 'POST',
      body: JSON.stringify({ productId: selectedProduct.value?.id || '' }),
    })
    const latestBatch = posters.value[0]?.batchId || ''
    const batchPosters = latestBatch
      ? posters.value.filter((p) => p.batchId === latestBatch)
      : posters.value.slice(0, 6)

    if (sb.shots?.length) {
      const disp = await api<{ dispatched?: { matched?: number } }>(`/storyboards/${sb.id}/dispatch-posters`, {
        method: 'POST',
        body: JSON.stringify({
          posterIds: batchPosters.map((p) => p.id),
          resetAiVideo: true,
        }),
      })
      const matched = disp.dispatched?.matched ?? 0
      ElMessage.success(`已将 ${batchPosters.length} 张免费海报智能派发到 ${matched} 个分镜镜头`)
      router.push('/storyboard/' + sb.id)
    } else {
      ElMessage.info('该商品尚无分镜脚本：进入分镜后点「AI 重新生成分镜」，即可一键派发这批海报')
      router.push({ path: '/storyboard/' + sb.id, query: latestBatch ? { batch: latestBatch } : {} })
    }
  } catch (e) {
    ElMessage.error('派发分镜失败：' + (e as Error).message)
  } finally {
    dispatching.value = false
  }
}

// 进入分镜编辑：先按当前商品取真实分镜（有则复用，无则按商品事实新建），再跳转。
// 之前是硬编码 '/storyboard/V001'，该 id 在库里不存在 → 打开就是 0 镜头空页。
const router = useRouter()
const entering = ref(false)
async function enterStoryboard() {
  if (IS_MOCK) {
    router.push('/storyboard/sb-demo01')
    return
  }
  entering.value = true
  try {
    const sb = await api<{ id: string; shots?: unknown[] }>('/storyboards/ensure', {
      method: 'POST',
      body: JSON.stringify({ productId: selectedProduct.value?.id || '' }),
    })
    if (!sb.shots?.length) ElMessage.info('该商品还没有分镜，进去后点「AI 重新生成分镜」即可')
    router.push('/storyboard/' + sb.id)
  } catch (e) {
    ElMessage.error('打开分镜失败：' + (e as Error).message)
  } finally {
    entering.value = false
  }
}

async function uploadRaw(file: File, endpoint: string) {
  const fd = new FormData()
  fd.append('file', file)
  const resp = await fetch(`/api${endpoint}`, { method: 'POST', body: fd })
  const json = await resp.json().catch(() => ({ code: -1, message: '响应不是 JSON' }))
  if (!resp.ok || json.code !== 0) throw new Error(json.message || `HTTP ${resp.status}`)
  return json.data
}

async function onUploadChange(file: { raw?: File }) {
  const raw = file.raw
  if (!raw) return
  analyzeError.value = ''
  analysis.value = null

  if (raw.size > 10 * 1024 * 1024) {
    analyzeError.value = `图片 ${(raw.size / 1024 / 1024).toFixed(1)}MB，超过 10MB 上限`
    return
  }

  uploadPreview.value = URL.createObjectURL(raw)
  if (IS_MOCK) {
    analyzeError.value = '当前是 Mock 模式，解析需要连接后端（VITE_USE_MOCK=false）'
    return
  }

  analyzing.value = true
  try {
    // 真上传落盘（可被商品图复用），同时拿到真实解析结果
    const up = await uploadRaw(raw, '/uploads/image')
    uploadUrl.value = up.url
    analysis.value = await uploadRaw(raw, '/content/analyze-image')
  } catch (e) {
    analyzeError.value = (e as Error).message
  } finally {
    analyzing.value = false
  }
}

async function startGenerate() {
  if (!picked.value.length) return ElMessage.warning('请至少选择一个目标平台')
  activeTab.value = 'copy'

  if (IS_MOCK) {
    generating.value = true
    resultReady.value = false
    progress.value = 0
    const timer = setInterval(() => { progress.value = Math.min(progress.value + 8, 96) }, 180)
    await new Promise((resolve) => setTimeout(resolve, 2000))
    clearInterval(timer)
    progress.value = 100
    generating.value = false
    resultReady.value = true
    return
  }

  generating.value = true
  resultReady.value = false
  progress.value = 5
  results.value = []
  try {
    const { taskId } = await api<{ taskId: string }>('/content/generate', {
      method: 'POST',
      body: JSON.stringify({ productId: selectedProduct.value.id, platforms: picked.value, tone: '专业种草' }),
    })

    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 2000))
      const task = await api<{ status: string; progress: number; results: ResultItem[]; error: string }>(
        `/content/tasks/${taskId}`,
      )
      progress.value = task.progress || progress.value
      if (task.status === '已完成') {
        results.value = task.results ?? []
        progress.value = 100
        resultReady.value = true
        ElMessage.success(`已生成 ${results.value.length} 个平台文案`)
        return
      }
      if (task.status === '失败') {
        throw new Error(task.error || '生成失败')
      }
    }
    throw new Error('生成超时，请稍后在历史中查看')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    generating.value = false
  }
}
</script>

<style scoped>
.step-title { font-weight: 600; font-size: 13px; margin: 18px 0 10px; color: #39415e; }
.step-title:first-of-type { margin-top: 6px; }
.product-picker { border: 1px dashed var(--border); border-radius: 8px; padding: 10px; display: flex; align-items: center; gap: 10px; cursor: pointer; }
.product-picker:hover { border-color: var(--brand); }
.parse-box { background: #f6f8ff; border-radius: 8px; padding: 10px 12px; margin-top: 10px; font-size: 12px; }
.tag-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.platform-list { display: grid; gap: 8px; }
.platform-item { border: 1px solid var(--border); border-radius: 8px; padding: 9px 12px; display: flex; align-items: center; gap: 10px; cursor: pointer; font-size: 13px; }
.platform-item.picked { border-color: var(--brand); background: #f6f8ff; }
.ready-state { height: 100%; min-height: 460px; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; }
.ready-icon { width: 72px; height: 72px; border-radius: 18px; background: linear-gradient(135deg, #eceaff, #d9defc); color: var(--brand); display: grid; place-items: center; }
.flow-steps { display: flex; gap: 16px; margin-top: 18px; flex-wrap: wrap; justify-content: center; color: var(--muted); font-size: 12px; }
.flow-steps span { border: 1px solid var(--border); border-radius: 14px; padding: 5px 12px; }
.result-box { border: 1px solid var(--border); border-radius: 10px; padding: 18px; background: #fcfcff; line-height: 1.8; }
.result-title { font-size: 17px; font-weight: 700; margin-bottom: 10px; }
.history-item { border-bottom: 1px solid var(--border); padding: 12px 0; }
.history-filter { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
.flex-between { display: flex; justify-content: space-between; align-items: center; }
.poster-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
.poster-progress-box { background: #f6f8ff; border: 1px solid var(--brand-100); border-radius: 10px; padding: 10px 12px; margin-bottom: 14px; }
.poster-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; }
@media (max-width: 1280px) { .poster-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
.story-lock-box { background: #f8faff; border: 1px solid #dbe6ff; border-radius: 10px; padding: 10px 12px; margin-bottom: 12px; display: grid; gap: 5px; font-size: 12px; line-height: 1.5; }
.story-lock-row { display: flex; align-items: flex-start; gap: 8px; }
.story-lock-badge { flex: none; background: #2f6bff; color: #fff; font-size: 10.5px; font-weight: 600; padding: 1px 7px; border-radius: 5px; margin-top: 1px; }
.story-lock-badge.tone-sub { background: #0f766e; }
.story-lock-badge.tone-style { background: #7c3aed; }
.poster-card { border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background: #fff; transition: transform 0.15s ease, box-shadow 0.15s ease; }
.poster-card:hover { transform: translateY(-2px); box-shadow: var(--shadow-card); }
.poster-img-wrap { position: relative; width: 100%; background: #0f1424; overflow: hidden; }
.poster-img-wrap.ratio-9-16 { aspect-ratio: 9 / 14; }
.poster-img-wrap.ratio-1-1 { aspect-ratio: 1 / 1; }
.poster-img-wrap.ratio-16-9 { aspect-ratio: 16 / 10; }
.poster-seq { position: absolute; left: 6px; top: 6px; background: rgba(15, 20, 36, 0.72); color: #fff; font-size: 11px; padding: 2px 7px; border-radius: 6px; backdrop-filter: blur(4px); }
.poster-cam { position: absolute; right: 6px; top: 6px; background: rgba(47, 107, 255, 0.86); color: #fff; font-size: 10.5px; padding: 2px 6px; border-radius: 6px; }
.poster-body { padding: 8px 10px; }
.poster-title { font-size: 12.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.poster-meta { font-size: 11px; color: var(--muted); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.poster-actions { display: flex; align-items: center; justify-content: space-between; margin-top: 6px; border-top: 1px solid var(--border); padding-top: 4px; }
.poster-link { font-size: 12px; color: var(--brand); text-decoration: none; }
.poster-link:hover { text-decoration: underline; }
</style>
