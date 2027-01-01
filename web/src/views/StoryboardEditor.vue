<template>
  <div class="page-container">
    <PageHeader
      :title="`AI 视频工厂${boardTitle ? ' · ' + boardTitle : ''}`"
      subtitle="选商品（可选传参考图）→ AI 策划真人实测口播剧本 → 对话微调 → Google Flow（Omni 1.2 / Veo 3.1）原生中文口播一键出片"
    >
      <template #actions>
        <el-button :icon="Picture" @click="$router.push('/content')">去 AI 海报工厂</el-button>
        <el-button :icon="Clock" @click="openHistoryDrawer">生成历史</el-button>
        <el-button :icon="MagicStick" :loading="regenerating" :disabled="generating || !sbId" @click="generateOneShotScript">
          {{ regenerating ? 'AI 写剧本中…' : hasScript ? '重新生成大片剧本' : '一键生成剧本' }}
        </el-button>
        <el-button type="primary" :icon="VideoCamera" :loading="generating" :disabled="!sbId" @click="generateVideo">
          {{ generating ? `出片中 ${renderProgress}%` : '一键生成宣传大片' }}
        </el-button>
      </template>
    </PageHeader>

    <el-row :gutter="16">
      <!-- 左侧主工作台：成片预览 + 一镜到底剧本 + 对话微调 -->
      <el-col :span="15">
        <!-- 1. Google Flow 成片预览区（纯净视频舞台，不混入海报） -->
        <div class="card" style="margin-bottom: 16px">
          <div class="preview">
            <div class="preview-bar">
              <div class="preview-title">
                <span>Google Flow 真人口播宣传片预览</span>
                <span v-if="videoUrl" class="dot-ok" />
                <span v-else class="muted" style="font-size: 11.5px; color: #94a3b8">（尚未出片，当前展示主体参考图）</span>
              </div>
              <div class="preview-meta">
                <span class="flow-engine-badge">{{ selectedModelLabel || 'google-flow/omni-1.2' }}</span>
                <el-button
                  v-if="videoUrl"
                  size="small"
                  type="warning"
                  round
                  @click="openVideoDispatchDialog()"
                >
                  {{ videoDispatched ? '已下发多平台 ✓' : '一键下发多平台获客' }}
                </el-button>
                <el-button
                  v-if="videoUrl"
                  size="small"
                  type="success"
                  round
                  :loading="publishingVideo"
                  @click="publishVideoToMiniProgram"
                >
                  {{ videoPublished ? '已同步小程序 ✓' : '一键同步到小程序' }}
                </el-button>
                <a v-if="videoUrl" :href="videoUrl" download target="_blank" class="preview-download">下载 MP4</a>
              </div>
            </div>

            <div class="preview-stage">
              <div class="phone-frame" :class="`ratio-${settings.ratio.replace(':', '-')}`">
                <video
                  v-if="videoUrl"
                  :key="videoUrl"
                  :src="videoUrl"
                  :poster="effectiveRefImage || undefined"
                  controls
                  playsinline
                  webkit-playsinline
                  x5-playsinline
                  x5-video-player-type="h5"
                  preload="metadata"
                  class="phone-media"
                  @error="onVideoPlayError"
                />
                <template v-else>
                  <el-image
                    v-if="effectiveRefImage"
                    :src="effectiveRefImage"
                    class="phone-media"
                    fit="cover"
                  />
                  <div class="preview-overlay" :class="{ subtle: Boolean(effectiveRefImage) }">
                    <el-icon v-if="!effectiveRefImage" :size="40" color="#fff"><VideoPlay /></el-icon>
                    <div style="font-size: 12px; margin-top: 6px">
                      {{ generating ? (renderNote || `Google Flow 正在生成 ${videoDuration}s 口播宣传片 (${renderProgress}%)…`) : `准备就绪 · ${videoDuration}s 真人原生中文口播` }}
                    </div>
                  </div>
                </template>
              </div>
            </div>

            <div v-if="generating" style="margin-top: 10px">
              <div class="flex-between" style="font-size: 12px; color: #cbd5e1; margin-bottom: 4px">
                <span>{{ renderNote || 'Google Flow 正在生成真人实测口播宣传片，请稍候…' }}</span>
                <span>{{ renderProgress }}%</span>
              </div>
              <el-progress :percentage="renderProgress" :show-text="false" />
            </div>
          </div>
        </div>

        <!-- 2. 一镜到底宣传剧本 + 对话微调 -->
        <div class="card">
          <div class="flex-between" style="margin-bottom: 12px; gap: 10px; flex-wrap: wrap">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <strong style="font-size: 15px">商业口播宣传剧本</strong>
              <el-tag size="small" type="primary" effect="light">Google Flow · AI 导演编剧</el-tag>
              <el-tag size="small" type="success" effect="light">真人原生中文口播 · 音画同步</el-tag>
              <el-tag size="small" type="info" effect="plain">{{ videoDuration }} 秒实测成片</el-tag>
            </div>
            <div style="display: flex; gap: 8px">
              <el-button
                size="small"
                type="primary"
                plain
                :icon="MagicStick"
                :loading="regenerating"
                :disabled="generating || !sbId"
                @click="generateOneShotScript"
              >
                {{ regenerating ? '生成中…' : hasScript ? 'AI 换一版剧本' : '一键生成剧本' }}
              </el-button>
              <el-button
                v-if="hasScript"
                size="small"
                plain
                :loading="saving"
                :disabled="generating"
                @click="saveScriptOnly"
              >
                保存修改
              </el-button>
            </div>
          </div>

          <el-alert
            v-if="boardRationale"
            type="success"
            :closable="true"
            show-icon
            style="margin-bottom: 12px"
            :title="`导演创意说明：${boardRationale}`"
          />

          <div v-if="findings.length" style="margin-bottom: 12px">
            <el-alert
              :title="`合规门禁：${findings.filter((f) => f.level === 'block').length} 项拦截 · ${findings.filter((f) => f.level === 'warn').length} 项提醒`"
              :type="findings.some((f) => f.level === 'block') ? 'error' : 'warning'"
              :closable="false"
              show-icon
            />
            <div v-for="(f, i) in findings" :key="i" class="finding-item">
              <el-tag size="small" :type="f.level === 'block' ? 'danger' : 'warning'">
                {{ f.level === 'block' ? '拦截' : '提醒' }}
              </el-tag>
              <span style="margin-left: 6px">{{ f.problem }}</span>
              <span class="muted" style="margin-left: 6px">（修法：{{ f.fix }}）</span>
            </div>
          </div>

          <div v-if="!hasScript && !regenerating" class="empty-script">
            <div style="font-weight: 600; font-size: 14px; margin-bottom: 6px">还没有大片剧本，点一下立即策划</div>
            <div class="muted" style="font-size: 12.5px; margin-bottom: 12px">
              AI 广告导演会结合「{{ boardTitle || '当前商品' }}」本身特性，策划 {{ videoDuration }} 秒原生多镜头商业大片画面与专业配音台词
            </div>
            <el-button type="primary" :icon="MagicStick" @click="generateOneShotScript">
              一键生成 {{ videoDuration }} 秒商业大片剧本
            </el-button>
          </div>

          <template v-else>
            <div class="field-group" style="margin-bottom: 16px">
              <div class="field-label">
                <span>商业大片剧本（支持时间戳多镜头切换与原生声音氛围，可直接手动修改）</span>
                <span class="muted" style="font-weight: 400">{{ (scriptVisual || '').length }} 字</span>
              </div>
              <el-input
                v-model="scriptVisual"
                type="textarea"
                :rows="7"
                :disabled="generating || regenerating"
                placeholder="例如：多镜头商业大片。镜头1[0-4秒] 电影感特写开场，柔光掠过商品材质肌理；镜头2[4-10秒] 纤手优雅操作演示核心功能结构；镜头3[10-15秒] 自然生活空间全景氛围定格…"
              />
            </div>

            <!-- 底部对话微调：普通人像聊天一样直接说哪里不对 -->
            <div class="chat-refine-box">
              <div class="chat-refine-head">
                <strong>像聊天一样微调剧本（哪里不合适直接说人话）</strong>
                <span class="muted" style="font-size: 11.5px">AI 会保留满意的部分，只按你的要求改画面与口播</span>
              </div>
              <div class="chat-refine-row">
                <el-input
                  v-model="chatInstruction"
                  clearable
                  :disabled="chatEditing || generating || regenerating"
                  placeholder="例如：换成男生在办公室加班演示；口播再接地气一点，重点强调慢回弹不压手臂"
                  @keyup.enter="submitChatRefine"
                />
                <el-button
                  type="primary"
                  :icon="MagicStick"
                  :loading="chatEditing"
                  :disabled="generating || regenerating"
                  @click="submitChatRefine"
                >
                  {{ chatEditing ? '微调中…' : 'AI 按我说的微调' }}
                </el-button>
              </div>
              <div class="chat-refine-chips">
                <el-tag
                  v-for="q in QUICK_REFINES"
                  :key="q"
                  size="small"
                  effect="plain"
                  style="cursor: pointer"
                  @click="chatInstruction = q"
                >
                  {{ q }}
                </el-tag>
              </div>
              <div v-if="chatReply" class="chat-refine-reply">
                AI 已微调：{{ chatReply }}
              </div>
            </div>
          </template>
        </div>
      </el-col>

      <!-- 右侧：商品选择 + 参考图 + 引擎设置 + 一键出片 -->
      <el-col :span="9">
        <!-- 1. 商品与参考图 -->
        <div class="card" style="margin-bottom: 16px">
          <div class="card-title" style="margin-bottom: 12px">1. 选择商品与参考图</div>

          <div class="field-label">当前商品</div>
          <el-select
            :model-value="boardProductId"
            filterable
            placeholder="请选择要做宣传片的商品"
            style="width: 100%; margin-bottom: 12px"
            :disabled="generating || switchingProduct"
            @change="switchProductStoryboard"
          >
            <el-option
              v-for="p in allProducts"
              :key="p.id"
              :label="`${p.title}（¥${p.price}）`"
              :value="p.id"
            />
          </el-select>

          <div class="field-label" style="margin-top: 4px">
            <span>视频首帧参考图（可选 · 不传则自动用商品图）</span>
          </div>
          <div class="ref-card">
            <img
              v-if="effectiveRefImage"
              :src="effectiveRefImage"
              alt="视频参考图"
              class="ref-thumb"
            />
            <div v-else class="ref-thumb ref-empty">暂无图</div>
            <div class="ref-info">
              <div style="font-weight: 600; font-size: 12.5px">
                {{ customRefImage ? '已使用自定义参考图' : cleanRefUrl ? '已使用无字高清商品图' : '默认使用当前商品图' }}
              </div>
              <div class="muted" style="font-size: 11.5px; line-height: 1.5; margin: 4px 0 8px">
                可上传你刚做的海报/实拍图作为首帧；若原图带 1688 促销字，可点「去原图字」洗干净。
              </div>
              <div style="display: flex; gap: 6px; flex-wrap: wrap">
                <el-button
                  size="small"
                  plain
                  :icon="Upload"
                  :loading="uploadingRef"
                  :disabled="generating"
                  @click="triggerRefUpload"
                >
                  {{ uploadingRef ? '上传中…' : '上传参考图' }}
                </el-button>
                <el-button
                  size="small"
                  plain
                  :icon="MagicStick"
                  :loading="cleaningRef"
                  :disabled="generating"
                  @click="generateCleanRef"
                >
                  {{ cleaningRef ? '去字中…' : '一键去原图字' }}
                </el-button>
                <el-button
                  v-if="customRefImage"
                  size="small"
                  link
                  type="info"
                  :disabled="generating"
                  @click="clearCustomRef"
                >
                  恢复商品图
                </el-button>
              </div>
              <input
                ref="refInputRef"
                type="file"
                accept="image/*"
                style="display: none"
                @change="onRefFileSelected"
              />
            </div>
          </div>
        </div>

        <!-- 2. 视频引擎与参数设置 -->
        <div class="card">
          <div class="card-head" style="margin-bottom: 12px">
            <div class="card-title" style="margin: 0">2. 视频引擎设置</div>
            <span v-if="selectedProviderInfo" class="badge" :class="selectedProviderInfo.configured ? 'badge-success' : 'badge-warn'">
              {{ selectedProviderInfo.configured ? '引擎就绪' : '待配密钥' }}
            </span>
          </div>

          <el-form label-width="96px" size="small">
            <el-form-item label="视频比例">
              <el-select v-model="settings.ratio" :disabled="generating" style="width: 100%">
                <el-option label="9:16 竖屏（抖音 / 小红书推荐）" value="9:16" />
                <el-option label="16:9 横屏（大屏演示 / B站）" value="16:9" />
                <el-option label="1:1 方形（淘宝主图视频）" value="1:1" />
              </el-select>
            </el-form-item>

            <el-form-item label="视频时长">
              <el-radio-group v-model="videoDuration" :disabled="generating" @change="onDurationChange">
                <el-radio-button :value="8">8 秒口播(推荐)</el-radio-button>
                <el-radio-button :value="10">10 秒精华</el-radio-button>
                <el-radio-button :value="15">15 秒大片</el-radio-button>
              </el-radio-group>
            </el-form-item>

            <el-form-item label="大片风格">
              <el-select v-model="videoStyle" :disabled="generating" style="width: 100%">
                <el-option label="亲切博主面对面真人口播（推荐）" value="" />
                <el-option label="电影感真人实景体验（自然光生活氛围）" value="无印良品与亚朵星球级电影感真人生活实景商业大片，人物自然沉浸使用商品并配合材质细节特写" />
                <el-option label="高端产品光影大片（无真人 / 优雅手部演示）" value="Apple与戴森级高端纯产品商业光影大片，不强制真人出镜，用电影雕塑光影、微距材质特写与优雅局部手部演示展现核心工艺与功能" />
              </el-select>
            </el-form-item>

            <el-form-item label="视频引擎">
              <el-select v-model="videoProvider" :disabled="generating" style="width: 100%" @change="onProviderChange">
                <el-option
                  v-for="p in providerOptions"
                  :key="p.id"
                  :label="p.name"
                  :value="p.id"
                  :disabled="Boolean(p.disabled)"
                />
              </el-select>
            </el-form-item>

            <el-form-item v-if="selectedProviderInfo?.models?.length" label="Flow 模型">
              <el-select v-model="videoModel" :disabled="generating" style="width: 100%" @change="onModelChange">
                <el-option
                  v-for="m in selectedProviderInfo.models"
                  :key="m.id"
                  :label="m.label"
                  :value="m.id"
                />
              </el-select>
            </el-form-item>

            <el-form-item label="背景音乐">
              <el-select v-model="settings.bgm" :disabled="generating" style="width: 100%">
                <el-option label="保留纯粹人声（推荐）" value="none" />
                <el-option label="轻快电商（低音量混入）" value="upbeat" />
                <el-option label="温柔种草（低音量混入）" value="warm" />
                <el-option label="高级极简（低音量混入）" value="minimal" />
              </el-select>
            </el-form-item>
          </el-form>

          <el-alert
            :type="selectedProviderInfo?.configured ? 'success' : 'warning'"
            :closable="false"
            show-icon
            style="font-size: 12px; margin-bottom: 14px"
          >
            {{ engineAlertText }}
          </el-alert>

          <el-button
            type="primary"
            size="large"
            :icon="VideoCamera"
            :loading="generating"
            :disabled="!sbId"
            style="width: 100%"
            @click="generateVideo"
          >
            {{ generating ? `正在生成宣传大片 (${renderProgress}%)…` : `一键生成 ${videoDuration} 秒 AI 商业宣传大片` }}
          </el-button>
        </div>
      </el-col>
    </el-row>

    <!-- 生成历史抽屉（点击右上角「生成历史」查看并切换 Flow 成片） -->
    <el-drawer v-model="historyVisible" title="生成历史（Google Flow 宣传片）" size="440px">
      <div v-for="vt in flowVideoList" :key="vt.id" class="history-card" :class="{ active: vt.storyboardId === sbId }">
        <el-image v-if="vt.cover" :src="vt.cover" class="history-cover" fit="cover" />
        <div style="flex: 1; min-width: 0">
          <div style="font-weight: 600; font-size: 13px; margin-bottom: 4px">{{ vt.productTitle }}</div>
          <div class="muted" style="font-size: 12px; margin-bottom: 8px">Google Flow · 真人原生中文口播</div>
          <div style="display: flex; gap: 10px; align-items: center">
            <el-button link type="primary" size="small" @click="pickHistoryVideo(vt.storyboardId)">在主预览打开</el-button>
            <el-button link type="warning" size="small" @click="openVideoDispatchDialog(vt)">一键下发获客</el-button>
            <a v-if="vt.output" :href="vt.output" target="_blank" style="font-size: 12px; color: var(--brand); text-decoration: none">下载 MP4</a>
          </div>
        </div>
      </div>
      <el-empty v-if="!flowVideoList.length" description="暂无 Flow 成片记录" :image-size="76" />
    </el-drawer>

    <!-- 一键下发到多平台自动获客弹窗 -->
    <AcquisitionDispatchDialog
      v-model="dispatchDialogVisible"
      media-type="video"
      :product-id="dispatchPayload.productId"
      :product-title="dispatchPayload.productTitle"
      :product-price="dispatchPayload.productPrice"
      :title="dispatchPayload.title"
      :caption="dispatchPayload.caption"
      :media-url="dispatchPayload.mediaUrl"
      :cover-url="dispatchPayload.coverUrl"
      @dispatched="videoDispatched = true"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { VideoCamera, VideoPlay, MagicStick, Picture, Upload, Clock } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import AcquisitionDispatchDialog from '@/components/AcquisitionDispatchDialog.vue'
