<template>
  <div class="page-container">
    <el-result
      v-if="notFound"
      icon="warning"
      title="这个分镜不存在"
      :sub-title="`id = ${sbId}。可能是链接里的编号是旧的或不存在的。请从「AI 内容工厂 · 生成结果」点「进入分镜编辑」重新打开。`"
    >
      <template #extra>
        <el-button type="primary" @click="$router.push('/content')">回到 AI 内容工厂</el-button>
      </template>
    </el-result>
    <template v-else>
    <PageHeader :title="`分镜编辑器 · ${boardTitle || task.productTitle}`" subtitle="免费生图 5 张商业海报 → 智能派发各镜头 → 免费 CogVideoX 图生视频或极速海报运镜合成整片">
      <template #actions>
        <el-button :icon="Refresh" :loading="regenerating" @click="regenerate">
          {{ regenerating ? 'AI 生成中…' : 'AI 重新生成分镜' }}
        </el-button>
        <el-button :icon="MagicStick" :loading="filling" @click="fillNarration">
          {{ filling ? 'AI 补全中…' : 'AI 补全话术' }}
        </el-button>
        <el-button @click="validateBoard()" :icon="Refresh">校验门禁</el-button>
        <el-tooltip
          content="分镜海报+运镜：各镜使用派发的免费海报+运镜转场，几秒出片。AI图生视频：把各镜海报作为首帧交给免费 CogVideoX 逐镜生成动态视频。"
          placement="bottom"
        >
          <el-select v-model="visualMode" :disabled="generating" style="width: 196px">
            <el-option label="分镜海报 + 运镜（极速）" value="image" />
            <el-option label="海报 → AI 逐镜视频（免费）" value="ai" />
          </el-select>
        </el-tooltip>
        <span v-if="generating && renderNote" class="render-note">{{ renderNote }}</span>
        <el-button type="primary" :icon="VideoCamera" :loading="generating || filling" @click="generateVideo">
          {{ filling ? 'AI 补全话术中…' : generating ? `生成中 ${renderProgress}%` : '确认并生成视频' }}
        </el-button>
      </template>
    </PageHeader>

    <el-row :gutter="16">
      <el-col :span="15">
        <div class="card">
          <!-- 成片预览 / 单镜 AI 预览 -->
          <div class="preview">
            <div class="preview-bar">
              <div class="preview-tabs">
                <button
                  type="button"
                  class="preview-tab"
                  :class="{ active: previewMode === 'final' }"
                  @click="previewMode = 'final'"
                >
                  整片成片
                  <span v-if="videoUrl" class="dot-ok" />
                </button>
                <button
                  type="button"
                  class="preview-tab"
                  :class="{ active: previewMode === 'shot' }"
                  @click="previewMode = 'shot'"
                >
                  当前镜头 {{ activeIndex + 1 }}
                  <span v-if="currentShot?.params?.aiVideo" class="tab-chip">AI 片段</span>
                </button>
              </div>
              <div class="preview-meta">
                <span v-if="previewMode === 'shot' && currentShot?.params?.aiModel">
                  {{ currentShot.params.aiProvider }} · {{ currentShot.params.aiModel }}
                </span>
                <a
                  v-if="activePreviewVideoUrl"
                  :href="activePreviewVideoUrl"
                  target="_blank"
                  class="preview-download"
                >下载 MP4</a>
              </div>
            </div>

            <div class="preview-inner">
              <video
                v-if="activePreviewVideoUrl"
                :key="activePreviewVideoUrl"
                :src="activePreviewVideoUrl"
                controls
                playsinline
                style="width: 100%; height: 100%; object-fit: contain; background: #000"
              />
              <template v-else>
                <el-image
                  v-if="shots[activeIndex]"
                  :src="shots[activeIndex].image || ''"
                  style="width: 100%; height: 100%; background: #000"
                  fit="contain"
                />
                <div class="preview-overlay" :class="{ subtle: isShotPosterAssigned(shots[activeIndex]) }">
                  <el-icon v-if="!isShotPosterAssigned(shots[activeIndex])" :size="42" color="#fff"><VideoPlay /></el-icon>
                  <div style="font-size: 12px; margin-top: 6px">
                    当前镜头 {{ activeIndex + 1 }} / {{ shots.length }} · {{ shots[activeIndex]?.start }}s – {{ ((shots[activeIndex]?.start ?? 0) + (shots[activeIndex]?.duration ?? 0)).toFixed(1) }}s
                    <span v-if="isShotPosterAssigned(shots[activeIndex])"> · 海报底图已就绪</span>
                  </div>
                  <div v-if="previewMode === 'final' && !videoUrl" style="font-size: 11px; opacity: 0.82; margin-top: 3px">
                    尚未合成整片，可先派发 5 张免费海报再点击右上角「确认并生成视频」
                  </div>
                </div>
              </template>
            </div>
            <div class="subtitle-preview">{{ shots[activeIndex]?.caption || '（暂无字幕）' }}</div>
          </div>

          <!-- AI 生成说明 -->
          <el-alert
            v-if="boardRationale"
            type="success"
            :closable="true"
            show-icon
            style="margin-top: 14px"
            :title="`大模型结构说明：${boardRationale}`"
          />

          <!-- 校验门禁结果 -->
          <div v-if="findings.length" style="margin-top: 14px">
            <el-alert
              :title="`校验门禁：${findings.filter((f) => f.level === 'block').length} 项拦截 · ${findings.filter((f) => f.level === 'warn').length} 项提醒`"
              :type="findings.some((f) => f.level === 'block') ? 'error' : 'warning'"
              :closable="false"
              show-icon
            />
            <div v-for="(f, i) in findings" :key="i" class="finding-item">
              <el-tag size="small" :type="f.level === 'block' ? 'danger' : 'warning'">{{ f.level === 'block' ? '拦截' : '提醒' }}</el-tag>
              <strong style="margin-left: 6px">{{ f.where }}</strong>
              <div style="margin-top: 4px">{{ f.problem }}</div>
              <div class="muted" style="margin-top: 2px">修法：{{ f.fix }}</div>
            </div>
          </div>

          <!-- 时间轴 -->
          <div style="margin-top: 18px">
            <div class="flex-between" style="margin-bottom: 8px">
              <strong style="font-size: 13px">时间轴 · 总时长 {{ totalDuration.toFixed(1) }}s</strong>
              <span class="muted" style="font-size: 12px">点击色块切换镜头，可精确到 0.1 秒 · 已有 {{ cachedAiCount }}/{{ shots.length }} 镜 AI 缓存</span>
            </div>
            <div class="timeline-track">
              <div
                v-for="(shot, index) in shots"
                :key="shot.id"
                class="timeline-block"
                :class="{ active: activeIndex === index }"
                :style="{ left: (shot.start / totalDuration * 100) + '%', width: (shot.duration / totalDuration * 100) + '%', background: colors[index % colors.length] }"
                :title="`镜头 ${shot.seq}：${shot.narration}`"
                @click="selectShot(index)"
              >
                {{ shot.seq }}<span v-if="shot.params?.aiVideo" class="tl-ai-dot" title="已生成 AI 画面" />
              </div>
            </div>
            <div class="timeline-ruler">
              <span v-for="n in Math.ceil(totalDuration / 5) + 1" :key="n">{{ (n - 1) * 5 }}s</span>
            </div>
          </div>

          <!-- 分镜免费海报配图池（生图 → 派发各镜 → 驱动免费视频模型） -->
          <div class="poster-pool-box">
            <div class="flex-between" style="gap: 8px; flex-wrap: wrap; margin-bottom: 10px">
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <strong style="font-size: 13.5px">分镜免费海报配图池</strong>
                <span class="badge" :class="posterAssignedCount >= shots.length && shots.length ? 'badge-success' : 'badge-neutral'">
                  已配海报 {{ posterAssignedCount }}/{{ shots.length }} 镜
                </span>
                <span class="muted" style="font-size: 11.5px">点击任意海报可直接派给当前镜头 {{ activeIndex + 1 }}</span>
              </div>
              <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
                <el-select v-model="posterProvider" size="small" style="width: 210px" :disabled="posterGenerating">
                  <el-option
                    v-for="p in posterProviderOptions"
                    :key="p.id"
                    :label="p.name"
                    :value="p.id"
                    :disabled="Boolean(p.disabled)"
                  />
                </el-select>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :icon="Picture"
                  :loading="posterGenerating"
                  :disabled="generating"
                  @click="generateBoardPosters"
                >
                  {{ posterGenerating ? `生图中 ${posterProgress}%` : `AI 生成 ${Math.max(shots.length || 5, 5)} 张免费海报并派发` }}
                </el-button>
                <el-button
                  v-if="boardPosters.length && shots.length"
                  size="small"
                  plain
                  :loading="posterDispatching"
                  :disabled="posterGenerating || generating"
                  @click="autoDispatchPosters()"
                >
                  一键智能派发到各镜
                </el-button>
              </div>
            </div>

            <div v-if="posterGenerating" style="margin-bottom: 10px">
              <div class="flex-between" style="font-size: 12px; margin-bottom: 4px">
                <span class="muted">{{ posterNote || '正在免费生成分镜海报…' }}</span>
                <span class="muted">{{ posterProgress }}%</span>
              </div>
              <el-progress :percentage="posterProgress" :show-text="false" />
            </div>

            <div v-if="boardPosters.length">
              <div class="poster-strip">
                <div
                  v-for="p in pagedBoardPosters"
                  :key="p.id"
                  class="poster-chip-card"
                  :class="{ selected: currentShot?.image === p.imageUrl || currentShot?.params?.posterId === p.id }"
                  @click="assignPosterToCurrentShot(p)"
                >
                  <div class="poster-chip-img">
                    <img :src="p.imageUrl" :alt="p.title" />
                    <span class="poster-chip-tag">#{{ p.seq }} {{ p.camera }}</span>
                    <span v-if="currentShot?.image === p.imageUrl || currentShot?.params?.posterId === p.id" class="poster-chip-using">
                      本镜使用中
                    </span>
                  </div>
                  <div class="poster-chip-foot">
                    <div class="poster-chip-title" :title="`${p.role} · ${p.title}`">{{ p.role }} · {{ p.title }}</div>
                    <button
                      type="button"
                      class="poster-chip-reroll"
                      :disabled="regeneratingPosterId === p.id || posterGenerating"
                      @click.stop="rerollBoardPoster(p)"
                    >
                      {{ regeneratingPosterId === p.id ? '重画中…' : '重画' }}
                    </button>
                  </div>
                </div>
              </div>
              <TablePager
                v-if="boardPosters.length > boardPosterPageSize"
                v-model:page="boardPosterPage"
                v-model:pageSize="boardPosterPageSize"
                :total="boardPosters.length"
                :page-sizes="[5, 10]"
                compact
                label="张海报"
              />
            </div>
            <div v-else-if="!posterGenerating" class="muted" style="font-size: 12px">
              还没有该商品的免费海报：点右上角「AI 生成免费海报并派发」，用智谱免费 CogView-3-Flash 一次出 5 张差异化海报并自动配给各个镜头。
            </div>
          </div>

          <!-- 当前镜头编辑 -->
          <div v-if="currentShot" style="margin-top: 18px">
            <div class="flex-between" style="margin-bottom: 10px; gap: 8px; flex-wrap: wrap">
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <strong style="font-size: 14px">镜头 {{ currentShot.seq }} · 编辑</strong>
                <span v-if="isShotPosterAssigned(currentShot)" class="badge badge-info">
                  已配海报 · {{ currentShot.params?.posterRole || '专属底图' }}
                </span>
                <span v-if="currentShot.params?.aiVideo" class="badge badge-success">
                  已有 AI 视频 · {{ currentShot.params.aiProvider || 'AI' }}{{ currentShot.params.usedPosterI2V ? ' (海报首帧)' : '' }}
                </span>
              </div>
              <div style="display: flex; gap: 8px; flex-wrap: wrap">
                <el-button
                  size="small"
                  plain
                  :icon="Picture"
                  :loading="shotPosterGeneratingId === currentShot.id"
                  :disabled="generating || posterGenerating"
                  @click="generateCurrentShotPoster"
                >
                  {{ shotPosterGeneratingId === currentShot.id ? '生海报中…' : '为本镜重画海报' }}
                </el-button>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :icon="VideoCamera"
                  :loading="shotGeneratingId === currentShot.id"
                  :disabled="generating"
                  @click="generateCurrentShotAi"
                >
                  {{ shotGeneratingId === currentShot.id ? '生成本镜中…' : currentShot.params?.aiVideo ? '重新生成本镜视频' : '用免费模型生本镜视频' }}
                </el-button>
                <el-button
                  v-if="currentShot.params?.aiVideo"
                  size="small"
                  plain
                  :disabled="generating || shotGeneratingId === currentShot.id"
                  @click="clearCurrentShotAi"
                >清除 AI 片段</el-button>
                <el-button size="small" :icon="Delete" @click="removeShot">删除镜头</el-button>
              </div>
            </div>
            <el-row :gutter="12">
              <el-col :span="6">
                <div class="field-label">起始时间（秒）</div>
                <el-input-number v-model="currentShot.start" :min="0" :step="0.1" :precision="1" style="width: 100%" @change="reflow" />
              </el-col>
              <el-col :span="6">
                <div class="field-label">持续时长（秒）</div>
                <el-input-number v-model="currentShot.duration" :min="0.5" :step="0.1" :precision="1" style="width: 100%" @change="reflow" />
              </el-col>
              <el-col :span="6">
                <div class="field-label">运镜</div>
                <el-select v-model="currentShot.camera" style="width: 100%">
                  <el-option v-for="c in ['特写', '中景', '全景', '俯拍']" :key="c" :label="c" :value="c" />
                </el-select>
              </el-col>
              <el-col :span="6">
                <div class="field-label">转场</div>
                <el-select v-model="currentShot.transition" style="width: 100%">
                  <el-option v-for="t in ['淡入淡出', '推入', '缩放', '无']" :key="t" :label="t" :value="t" />
                </el-select>
              </el-col>
            </el-row>
            <div style="margin-top: 12px">
              <div class="field-label">画面描述（分镜指令 / 视频模型提示词）</div>
              <el-input v-model="currentShot.visual" type="textarea" :rows="2" placeholder="例：商品正面特写，缓慢推进，背景虚化" />
            </div>
            <div style="margin-top: 12px">
              <div class="field-label">口播文案（TTS 输入，逐秒对应）</div>
              <el-input v-model="currentShot.narration" type="textarea" :rows="2" placeholder="这一秒到下一秒要说什么" />
            </div>
            <div style="margin-top: 12px">
              <div class="field-label">屏幕字幕</div>
              <el-input v-model="currentShot.caption" placeholder="画面上显示的文字" />
            </div>
          </div>
        </div>
      </el-col>

      <el-col :span="9">
        <div class="card" style="margin-bottom: 16px">
          <div class="flex-between">
            <div class="card-title" style="margin: 0">分镜脚本</div>
            <el-button size="small" type="primary" plain :icon="Plus" @click="addShot">添加镜头</el-button>
          </div>
          <div class="muted" style="font-size: 12px; margin: 6px 0 12px">共 {{ shots.length }} 个镜头 · 每镜头 = 时间窗 + 画面 + 口播 + 字幕</div>
          <div class="shot-list-scroll">
          <div
            v-for="(shot, index) in shots"
            :key="shot.id"
            class="shot-item"
            :class="{ active: activeIndex === index }"
            @click="selectShot(index)"
          >
            <div class="shot-index" :style="{ background: colors[index % colors.length] }">{{ shot.seq }}</div>
            <img
              v-if="shot.image && !shot.image.startsWith('data:')"
              :src="shot.image"
              alt="镜头底图"
              class="shot-thumb"
            />
            <div style="flex: 1; min-width: 0">
              <div class="shot-head-row">
                <span style="font-size: 12px; font-weight: 600">{{ shot.start }}s – {{ (shot.start + shot.duration).toFixed(1) }}s · {{ shot.camera }}</span>
                <div style="display: flex; gap: 4px">
                  <span v-if="isShotPosterAssigned(shot)" class="badge badge-success" style="height: 18px; font-size: 10.5px">海报</span>
                  <span v-if="shot.params?.aiVideo" class="badge badge-info" style="height: 18px; font-size: 10.5px">AI 视频</span>
                </div>
              </div>
              <div class="muted" style="font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">口播：{{ shot.narration }}</div>
              <div class="muted" style="font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">画面：{{ shot.visual }}</div>
            </div>
          </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head" style="margin-bottom: 12px">
            <div class="card-title">生成与引擎设置</div>
            <span v-if="selectedProviderInfo" class="badge" :class="selectedProviderInfo.configured ? 'badge-success' : 'badge-warn'">
              {{ selectedProviderInfo.configured ? '引擎就绪' : '待配密钥' }}
            </span>
          </div>
          <el-form label-width="104px" size="small">
            <el-form-item label="视频比例">
              <el-select v-model="settings.ratio" style="width: 100%">
                <el-option label="9:16 竖屏（抖音/小红书）" value="9:16" />
                <el-option label="16:9 横屏" value="16:9" />
                <el-option label="1:1 方形" value="1:1" />
              </el-select>
            </el-form-item>
            <el-form-item label="配音音色">
              <el-select v-model="settings.voice" style="width: 100%">
                <el-option label="亲和女声" value="female" />
                <el-option label="专业男声" value="male" />
              </el-select>
            </el-form-item>
            <el-form-item label="背景音乐">
              <el-select v-model="settings.bgm" style="width: 100%">
                <el-option label="轻快电商（自动混音）" value="cheerful" />
                <el-option label="科技感（自动混音）" value="tech" />
                <el-option label="无背景音乐" value="none" />
              </el-select>
            </el-form-item>
            <el-form-item label="视频模型引擎">
              <el-select v-model="videoProvider" style="width: 100%" @change="onProviderChange">
                <el-option
                  v-for="p in providerOptions"
                  :key="p.id"
                  :label="p.disabled ? p.name : `${p.name}（${p.model}）`"
                  :value="p.id"
                  :disabled="Boolean(p.disabled)"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="海报首帧生视频">
              <div style="display: flex; align-items: center; gap: 8px">
                <el-switch v-model="useProductImage" />
                <span class="muted" style="font-size: 11.5px">
                  {{
                    useProductImage
                      ? (posterAssignedCount > 0 ? `已配 ${posterAssignedCount} 镜海报，将作首帧驱动免费 CogVideoX 图生视频` : '开启图生视频（建议先派发免费海报）')
                      : '关闭图生视频（纯文生视频模式）'
                  }}
                </span>
              </div>
            </el-form-item>
            <el-form-item label="复用单镜缓存">
              <div style="display: flex; align-items: center; gap: 8px">
                <el-switch v-model="reuseCached" />
                <span class="muted" style="font-size: 11.5px">整片合成时直接复用已生成的单镜 AI 片段</span>
              </div>
            </el-form-item>
          </el-form>

          <el-alert
            :type="engineAlertType"
            :closable="false"
            show-icon
            style="font-size: 12px"
          >
            {{ engineAlertText }}
          </el-alert>
        </div>
      </el-col>
    </el-row>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Plus, Delete, Refresh, VideoCamera, VideoPlay, MagicStick, Picture } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK } from '@/api/client'