import { api, IS_MOCK, uploadFile } from '@/api/client'
import { adaptProducts, adaptShots } from '@/api/adapters'
import { mockProducts, mockShots } from '@/api/mock'
import type { Product, StoryboardShot } from '@/types'

interface Finding {
  level: 'block' | 'warn'
  where: string
  problem: string
  fix: string
}

interface VideoProviderInfo {
  id: string
  name: string
  model: string
  models?: { id: string; label: string; supportsNativeAudio?: boolean }[]
  configured: boolean
  disabled?: boolean
  supportsReferenceImage: boolean
  supportsNativeAudio?: boolean
  recommendedConcurrency: number
  reason: string
  note: string
}

interface VideoCapability {
  configured: boolean
  provider: string
  model: string
  providers: VideoProviderInfo[]
}

const DEFAULT_PROVIDERS: VideoProviderInfo[] = [
  {
    id: 'google_flow',
    name: 'Google Flow · Omni 1.2 / Veo 3.1（推荐 · 真人原生中文口播）',
    model: 'omni-1.2',
    models: [
      { id: 'omni-1.2', label: 'Google Flow · Omni 1.2 Flash（推荐 · 参考图锁实物 + 真人原生中文口播 · 3-15s）', supportsNativeAudio: true },
      { id: 'veo-lite', label: 'Google Flow · Veo 3.1 Lite（高清质感 + 原生配音 · 4/6/8s）', supportsNativeAudio: true },
    ],
    configured: true,
    supportsReferenceImage: true,
    supportsNativeAudio: true,
    recommendedConcurrency: 1,
    reason: '请确认本机已登录 gflow CLI',
    note: '调用 Google Flow 生成 9:16 竖屏真人实测口播宣传片，参考图保真商品外观',
  },
]