import { adaptShots, adaptVideoTasks } from '@/api/adapters'
import { mockShots, mockVideoTasks } from '@/api/mock'
import type { PosterAsset, PosterCapability, PosterProviderInfo, StoryboardShot, StoryboardShotParams, VideoTask } from '@/types'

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
  configured: boolean
  disabled?: boolean
  supportsReferenceImage: boolean
  recommendedConcurrency: number
  reason: string
  note: string
}

interface VideoCapability {
  configured: boolean
  provider: string
  model: string
  providers: VideoProviderInfo[]
  proxyConfigured: boolean
  concurrency: number
  reason: string
}

const DEFAULT_PROVIDERS: VideoProviderInfo[] = [
  {
    id: 'google',
    name: 'Google Gemini Omni',
    model: 'gemini-omni-1.2-flash',
    configured: false,
    supportsReferenceImage: true,
    recommendedConcurrency: 2,
    reason: '请在 server/.env 配置 GEMINI_API_KEY',
    note: '谷歌官方 Interactions API，支持 9:16 竖屏与商品参考图',
  },
  {
    id: 'google_veo',
    name: 'Google Veo 3.1 (兼容网关)',
    model: 'veo-3.1-fast-generate-001',
    configured: false,
    supportsReferenceImage: true,
    recommendedConcurrency: 2,
    reason: '请在 server/.env 配置 GEMINI_API_KEY',
    note: 'Veo 3.1 predictLongRunning 协议',
  },
  {
    id: 'zhipu',
    name: '智谱 CogVideoX（兜底）',
    model: 'cogvideox-flash',
    configured: false,
    supportsReferenceImage: false,
    recommendedConcurrency: 1,
    reason: '请在 server/.env 配置 VIDEO_MODEL 与 VIDEO_API_KEY',
    note: '国内直连兜底通道',
  },
]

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