const QUICK_REFINES = [
  '不要真人出镜，改成 Apple/戴森级高级纯产品光影大片 + 局部优雅手部演示',
  '改成 15 秒 3 个电影镜头切换：光影开场 → 真实使用体验 → 材质工艺特写',
  '节奏再紧凑高级一点，重点把商品的核心材质肌理与结构细节拍透',
  '加上真实人物在温暖自然光下使用商品的治愈镜头，画面更有代入感',
]

const route = useRoute()
const router = useRouter()

const sbId = ref<string>(String(route.params.id || ''))
const allProducts = ref<Product[]>([])
const boardTitle = ref('')
const boardProductId = ref('')
const boardRationale = ref('')
const findings = ref<Finding[]>([])

const shots = ref<StoryboardShot[]>([])
const scriptVisual = ref('')
const scriptCamera = ref('中景')
const videoDuration = ref<number>(8)
const videoStyle = ref<string>('')
const flowVideoList = ref<Array<{ id: string; storyboardId: string; productTitle: string; cover: string; output: string }>>([])
const historyVisible = ref(false)

async function openHistoryDrawer() {
  historyVisible.value = true
  if (IS_MOCK) return
  try {
    const list = await api<Record<string, unknown>[]>('/video-tasks')
    flowVideoList.value = (list || [])
      .filter((r) => String(r.status ?? '') === '已完成' && Boolean(r.output) && Boolean(r.storyboardId))
      .map((r) => ({
        id: String(r.id || ''),
        storyboardId: String(r.storyboardId || ''),
        productTitle: String(r.productTitle || ''),
        cover: String(r.cover || ''),
        output: String(r.output || ''),
      }))
  } catch {
    // ignore
  }
}