const route = useRoute()
const sbId = String(route.params.id || 'sb-demo01')
const findings = ref<Finding[]>([])
const generating = ref(false)
const shotGeneratingId = ref('')
const shotPosterGeneratingId = ref('')
// 画面来源：image = 分镜海报 + 运镜（极速免费）；ai = 分镜海报首帧 → 免费 CogVideoX 图生视频
const visualMode = ref<'image' | 'ai'>('image')
const videoProvider = ref<string>('zhipu')
const useProductImage = ref<boolean>(true)
const reuseCached = ref<boolean>(true)
const capability = ref<VideoCapability | null>(null)
const posterCap = ref<PosterCapability | null>(null)
const posterProvider = ref<string>('zhipu')
const boardPosters = ref<PosterAsset[]>([])
const boardPosterPage = ref(1)
const boardPosterPageSize = ref(5)
const boardProductId = ref('')
const posterGenerating = ref(false)
const posterDispatching = ref(false)
const posterProgress = ref(0)
const posterNote = ref('')
const regeneratingPosterId = ref('')
const filling = ref(false)
const renderProgress = ref(0)
const renderNote = ref('')
const videoUrl = ref('')
const previewMode = ref<'final' | 'shot'>('final')

const colors = ['#2f6bff', '#5b8cff', '#7a5af8', '#12b76a', '#f79009', '#f04438']
const shots = ref<StoryboardShot[]>([])
const activeIndex = ref(0)
const task = ref<VideoTask>(mockVideoTasks[0])
const settings = ref({ ratio: '9:16', voice: 'female', bgm: 'cheerful', productLayer: true })
const boardTitle = ref('')
const boardRationale = ref('')
const regenerating = ref(false)
const notFound = ref(false)

function isShotPosterAssigned(shot?: StoryboardShot | null): boolean {
  if (!shot) return false
  return Boolean(shot.params?.posterId || (shot.image || '').startsWith('/uploads/poster-'))
}

const providerOptions = computed(() => capability.value?.providers?.length ? capability.value.providers : DEFAULT_PROVIDERS)
const posterProviderOptions = computed(() => posterCap.value?.providers?.length ? posterCap.value.providers : DEFAULT_POSTER_PROVIDERS)
const selectedProviderInfo = computed(() =>
  providerOptions.value.find((p) => p.id === videoProvider.value) ?? providerOptions.value[0],
)
const currentShot = computed(() => shots.value[activeIndex.value])
const totalDuration = computed(() => shots.value.reduce((sum, s) => sum + s.duration, 0.1))
const cachedAiCount = computed(() => shots.value.filter((s) => Boolean(s.params?.aiVideo)).length)
const posterAssignedCount = computed(() => shots.value.filter((s) => isShotPosterAssigned(s)).length)
const pagedBoardPosters = computed(() => {
  const start = (boardPosterPage.value - 1) * boardPosterPageSize.value
  return boardPosters.value.slice(start, start + boardPosterPageSize.value)
})

const activePreviewVideoUrl = computed(() => {
  if (previewMode.value === 'shot') {
    return currentShot.value?.params?.aiVideo || ''
  }
  return videoUrl.value || ''
})

const engineAlertType = computed<'info' | 'success' | 'warning'>(() => {
  if (visualMode.value === 'image') return 'info'
  return selectedProviderInfo.value?.configured ? 'success' : 'warning'
})