async function pickHistoryVideo(targetSid: string) {
  historyVisible.value = false
  await switchToFlowStoryboard(targetSid)
}

const customRefImage = ref('')
const cleanRefUrl = ref('')
const refInputRef = ref<HTMLInputElement | null>(null)
const uploadingRef = ref(false)
const cleaningRef = ref(false)

const switchingProduct = ref(false)
const regenerating = ref(false)
const saving = ref(false)
const generating = ref(false)
const renderProgress = ref(0)
const renderNote = ref('')
const videoUrl = ref('')
const videoFallbackTried = ref('')

function onVideoPlayError() {
  const cur = (videoUrl.value || '').trim()
  const match = cur.match(/^https?:\/\/[^/]*aliyuncs\.com\/media\/(.+)$/i)
  if (match && videoFallbackTried.value !== cur) {
    videoFallbackTried.value = cur
    videoUrl.value = `/media/${match[1]}`
  }
}
const publishingVideo = ref(false)
const videoPublished = ref(false)
const videoDispatched = ref(false)
const dispatchDialogVisible = ref(false)
const dispatchPayload = reactive({
  productId: '',
  productTitle: '',
  productPrice: 0,
  title: '',
  caption: '',
  mediaUrl: '',
  coverUrl: '',
})

function openVideoDispatchDialog(historyItem?: { productTitle: string; cover: string; output: string }) {
  if (historyItem) {
    const prod = allProducts.value.find((p) => p.title === historyItem.productTitle) || currentProduct.value
    dispatchPayload.productId = prod?.id || boardProductId.value || ''
    dispatchPayload.productTitle = historyItem.productTitle || boardTitle.value || '精选爆款商品'
    dispatchPayload.productPrice = Number(prod?.price || 0)
    dispatchPayload.title = `实拍实测！${dispatchPayload.productTitle.slice(0, 16)}，质感太惊喜了`
    dispatchPayload.caption = `${dispatchPayload.productTitle}真人实测口播宣传片，源头仓直发支持7天无理由退换！`
    dispatchPayload.mediaUrl = historyItem.output
    dispatchPayload.coverUrl = historyItem.cover || effectiveRefImage.value || ''
  } else {
    dispatchPayload.productId = boardProductId.value || ''
    dispatchPayload.productTitle = currentProduct.value?.title || boardTitle.value || '精选爆款商品'
    dispatchPayload.productPrice = Number(currentProduct.value?.price || 0)
    dispatchPayload.title = `实拍实测！${dispatchPayload.productTitle.slice(0, 16)}，看完直接种草`
    dispatchPayload.caption = (scriptVisual.value || '').trim().slice(0, 220) || `${dispatchPayload.productTitle}真人实测口播宣传片，源头直发性价比拉满！`
    dispatchPayload.mediaUrl = videoUrl.value
    dispatchPayload.coverUrl = cleanRefUrl.value || effectiveRefImage.value || ''
  }
  dispatchDialogVisible.value = true
}

async function publishVideoToMiniProgram() {
  if (!videoUrl.value) return
  publishingVideo.value = true
  try {
    const res = await api<{ message?: string }>('/showcase/publish', {
      method: 'POST',
      body: JSON.stringify({
        mediaType: 'video',
        sourceId: sbId.value || '',
        productId: boardProductId.value || '',
        title: `${(boardTitle.value || '精选爆款').slice(0, 22)} · AI 商业大片`,
        mediaUrl: videoUrl.value,
        coverUrl: cleanRefUrl.value || effectiveRefImage.value || '',
        placements: ['home_feed', 'product_video'],
      }),
    })
    videoPublished.value = true
    ElMessage.success(res.message || '爆款视频已一键同步到微信小程序首页与商品详情页！')
  } catch (e) {
    ElMessage.error('同步小程序失败：' + (e as Error).message)
  } finally {
    publishingVideo.value = false
  }
}

const chatInstruction = ref('')
const chatEditing = ref(false)
const chatReply = ref('')

const capability = ref<VideoCapability | null>(null)
const videoProvider = ref<string>('google_flow')
const videoModel = ref<string>('omni-1.2')
// 默认全程使用 AI 模型原生口播（带口型同步）
const audioMode = ref<'native' | 'tts'>('native')
const settings = ref({ ratio: '9:16', bgm: 'none' })

const currentProduct = computed(() =>
  allProducts.value.find((p) => p.id === boardProductId.value) || null,
)
const effectiveRefImage = computed(
  () => customRefImage.value || cleanRefUrl.value || currentProduct.value?.image || '',
)
const hasScript = computed(() => Boolean(scriptVisual.value.trim()))

const providerOptions = computed<VideoProviderInfo[]>(() =>
  capability.value?.providers?.length ? capability.value.providers : DEFAULT_PROVIDERS,
)
const selectedProviderInfo = computed(() =>
  providerOptions.value.find((p) => p.id === videoProvider.value) || providerOptions.value[0],
)
const selectedModelLabel = computed(() => {
  const m = selectedProviderInfo.value?.models?.find((x) => x.id === videoModel.value)
  return m ? m.id : (videoModel.value || selectedProviderInfo.value?.model || '')
})
const currentModelSupportsNativeAudio = computed(() => {
  const p = selectedProviderInfo.value
  if (!p) return false
  const m = p.models?.find((x) => x.id === videoModel.value)
  if (m && typeof m.supportsNativeAudio === 'boolean') return m.supportsNativeAudio
  return Boolean(p.supportsNativeAudio)
})

const engineAlertText = computed(() => {
  const p = selectedProviderInfo.value
  if (!p?.configured) {
    return p?.reason || '视频引擎尚未就绪，请先确认本机已登录 Google Flow（gflow auth status）。'
  }
  const voiceTip = audioMode.value === 'native'
    ? '真人原生中文口播（音画同步直出）'
    : '外挂中文配音（备用）'
  return `已就绪：${p.name}（${videoModel.value || p.model}）· ${videoDuration.value}s 商业宣传片 · ${voiceTip}。`
})

function onProviderChange(id: string) {
  const p = providerOptions.value.find((item) => item.id === id)
  if (p) {
    videoModel.value = p.model || p.models?.[0]?.id || ''
    if (!currentModelSupportsNativeAudio.value) audioMode.value = 'tts'
    else audioMode.value = 'native'
  }
}

function onModelChange() {
  if (!currentModelSupportsNativeAudio.value) audioMode.value = 'tts'
  else audioMode.value = 'native'
}

function onDurationChange() {
  if (shots.value[0]) {
    shots.value[0].duration = videoDuration.value
  }
}