const engineAlertText = computed(() => {
  const p = selectedProviderInfo.value
  if (visualMode.value === 'image') {
    const bgmTip = settings.value.bgm !== 'none' ? '，并自动混入柔和背景音乐' : ''
    const posterTip = posterAssignedCount.value
      ? `（已配 ${posterAssignedCount.value}/${shots.value.length} 镜免费海报）`
      : '（建议先点「AI 生成免费海报并派发」让每镜各具不同画面）'
    return `当前为「分镜海报 + 运镜 + 配音 + 字幕」极速免费模式${posterTip}${bgmTip}。切到顶部「海报 → AI 逐镜视频」可把各镜海报作为首帧交给 ${p?.name || '免费 CogVideoX'} 生成动态视频。`
  }
  if (!p?.configured) {
    return p?.reason || '当前所选视频引擎尚未配置密钥，请在 server/.env 填写后重启后端。'
  }
  const conc = p.recommendedConcurrency > 1 ? `支持 ${p.recommendedConcurrency} 路并发加速` : '单路串行稳出（免费版防并发限流）'
  const refTip = useProductImage.value
    ? (posterAssignedCount.value ? `以 ${posterAssignedCount.value} 镜免费海报作首帧图生视频` : '已开启首帧参考图模式')
    : '纯文生视频模式'
  return `已就绪：${p.name}（${p.model}）· ${conc} · ${refTip}。单镜生成后自动缓存，后续改文案重合成秒复用。`
})

function onProviderChange(id: string) {
  const p = providerOptions.value.find((item) => item.id === id)
  if (p) {
    useProductImage.value = posterAssignedCount.value > 0 || p.supportsReferenceImage
  }
}

function selectShot(index: number) {
  activeIndex.value = index
  if (shots.value[index]?.params?.aiVideo || !videoUrl.value) {
    previewMode.value = 'shot'
  }
}

async function loadCapability() {
  if (IS_MOCK) return
  try {
    const cap = await api<VideoCapability>('/videos/capability')
    capability.value = cap
    if (cap.provider) {
      videoProvider.value = cap.provider
    }
    const current = cap.providers?.find((p) => p.id === videoProvider.value)
    if (current) {
      useProductImage.value = posterAssignedCount.value > 0 || current.supportsReferenceImage
    }
  } catch {
    // 能力探测失败不影响分镜编辑主流程
  }
  try {
    const pCap = await api<PosterCapability>('/posters/capability')
    posterCap.value = pCap
    if (pCap.provider) posterProvider.value = pCap.provider
  } catch {
    // 海报能力探测失败不影响主流程
  }
}

async function loadBoardPosters() {
  if (IS_MOCK) return
  try {
    const qs = new URLSearchParams({ storyboard_id: sbId, limit: '24' })
    if (boardProductId.value) qs.set('product_id', boardProductId.value)
    const list = await api<PosterAsset[]>(`/posters?${qs.toString()}`)
    boardPosters.value = list || []
  } catch {
    boardPosters.value = []
  }
}

onMounted(async () => {
  if (IS_MOCK) {
    shots.value = mockShots.map((s) => ({ ...s }))
    return
  }
  await loadCapability()
  try {
    const sb = await api<Record<string, unknown>>(`/storyboards/${sbId}`)
    boardTitle.value = String(sb.product_title || '')
    boardProductId.value = String(sb.product_id || '')
    if (sb.ratio) settings.value.ratio = String(sb.ratio)
    if (sb.voice) settings.value.voice = String(sb.voice).includes('Yunxi') ? 'male' : 'female'
    shots.value = adaptShots(sb)
    if (posterAssignedCount.value > 0) {
      useProductImage.value = true
    }
  } catch (e) {
    notFound.value = true
    ElMessage.error(`分镜 ${sbId} 不存在：${(e as Error).message}`)
    return
  }
  await loadBoardPosters()
  const t = await api<Record<string, unknown>[]>(`/video-tasks`)
  if (t?.length) task.value = adaptVideoTasks(t)[0]
  const mine = (t || []).find(
    (r) => String(r.storyboardId ?? '') === sbId && String(r.status ?? '') === '已完成' && r.output,
  )
  if (mine) {
    videoUrl.value = String(mine.output)
    previewMode.value = 'final'
  }
})

function reflow() {
  let cursor = 0
  shots.value.forEach((shot) => { shot.start = Number(cursor.toFixed(1)); cursor += shot.duration })
}

function payload() {
  return {
    product_title: boardTitle.value,
    ratio: settings.value.ratio,
    voice: settings.value.voice === 'female' ? 'zh-CN-XiaoxiaoNeural' : 'zh-CN-YunxiNeural',
    shots: shots.value.map((s, i) => ({
      id: s.id.startsWith('S') && s.id.length > 12 ? undefined : s.id,
      seq: i + 1,
      start: s.start,
      duration: s.duration,
      visual: s.visual,
      image: (s.image || '').startsWith('data:') ? '' : s.image,
      narration: s.narration,
      caption: s.caption,
      camera: s.camera,
      transition: s.transition,
      type: s.params?.aiVideo ? 'ai' : 'image',
      params: s.params || {},
    })),
  }
}

async function syncSaveAndRefreshIds() {
  const saved = await api<Record<string, unknown>>(`/storyboards/${sbId}`, {
    method: 'PUT',
    body: JSON.stringify(payload()),
  })
  const curIdx = activeIndex.value
  shots.value = adaptShots(saved)
  activeIndex.value = Math.min(curIdx, Math.max(shots.value.length - 1, 0))
}

async function generateBoardPosters() {
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：请连接真实后端免费生成海报')
    return
  }
  posterGenerating.value = true
  posterProgress.value = 5
  posterNote.value = '正在保存分镜并提交免费海报生成任务…'
  try {
    if (shots.value.length) {
      await syncSaveAndRefreshIds()
    }
    const wantCount = Math.min(Math.max(shots.value.length || 5, 5), 6)
    const { taskId } = await api<{ taskId: string }>('/posters/generate', {
      method: 'POST',
      retries: 0,
      body: JSON.stringify({
        productId: boardProductId.value,
        storyboardId: sbId,
        count: wantCount,
        ratio: settings.value.ratio,
        provider: posterProvider.value,
        autoDispatch: shots.value.length > 0,
      }),
    })
    for (let i = 0; i < 150; i++) {
      await new Promise((r) => setTimeout(r, 2000))
      const t = await api<{
        status: string
        progress: number
        note: string
        error: string
        posters: PosterAsset[]
        dispatched?: { matched?: number }
      }>(`/posters/tasks/${taskId}`)
      posterProgress.value = t.progress || posterProgress.value
      posterNote.value = t.note || posterNote.value
      if (t.posters?.length) {
        boardPosters.value = t.posters
      }
      if (t.status === '已完成') {
        posterProgress.value = 100
        await loadBoardPosters()
        const sb = await api<Record<string, unknown>>(`/storyboards/${sbId}`)
        shots.value = adaptShots(sb)
        if (posterAssignedCount.value > 0) {
          useProductImage.value = true
        }
        previewMode.value = 'shot'
        if (t.error) ElMessage.warning(t.error)
        else ElMessage.success(t.note || '免费海报已生成并派发到各镜头')
        return
      }
      if (t.status === '失败') {
        throw new Error(t.error || '免费海报生成失败')
      }
    }
    throw new Error('生成超时，请刷新查看已落盘的海报')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    posterGenerating.value = false
  }
}