function syncFieldsFromShots(list: StoryboardShot[], keepDuration = false) {
  shots.value = list
  if (list.length) {
    const first = list[0]
    scriptVisual.value = first.visual || ''
    scriptCamera.value = first.camera || '中景'
    // 绝不被旧版 3s/5s 分镜偷偷降级成 5 秒：只有明确保存为 10s/15s 才同步，默认锁死 15 秒大片
    if (!keepDuration) {
      if (first.duration >= 13) videoDuration.value = 15
      else if (first.duration >= 9) videoDuration.value = 10
      else videoDuration.value = 8
    }
    if (first.image && !first.image.startsWith('data:')) {
      customRefImage.value = first.image
    } else {
      customRefImage.value = ''
    }
  } else {
    scriptVisual.value = ''
    customRefImage.value = ''
    if (!keepDuration) videoDuration.value = 15
  }
}

function buildSavePayload() {
  const existing = shots.value[0]
  return {
    product_title: boardTitle.value,
    ratio: settings.value.ratio,
    voice: 'zh-CN-XiaoxiaoNeural',
    shots: [
      {
        id: existing?.id && !existing.id.startsWith('S') ? existing.id : undefined,
        seq: 1,
        start: 0.0,
        duration: videoDuration.value,
        visual: scriptVisual.value.trim(),
        image: customRefImage.value || '',
        narration: '',
        caption: '',
        camera: scriptCamera.value || '中景',
        transition: '无',
        type: 'ai',
        params: existing?.params || {},
      },
    ],
  }
}

async function persistScript() {
  if (IS_MOCK || !sbId.value) return
  const saved = await api<Record<string, unknown>>(`/storyboards/${sbId.value}`, {
    method: 'PUT',
    body: JSON.stringify(buildSavePayload()),
  })
  syncFieldsFromShots(adaptShots(saved))
}

async function saveScriptOnly() {
  saving.value = true
  try {
    await persistScript()
    ElMessage.success('剧本已保存')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    saving.value = false
  }
}

async function loadCapability() {
  if (IS_MOCK) return
  try {
    const cap = await api<VideoCapability>('/videos/capability')
    capability.value = cap
    const flow = cap.providers?.find((p) => p.id === 'google_flow' && p.configured)
    if (flow) {
      videoProvider.value = 'google_flow'
      const preferred = flow.models?.find((m) => m.id === 'omni-1.2') || flow.models?.[0]
      videoModel.value = preferred?.id || flow.model || 'omni-1.2'
      audioMode.value = 'native'
    } else if (cap.provider) {
      videoProvider.value = cap.provider
      videoModel.value = cap.model || ''
      audioMode.value = currentModelSupportsNativeAudio.value ? 'native' : 'tts'
    }
  } catch {
    // 能力探测失败不阻断页面
  }
}

async function switchToFlowStoryboard(targetSid: string) {
  if (!targetSid || targetSid === sbId.value) return
  await router.replace(`/storyboard/${targetSid}`)
  await loadStoryboardById(targetSid)
}

async function loadStoryboardById(targetId: string) {
  sbId.value = targetId
  videoUrl.value = ''
  videoPublished.value = false
  chatReply.value = ''
  boardRationale.value = ''
  findings.value = []
  try {
    const sb = await api<Record<string, unknown>>(`/storyboards/${targetId}`)
    boardTitle.value = String(sb.product_title || '')
    boardProductId.value = String(sb.product_id || '')
    cleanRefUrl.value = String(sb.cleanRefImage || '')
    if (sb.ratio) settings.value.ratio = String(sb.ratio)
    const adapted = adaptShots(sb)
    syncFieldsFromShots(adapted.length === 1 ? adapted : adapted.slice(0, 1))
  } catch (e) {
    ElMessage.error(`加载视频项目失败：${(e as Error).message}`)
    return
  }
  try {
    const list = await api<Record<string, unknown>[]>('/video-tasks')
    const completed = (list || [])
      .filter((r) => String(r.status ?? '') === '已完成' && Boolean(r.output) && Boolean(r.storyboardId))
      .map((r) => ({
        id: String(r.id || ''),
        storyboardId: String(r.storyboardId || ''),
        productTitle: String(r.productTitle || ''),
        cover: String(r.cover || ''),
        output: String(r.output || ''),
      }))
    flowVideoList.value = completed
    const mine = completed.find((r) => r.storyboardId === targetId)
    if (mine) videoUrl.value = mine.output
  } catch {
    // 成片读取失败不影响编辑
  }
}

async function switchProductStoryboard(productId: string) {
  if (IS_MOCK || !productId) return
  switchingProduct.value = true
  try {
    const sb = await api<{ id: string }>('/storyboards/ensure', {
      method: 'POST',
      body: JSON.stringify({ productId }),
    })
    await router.replace(`/storyboard/${sb.id}`)
    await loadStoryboardById(sb.id)
    ElMessage.success('已切换商品，点「一键生成剧本」即可生成一镜到底宣传脚本')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    switchingProduct.value = false
  }
}

function triggerRefUpload() {
  refInputRef.value?.click()
}

async function onRefFileSelected(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：请连接真实后端上传参考图')
    return
  }
  uploadingRef.value = true
  try {
    const res = await uploadFile('/uploads/image', file) as unknown as { url: string }
    customRefImage.value = res.url
    if (hasScript.value) {
      await persistScript()
    }
    ElMessage.success('参考图已上传，生成宣传片时将以这张图作为首帧')
  } catch (err) {
    ElMessage.error((err as Error).message)
  } finally {
    uploadingRef.value = false
  }
}