async function autoDispatchPosters(batchId = '') {
  if (IS_MOCK || !shots.value.length) return
  posterDispatching.value = true
  try {
    await syncSaveAndRefreshIds()
    const useBatch = batchId || boardPosters.value[0]?.batchId || ''
    const res = await api<Record<string, unknown>>(`/storyboards/${sbId}/dispatch-posters`, {
      method: 'POST',
      body: JSON.stringify({
        batchId: useBatch,
        resetAiVideo: true,
      }),
    })
    shots.value = adaptShots(res)
    const disp = (res.dispatched || {}) as { matched?: number }
    useProductImage.value = true
    previewMode.value = 'shot'
    ElMessage.success(`已智能派发免费海报到 ${disp.matched ?? shots.value.length} 个分镜镜头，可直接用免费模型生成视频`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    posterDispatching.value = false
  }
}

async function assignPosterToCurrentShot(p: PosterAsset) {
  const shot = currentShot.value
  if (!shot) return
  if (IS_MOCK) {
    shot.image = p.imageUrl
    return
  }
  try {
    await syncSaveAndRefreshIds()
    const freshShot = shots.value[activeIndex.value]
    if (!freshShot) return
    const res = await api<Record<string, unknown>>(`/storyboards/${sbId}/dispatch-posters`, {
      method: 'POST',
      body: JSON.stringify({
        mapping: { [freshShot.id]: p.id },
        resetAiVideo: true,
      }),
    })
    shots.value = adaptShots(res)
    useProductImage.value = true
    previewMode.value = 'shot'
    ElMessage.success(`已将海报「#${p.seq} ${p.role}」派给镜头 ${freshShot.seq}`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function rerollBoardPoster(p: PosterAsset) {
  if (IS_MOCK) return
  regeneratingPosterId.value = p.id
  try {
    const res = await api<{ poster: PosterAsset; syncedShots: number }>(`/posters/${p.id}/regenerate`, {
      method: 'POST',
      timeoutMs: 90_000,
      retries: 0,
      body: JSON.stringify({
        ratio: settings.value.ratio,
        provider: posterProvider.value,
        syncShots: true,
      }),
    })
    const idx = boardPosters.value.findIndex((item) => item.id === p.id)
    if (idx >= 0) boardPosters.value[idx] = res.poster
    if (res.syncedShots > 0) {
      const sb = await api<Record<string, unknown>>(`/storyboards/${sbId}`)
      shots.value = adaptShots(sb)
    }
    ElMessage.success(`海报 #${p.seq} 已重新免费生成${res.syncedShots ? `并同步 ${res.syncedShots} 个镜头` : ''}`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    regeneratingPosterId.value = ''
  }
}

async function generateCurrentShotPoster() {
  const shot = currentShot.value
  if (!shot) return
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：请连接真实后端免费生图')
    return
  }
  shotPosterGeneratingId.value = shot.id
  try {
    await syncSaveAndRefreshIds()
    const freshShot = shots.value[activeIndex.value]
    if (!freshShot) return
    shotPosterGeneratingId.value = freshShot.id
    const res = await api<{
      imageUrl: string
      params: StoryboardShotParams
      poster: PosterAsset
    }>(`/storyboards/${sbId}/shots/${freshShot.id}/generate-poster`, {
      method: 'POST',
      timeoutMs: 90_000,
      retries: 0,
      body: JSON.stringify({
        ratio: settings.value.ratio,
        provider: posterProvider.value,
        resetAiVideo: true,
      }),
    })
    freshShot.image = res.imageUrl
    freshShot.params = { ...(freshShot.params || {}), ...res.params }
    useProductImage.value = true
    previewMode.value = 'shot'
    await loadBoardPosters()
    ElMessage.success(`镜头 ${freshShot.seq} 已免费生成专属海报（${res.poster.provider}/${res.poster.model}）`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    shotPosterGeneratingId.value = ''
  }
}

async function generateCurrentShotAi() {
  const shot = currentShot.value
  if (!shot) return
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：切到真实后端后调用视频模型')
    return
  }
  shotGeneratingId.value = shot.id
  try {
    await syncSaveAndRefreshIds()
    const freshShot = shots.value[activeIndex.value]
    if (!freshShot) return
    shotGeneratingId.value = freshShot.id
    const qs = new URLSearchParams({
      provider: videoProvider.value,
      use_product_image: useProductImage.value ? 'true' : 'false',
    })
    const res = await api<{
      videoUrl: string
      provider: string
      model: string
      usedReferenceImage: boolean
      usedPosterI2V?: boolean
      params: StoryboardShotParams
    }>(`/storyboards/${sbId}/shots/${freshShot.id}/generate-video?${qs.toString()}`, {
      method: 'POST',
      timeoutMs: 360_000,
      retries: 0,
    })
    freshShot.params = { ...(freshShot.params || {}), ...res.params }
    previewMode.value = 'shot'
    visualMode.value = 'ai'
    const modeSuffix = res.usedPosterI2V ? '（已用分镜海报首帧图生视频）' : res.usedReferenceImage ? '（已参考商品图）' : ''
    ElMessage.success(`镜头 ${freshShot.seq} 已由 ${res.provider}/${res.model} 生成${modeSuffix}`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    shotGeneratingId.value = ''
  }
}

async function clearCurrentShotAi() {
  const shot = currentShot.value
  if (!shot) return
  if (IS_MOCK) {
    if (shot.params) delete shot.params.aiVideo
    return
  }
  try {
    const res = await api<{ params: StoryboardShotParams }>(
      `/storyboards/${sbId}/shots/${shot.id}/ai-video`,
      { method: 'DELETE' },
    )
    shot.params = res.params || {}
    ElMessage.success(`已清除镜头 ${shot.seq} 的 AI 视频缓存`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function validateBoard(silent = false) {
  if (IS_MOCK) {
    if (!silent) ElMessage.success('校验通过（Mock）')
    return true
  }
  try {
    await syncSaveAndRefreshIds()
    const res = await api<{ passed: boolean; findings: Finding[] }>(`/storyboards/${sbId}/validate`, { method: 'POST' })
    findings.value = res.findings
    if (!silent) {
      if (res.passed) ElMessage.success('校验通过，可以出片')
      else ElMessage.error(`校验拦截 ${res.findings.filter((f) => f.level === 'block').length} 项`)
    }
    return res.passed
  } catch (e) {
    ElMessage.error((e as Error).message)
    return false
  }
}

async function generateVideo() {
  if (IS_MOCK) return ElMessage.success('已提交视频生成任务（Mock）')

  try {
    await syncSaveAndRefreshIds()
  } catch (e) {
    ElMessage.error(`保存失败：${(e as Error).message}`)
    return
  }

  const blank = shots.value.filter((s) => !(s.narration || '').trim()).length
  if (blank > 0) {
    filling.value = true
    try {
      const res = await api<Record<string, unknown>>(`/storyboards/${sbId}/fill-narration`, {
        method: 'POST',
        timeoutMs: 90_000,
        retries: 0,
      })
      shots.value = adaptShots(res)
      const v = (res.validate || {}) as { findings?: Finding[] }
      findings.value = v.findings || []
      const filled = Number(res.filled ?? 0)
      if (filled > 0) ElMessage.success(`已为 ${filled} 个镜头自动补全话术与配音`)
      else ElMessage.warning('AI 没有补出可用话术，这些镜头出片时没有配音')
    } catch (e) {
      ElMessage.error(`补全话术失败：${(e as Error).message}`)
      return
    } finally {
      filling.value = false
    }
  }

  const passed = await validateBoard(true)
  if (!passed) {
    ElMessage.error('校验门禁未通过，请先修正下方问题')
    return
  }

  generating.value = true
  renderProgress.value = 0
  renderNote.value = ''
  videoUrl.value = ''
  try {
    const qs = new URLSearchParams({
      visual_mode: visualMode.value,
      video_provider: videoProvider.value,
      use_product_image: useProductImage.value ? 'true' : 'false',
      bgm: settings.value.bgm,
      reuse_cached: reuseCached.value ? 'true' : 'false',
    })
    const res = await api<{ taskId: string; blocked?: boolean }>(
      `/storyboards/${sbId}/render?${qs.toString()}`,
      { method: 'POST', retries: 0 },
    )
    if (res.blocked) {
      ElMessage.error('校验门禁拦截，未提交出片')
      return
    }
    const taskId = res.taskId
    const maxTries = visualMode.value === 'ai' ? 420 : 90

    for (let i = 0; i < maxTries; i++) {
      await new Promise((r) => setTimeout(r, 2000))
      const t = await api<{ status: string; progress: number; output: string; error: string; note: string }>(`/video-tasks/${taskId}`)
      renderProgress.value = t.progress
      renderNote.value = t.note || ''
      if (t.status === '已完成') {
        videoUrl.value = t.output
        previewMode.value = 'final'
        if (t.error) ElMessage.warning(t.error)
        else ElMessage.success(t.note || '视频已生成')
        // 刷新分镜以同步后端自动缓存的单镜 AI 视频
        const sb = await api<Record<string, unknown>>(`/storyboards/${sbId}`)
        shots.value = adaptShots(sb)
        const list = await api<Record<string, unknown>[]>(`/video-tasks`)
        if (list?.length) task.value = adaptVideoTasks(list)[0]
        return
      }
      if (t.status === '失败') throw new Error(t.error || '渲染失败')
    }
    throw new Error('渲染超时，请稍后在内容工厂历史查看')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    generating.value = false
  }
}

function addShot() {
  const last = shots.value[shots.value.length - 1]
  shots.value.push({
    id: `S${Date.now()}`, seq: shots.value.length + 1,
    start: last ? Number((last.start + last.duration).toFixed(1)) : 0,
    duration: 4, visual: '', narration: '', caption: '',
    transition: '淡入淡出', camera: '中景', params: {},
  })
  activeIndex.value = shots.value.length - 1
  ElMessage.success('已添加镜头')
}

function removeShot() {
  if (shots.value.length <= 1) return ElMessage.warning('至少保留一个镜头')
  shots.value.splice(activeIndex.value, 1)
  shots.value.forEach((s, i) => { s.seq = i + 1 })
  activeIndex.value = Math.max(0, activeIndex.value - 1)
  reflow()
}

async function fillNarration() {
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：切到真实后端后由大模型补全')
    return
  }
  const blank = shots.value.filter((s) => !(s.narration || '').trim()).length
  if (!blank && shots.value.every((s) => (s.caption || '').trim() && (s.visual || '').trim())) {
    ElMessage.info('所有镜头的文案都完整，无需补全')
    return
  }
  filling.value = true
  try {
    await syncSaveAndRefreshIds()
    const res = await api<Record<string, unknown>>(`/storyboards/${sbId}/fill-narration`, { method: 'POST' })
    shots.value = adaptShots(res)
    const v = (res.validate || {}) as { findings?: Finding[] }
    findings.value = v.findings || []
    boardRationale.value = String(res.rationale || '')
    const filled = Number(res.filled ?? 0)
    if (filled > 0) ElMessage.success(`已补全 ${filled} 个镜头的文案，你已填的内容未被改动`)
    else ElMessage.warning(String(res.message || '没有需要补全的内容'))
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    filling.value = false
  }
}

async function regenerate() {
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：切到真实后端后由大模型生成分镜')
    return
  }
  if (shots.value.length && !window.confirm('将用大模型重写全部镜头，当前编辑会被覆盖。继续？')) return
  regenerating.value = true
  boardRationale.value = ''
  try {
    const res = await api<Record<string, unknown>>(`/storyboards/${sbId}/generate`, {
      method: 'POST',
      timeoutMs: 90_000,
      retries: 0,
    })
    shots.value = adaptShots(res)
    activeIndex.value = 0
    boardRationale.value = String(res.rationale || '')
    const v = (res.validate || {}) as { passed?: boolean; findings?: Finding[] }
    findings.value = v.findings || []
    if (v.passed) ElMessage.success(`已生成 ${shots.value.length} 镜，通过门禁`)
    else ElMessage.warning(`已生成 ${shots.value.length} 镜，门禁仍有 ${findings.value.filter((f) => f.level === 'block').length} 项待修`)

    // 若从内容工厂带入了一批免费海报，生成分镜后自动派发到新镜头
    const queryBatch = String(route.query.batch || '')
    if (queryBatch || boardPosters.value.length >= shots.value.length) {
      await autoDispatchPosters(queryBatch)
    }
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    regenerating.value = false
  }
}
</script>

<style scoped>
.render-note { font-size: 12px; color: var(--muted); max-width: 340px; line-height: 1.4; }
.preview { background: #0f1424; border-radius: var(--radius-sm); padding: 12px 14px 14px; }
.preview-bar { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
.preview-tabs { display: inline-flex; background: rgba(255, 255, 255, 0.08); padding: 3px; border-radius: 8px; gap: 2px; }
.preview-tab {
  border: none; background: transparent; color: rgba(255, 255, 255, 0.72);
  font-size: 12px; padding: 5px 10px; border-radius: 6px; cursor: pointer;
  display: inline-flex; align-items: center; gap: 6px; transition: all 0.15s ease;
}
.preview-tab.active { background: rgba(255, 255, 255, 0.16); color: #fff; font-weight: 600; }
.dot-ok { width: 6px; height: 6px; border-radius: 50%; background: var(--success); }
.tab-chip { font-size: 10px; padding: 1px 5px; border-radius: 4px; background: var(--brand); color: #fff; }
.preview-meta { display: flex; align-items: center; gap: 10px; font-size: 11.5px; color: rgba(255, 255, 255, 0.65); }
.preview-download { color: #9bb8ff; text-decoration: none; font-size: 12px; }
.preview-download:hover { text-decoration: underline; }
.preview-inner { position: relative; width: 100%; aspect-ratio: 16 / 9; max-height: 340px; border-radius: 8px; overflow: hidden; background: #000; }
.preview-overlay { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; background: rgba(0,0,0,0.38); color: #fff; pointer-events: none; }
.preview-overlay.subtle { inset: auto 0 0 0; padding: 10px 12px; background: linear-gradient(transparent, rgba(0,0,0,0.72)); }
.subtitle-preview { text-align: center; color: #fff; font-size: 15px; font-weight: 600; margin-top: 12px; min-height: 22px; }
.finding-item { border: 1px solid #f7d4d2; background: #fffaf9; border-radius: 8px; padding: 8px 10px; margin-top: 8px; font-size: 12px; }
.timeline-ruler { display: flex; justify-content: space-between; font-size: 11px; color: var(--muted); margin-top: 6px; }
.tl-ai-dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: #fff; margin-left: 4px; vertical-align: middle; box-shadow: 0 0 0 2px rgba(0, 0, 0, 0.25); }
.field-label { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
.shot-list-scroll { max-height: 460px; overflow-y: auto; padding-right: 4px; }
.shot-item { display: flex; gap: 10px; align-items: center; border: 1px solid var(--border); border-radius: 10px; padding: 9px 10px; margin-bottom: 8px; cursor: pointer; transition: border-color 0.15s ease, background 0.15s ease; }
.shot-item:hover { border-color: var(--border-strong); background: #fafbff; }
.shot-item.active { border-color: var(--brand); background: var(--brand-50); }
.shot-head-row { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.shot-index { width: 26px; height: 26px; border-radius: 7px; color: #fff; display: grid; place-items: center; font-weight: 700; font-size: 12px; flex-shrink: 0; }
.shot-thumb { width: 34px; height: 48px; object-fit: cover; border-radius: 6px; border: 1px solid var(--border); flex-shrink: 0; background: #0f1424; }
.poster-pool-box { margin-top: 16px; border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; background: #fafbff; }
.poster-strip { display: grid; grid-template-columns: repeat(auto-fill, minmax(112px, 1fr)); gap: 10px; }
.poster-chip-card { border: 2px solid var(--border); border-radius: 9px; overflow: hidden; background: #fff; cursor: pointer; transition: border-color 0.15s ease, transform 0.15s ease; }
.poster-chip-card:hover { border-color: #9bb8ff; transform: translateY(-1px); }
.poster-chip-card.selected { border-color: var(--brand); box-shadow: 0 0 0 2px var(--brand-50); }
.poster-chip-img { position: relative; aspect-ratio: 9 / 13; background: #0f1424; overflow: hidden; }
.poster-chip-img img { width: 100%; height: 100%; object-fit: cover; display: block; }
.poster-chip-tag { position: absolute; left: 5px; top: 5px; font-size: 10px; padding: 1px 5px; border-radius: 4px; background: rgba(15, 20, 36, 0.72); color: #fff; }
.poster-chip-using { position: absolute; left: 0; right: 0; bottom: 0; text-align: center; font-size: 10px; padding: 2px 4px; background: rgba(47, 107, 255, 0.9); color: #fff; font-weight: 600; }
.poster-chip-foot { padding: 5px 7px; display: flex; align-items: center; justify-content: space-between; gap: 4px; }
.poster-chip-title { font-size: 11px; color: var(--text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.poster-chip-reroll { border: none; background: var(--brand-50); color: var(--brand); font-size: 10.5px; padding: 2px 6px; border-radius: 4px; cursor: pointer; flex-shrink: 0; }
.poster-chip-reroll:hover { background: var(--brand-100); }
.poster-chip-reroll:disabled { opacity: 0.55; cursor: not-allowed; }
.flex-between { display: flex; justify-content: space-between; align-items: center; }
</style>