async function clearCustomRef() {
  customRefImage.value = ''
  if (hasScript.value) {
    try {
      await persistScript()
    } catch {
      // ignore
    }
  }
  ElMessage.info('已恢复使用默认商品图')
}

async function generateCleanRef() {
  if (IS_MOCK) return
  cleaningRef.value = true
  try {
    const res = await api<{ url: string }>('/posters/clean-reference', {
      method: 'POST',
      timeoutMs: 120_000,
      retries: 0,
      body: JSON.stringify({
        productId: boardProductId.value,
        storyboardId: sbId.value,
        referenceImage: customRefImage.value || '',
        ratio: settings.value.ratio,
      }),
    })
    cleanRefUrl.value = res.url
    customRefImage.value = res.url
    if (hasScript.value) {
      await persistScript()
    }
    ElMessage.success('已洗掉原图促销字并设为当前参考图')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    cleaningRef.value = false
  }
}

async function generateOneShotScript() {
  if (IS_MOCK) {
    syncFieldsFromShots(mockShots.slice(0, 1))
    return
  }
  if (!sbId.value) return
  regenerating.value = true
  boardRationale.value = ''
  chatReply.value = ''
  try {
    const qs = new URLSearchParams({
      mode: 'single',
      duration: String(videoDuration.value),
    })
    if (videoStyle.value) qs.set('style', videoStyle.value)
    const res = await api<Record<string, unknown>>(`/storyboards/${sbId.value}/generate?${qs.toString()}`, {
      method: 'POST',
      timeoutMs: 90_000,
      retries: 0,
    })
    const adapted = adaptShots(res)
    // 保留用户刚上传的自定义参考图
    if (customRefImage.value && adapted[0] && !adapted[0].image) {
      adapted[0].image = customRefImage.value
    }
    syncFieldsFromShots(adapted, true)
    boardRationale.value = String(res.rationale || '')
    const v = (res.validate || {}) as { findings?: Finding[] }
    findings.value = (v.findings || []).filter((f) => !f.problem.includes('没有口播文案'))
    ElMessage.success(`已生成 ${videoDuration.value} 秒一镜到底剧本！不满意可在下方像聊天一样微调`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    regenerating.value = false
  }
}

async function submitChatRefine() {
  if (IS_MOCK || !sbId.value) return
  const inst = chatInstruction.value.trim()
  if (!inst) {
    ElMessage.warning('请先输入你想怎么调整剧本')
    return
  }
  chatEditing.value = true
  chatReply.value = ''
  try {
    await persistScript()
    const targetShot = shots.value[0]
    if (!targetShot) return
    const res = await api<Record<string, unknown>>(
      `/storyboards/${sbId.value}/shots/${targetShot.id}/chat-edit`,
      {
        method: 'POST',
        timeoutMs: 60_000,
        retries: 0,
        body: JSON.stringify({ instruction: inst }),
      },
    )
    syncFieldsFromShots(adaptShots(res))
    chatReply.value = String(res.reply || '已按你的话优化剧本画面与口播')
    chatInstruction.value = ''
    ElMessage.success(chatReply.value)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    chatEditing.value = false
  }
}

async function generateVideo() {
  if (IS_MOCK) {
    ElMessage.success('Mock 模式：请连接真实后端生成宣传片')
    return
  }
  if (!sbId.value) return
  if (!hasScript.value) {
    await generateOneShotScript()
    if (!hasScript.value) return
  }

  try {
    await persistScript()
  } catch (e) {
    ElMessage.error(`保存剧本失败：${(e as Error).message}`)
    return
  }

  try {
    const val = await api<{ passed: boolean; findings: Finding[] }>(`/storyboards/${sbId.value}/validate`, {
      method: 'POST',
    })
    findings.value = (val.findings || []).filter((f) => !f.problem.includes('没有口播文案'))
    if (!val.passed) {
      ElMessage.error('合规门禁拦截：请先修改剧本里的违禁词或价格问题')
      return
    }
  } catch (e) {
    ElMessage.error((e as Error).message)
    return
  }

  generating.value = true
  renderProgress.value = 5
  renderNote.value = `正在提交 Google Flow ${videoDuration.value}s 真人口播宣传片任务…`
  videoUrl.value = ''

  try {
    const qs = new URLSearchParams({
      visual_mode: 'ai',
      video_provider: videoProvider.value,
      use_product_image: 'true',
      bgm: settings.value.bgm,
      reuse_cached: 'false',
      chain_frames: 'false',
      audio_mode: audioMode.value,
    })
    if (videoModel.value) qs.set('video_model', videoModel.value)

    const res = await api<{ taskId: string; blocked?: boolean }>(
      `/storyboards/${sbId.value}/render?${qs.toString()}`,
      { method: 'POST', retries: 0 },
    )
    if (res.blocked) {
      ElMessage.error('合规门禁拦截，未提交出片')
      return
    }

    for (let i = 0; i < 360; i++) {
      await new Promise((r) => setTimeout(r, 2000))
      const t = await api<{ status: string; progress: number; output: string; error: string; note: string }>(
        `/video-tasks/${res.taskId}`,
      )
      renderProgress.value = t.progress || renderProgress.value
      renderNote.value = t.note || renderNote.value
      if (t.status === '已完成') {
        renderProgress.value = 100
        videoUrl.value = t.output
        if (t.error) ElMessage.warning(t.error)
        else ElMessage.success('一镜到底 AI 原生口播宣传片已出片！')
        return
      }
      if (t.status === '失败') {
        throw new Error(t.error || '视频生成失败')
      }
    }
    throw new Error('视频生成超时，请稍后刷新查看')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    generating.value = false
  }
}

onMounted(async () => {
  if (IS_MOCK) {
    allProducts.value = mockProducts
    boardProductId.value = mockProducts[0]?.id || ''
    boardTitle.value = mockProducts[0]?.title || ''
    syncFieldsFromShots(mockShots.slice(0, 1))
    return
  }
  await loadCapability()
  try {
    const pRes = await api<never>('/products?size=200')
    allProducts.value = adaptProducts(pRes)
  } catch {
    allProducts.value = []
  }

  let targetId = String(route.params.id || '').trim()
  if (!targetId) {
    try {
      const boards = await api<Array<{ id: string }>>('/storyboards')
      if (boards?.length) {
        targetId = boards[0].id
      } else if (allProducts.value.length) {
        const ensured = await api<{ id: string }>('/storyboards/ensure', {
          method: 'POST',
          body: JSON.stringify({ productId: allProducts.value[0].id }),
        })
        targetId = ensured.id
      }
    } catch {
      targetId = ''
    }
  }
  if (targetId) {
    await loadStoryboardById(targetId)
  }
})

watch(
  () => route.params.id,
  async (newId) => {
    const nid = String(newId || '').trim()
    if (nid && nid !== sbId.value && !IS_MOCK) {
      await loadStoryboardById(nid)
    }
  },
)
</script>

<style scoped>
.history-card {
  display: flex; gap: 12px; padding: 12px; border-radius: 12px; margin-bottom: 10px;
  border: 1px solid var(--border); background: var(--surface-solid);
  transition: border-color 0.18s ease, transform 0.18s ease;
}
.history-card:hover, .history-card.active { border-color: var(--brand); }
.history-cover { width: 64px; height: 86px; border-radius: 8px; flex: none; }

.preview {
  background: radial-gradient(circle at 20% 10%, rgba(56, 189, 248, 0.18), transparent 46%),
              radial-gradient(circle at 85% 85%, rgba(99, 102, 241, 0.22), transparent 50%),
              linear-gradient(145deg, #0b1224 0%, #111b33 100%);
  border-radius: 16px; padding: 14px 16px 16px;
  border: 1px solid rgba(255, 255, 255, 0.12);
}
.preview-bar { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; gap: 8px; flex-wrap: wrap; }
.preview-title { display: flex; align-items: center; gap: 8px; color: #f1f5f9; font-size: 13.5px; font-weight: 650; }
.dot-ok { width: 8px; height: 8px; border-radius: 50%; background: #34d399; box-shadow: 0 0 8px #34d399; display: inline-block; }
.preview-meta { display: flex; align-items: center; gap: 10px; font-size: 11.5px; color: #cbd5e1; }
.flow-engine-badge {
  padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 600;
  background: rgba(255, 255, 255, 0.1); border: 1px solid rgba(255, 255, 255, 0.16); color: #e2e8f0;
}
.preview-download { color: #93c5fd; text-decoration: none; font-weight: 600; }
.preview-download:hover { text-decoration: underline; }

.preview-stage { display: flex; align-items: center; justify-content: center; padding: 6px 0; }
.phone-frame {
  position: relative; width: 228px; aspect-ratio: 9 / 16;
  border-radius: 18px; overflow: hidden; background: #050814;
  border: 2px solid rgba(255, 255, 255, 0.18);
  box-shadow: 0 18px 40px -12px rgba(0, 0, 0, 0.72), inset 0 1px 0 rgba(255, 255, 255, 0.25);
}
.phone-frame.ratio-16-9 { width: 460px; aspect-ratio: 16 / 9; }
.phone-frame.ratio-1-1 { width: 320px; aspect-ratio: 1 / 1; }
.phone-media { width: 100%; height: 100%; object-fit: cover; display: block; background: #050814; }

.preview-overlay { position: absolute; inset: 0; background: rgba(15, 20, 36, 0.45); color: #fff; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 12px; }
.preview-overlay.subtle { top: auto; inset: auto 0 0 0; padding: 10px 14px; background: linear-gradient(transparent, rgba(15, 20, 36, 0.78)); }

.field-group { margin-bottom: 12px; }
.field-label { display: flex; justify-content: space-between; align-items: center; font-size: 12.5px; font-weight: 600; color: var(--text); margin-bottom: 6px; }
.empty-script { padding: 36px 20px; text-align: center; border: 1px dashed var(--border); border-radius: 10px; background: var(--brand-50); }
.finding-item { margin-top: 6px; font-size: 12px; padding: 6px 10px; border-radius: 6px; background: #fff7ed; border: 1px solid #fed7aa; }

.chat-refine-box {
  padding: 12px 14px; border-radius: 12px;
  background: var(--brand-50);
  border: 1px solid var(--border);
}
.chat-refine-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; font-size: 13px; color: var(--brand); }
.chat-refine-row { display: flex; gap: 8px; align-items: center; }
.chat-refine-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.chat-refine-reply { margin-top: 8px; padding: 6px 10px; border-radius: 6px; background: rgba(16, 185, 129, 0.12); border: 1px solid rgba(16, 185, 129, 0.35); color: #10b981; font-size: 12px; }

.ref-card { display: flex; gap: 12px; padding: 10px; border: 1px solid var(--border); border-radius: 12px; background: var(--brand-50); align-items: flex-start; }
.ref-thumb { width: 76px; height: 96px; border-radius: 8px; object-fit: cover; border: 1px solid var(--border); flex: none; background: var(--surface-solid); }
.ref-empty { display: grid; place-items: center; font-size: 11px; color: var(--muted); }
.ref-info { flex: 1; min-width: 0; }
.flex-between { display: flex; justify-content: space-between; align-items: center; }
</style>
