<template>
  <el-dialog
    :model-value="modelValue"
    :title="mediaType === 'video' ? '一键下发视频到多平台自动获客' : mediaType === 'poster' ? '一键下发海报到多平台自动获客' : '一键下发图文到多平台自动获客'"
    width="650px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <!-- 顶部素材预览条 -->
    <div class="dispatch-preview">
      <div class="dispatch-thumb">
        <video
          v-if="mediaType === 'video' && form.mediaUrl"
          :src="form.mediaUrl"
          :poster="form.coverUrl || undefined"
          muted
          playsinline
          preload="metadata"
        />
        <img v-else-if="form.coverUrl || form.mediaUrl" :src="form.coverUrl || form.mediaUrl" alt="preview" />
        <div v-else class="dispatch-thumb-empty">图文</div>
        <span class="dispatch-pill">{{ mediaType === 'video' ? '▶ 短视频' : mediaType === 'poster' ? '商业海报' : '种草图文' }}</span>
      </div>
      <div class="dispatch-meta">
        <div class="dispatch-prod">{{ form.productTitle || '精选爆款商品' }}</div>
        <div class="dispatch-sub">
          设置目标平台与发布策略后，素材将直接写入「多平台自动获客中心」发布队列，并自动开启评论区高意向捕获与转化归因。
        </div>
      </div>
    </div>

    <el-form label-position="top" size="default" style="margin-top: 14px">
      <el-form-item label="选择目标发布平台（支持多平台同步下发）">
        <el-checkbox-group v-model="form.platforms">
          <el-checkbox value="douyin">抖音</el-checkbox>
          <el-checkbox value="xiaohongshu">小红书</el-checkbox>
          <el-checkbox value="video_account">微信视频号</el-checkbox>
          <el-checkbox value="kuaishou">快手</el-checkbox>
          <el-checkbox value="wechat_private">微信私域</el-checkbox>
        </el-checkbox-group>
      </el-form-item>

      <el-row :gutter="14">
        <el-col :span="12">
          <el-form-item label="下发与发布策略">
            <el-select v-model="form.publishMode" style="width: 100%">
              <el-option label="立即自动发布" value="instant" />
              <el-option label="定时自动排期" value="auto_schedule" />
              <el-option label="Webhook 通道投递" value="webhook" />
            </el-select>
          </el-form-item>
        </el-col>
        <el-col :span="12">
          <el-form-item v-if="form.publishMode === 'auto_schedule'" label="定时发布时间">
            <el-input v-model="form.scheduledAt" placeholder="例如：2027-01-02 18:30" />
          </el-form-item>
          <el-form-item v-else label="关联商品">
            <el-input :model-value="form.productTitle || '未指定'" disabled />
          </el-form-item>
        </el-col>
      </el-row>

      <el-form-item label="爆款发布标题">
        <el-input v-model="form.title" placeholder="输入吸引点击的爆款标题" />
      </el-form-item>

      <el-form-item label="正文文案 / 口播摘要">
        <el-input v-model="form.caption" type="textarea" :rows="3" placeholder="输入种草正文或口播亮点" />
      </el-form-item>

      <el-row :gutter="14">
        <el-col :span="12">
          <el-form-item label="话题标签">
            <el-input v-model="form.hashtags" placeholder="#源头好物 #云库存优选" />
          </el-form-item>
        </el-col>
        <el-col :span="12">
          <el-form-item label="评论区置顶引流钩子">
            <el-input v-model="form.pinnedComment" placeholder="同款放左下角橱窗，拍下送运费险！" />
          </el-form-item>
        </el-col>
      </el-row>
    </el-form>

    <el-alert
      v-if="dispatchedCount > 0"
      type="success"
      show-icon
      :closable="false"
      style="margin-top: 4px"
      :title="`已成功下发至 ${dispatchedCount} 个平台自动获客队列！`"
    />

    <template #footer>
      <div class="dispatch-footer">
        <el-button v-if="dispatchedCount > 0" type="success" plain @click="goToAcquisition">
          前往多平台自动获客查看
        </el-button>
        <div style="margin-left: auto; display: flex; gap: 8px">
          <el-button @click="emit('update:modelValue', false)">{{ dispatchedCount > 0 ? '留在本页' : '取消' }}</el-button>
          <el-button type="primary" :loading="submitting" @click="submitDispatch">
            {{ dispatchedCount > 0 ? '再次下发' : '确认一键下发' }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { request } from '@/api/client'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    mediaType: 'video' | 'poster' | 'article'
    productId?: string
    productTitle?: string
    productPrice?: number
    title?: string
    caption?: string
    mediaUrl?: string
    coverUrl?: string
  }>(),
  {
    productId: '',
    productTitle: '',
    productPrice: 0,
    title: '',
    caption: '',
    mediaUrl: '',
    coverUrl: '',
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'dispatched', count: number): void
}>()

const router = useRouter()
const submitting = ref(false)
const dispatchedCount = ref(0)

const form = reactive({
  platforms: ['douyin', 'xiaohongshu', 'video_account'] as string[],
  productId: '',
  productTitle: '',
  mediaType: 'video' as 'video' | 'poster' | 'article',
  publishMode: 'instant' as 'instant' | 'auto_schedule' | 'webhook',
  scheduledAt: '',
  title: '',
  caption: '',
  hashtags: '#源头好物 #云库存优选 #高性价比推荐',
  pinnedComment: '同款源头直发链接已放左下角橱窗，拍下送运费险！',
  mediaUrl: '',
  coverUrl: '',
})

function initForm() {
  dispatchedCount.value = 0
  form.mediaType = props.mediaType
  form.productId = props.productId || ''
  form.productTitle = props.productTitle || '精选爆款商品'
  form.mediaUrl = props.mediaUrl || ''
  form.coverUrl = props.coverUrl || (props.mediaType === 'poster' ? props.mediaUrl : '')
  form.platforms =
    props.mediaType === 'video'
      ? ['douyin', 'video_account', 'kuaishou']
      : ['xiaohongshu', 'wechat_private', 'douyin']
  form.publishMode = 'instant'
  form.scheduledAt = ''

  const shortTitle = (props.productTitle || '精选好物').slice(0, 16)
  const priceHint = props.productPrice && props.productPrice > 0 ? `只要¥${props.productPrice}` : '源头直发价'
  form.title = props.title?.trim() || `实测推荐！${shortTitle}${priceHint}，质感太惊喜了`
  form.caption =
    props.caption?.trim().slice(0, 260) ||
    `${form.productTitle}实拍测评，用料扎实、支持7天无理由退换，今天下单优先发货！`
  form.hashtags =
    props.mediaType === 'video'
      ? `#${shortTitle.replace(/\s+/g, '').slice(0, 8)} #源头好物 #短视频种草 #云库存优选`
      : `#${shortTitle.replace(/\s+/g, '').slice(0, 8)} #小红书种草 #高颜值好物 #云库存优选`
  form.pinnedComment =
    props.mediaType === 'video'
      ? '同款源头直发链接放左下角小黄车了，拍下送运费险！'
      : '同款链接已挂主页橱窗，评论区怕吞链，私信回【1】秒发直达入口！'
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) initForm()
  },
)

async function submitDispatch() {
  if (!form.platforms.length) {
    ElMessage.warning('请至少选择一个目标发布平台')
    return
  }
  if (!form.title.trim()) {
    ElMessage.warning('请填写发布标题')
    return
  }
  if (form.publishMode === 'auto_schedule' && !form.scheduledAt.trim()) {
    ElMessage.warning('请填写定时发布时间')
    return
  }
  submitting.value = true
  try {
    const res = await request<{ count: number }>('/acquisition/posts', {
      method: 'POST',
      body: JSON.stringify(form),
    })
    dispatchedCount.value = res.count || form.platforms.length
    ElMessage.success(`已一键下发至 ${dispatchedCount.value} 个平台自动获客队列！`)
    emit('dispatched', dispatchedCount.value)
  } catch (err: any) {
    ElMessage.error(err?.message || '下发多平台自动获客失败')
  } finally {
    submitting.value = false
  }
}

function goToAcquisition() {
  emit('update:modelValue', false)
  router.push('/acquisition')
}
</script>

<style scoped>
.dispatch-preview {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px 14px;
  border-radius: 12px;
  background: var(--glass-pill, #f8fafc);
  border: 1px solid var(--border, #e5e7eb);
}

.dispatch-thumb {
  position: relative;
  width: 68px;
  height: 88px;
  border-radius: 10px;
  overflow: hidden;
  background: #0f172a;
  flex: none;
}

.dispatch-thumb img,
.dispatch-thumb video {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.dispatch-thumb-empty {
  width: 100%;
  height: 100%;
  display: grid;
  place-items: center;
  color: #cbd5e1;
  font-size: 12px;
}

.dispatch-pill {
  position: absolute;
  bottom: 4px;
  left: 4px;
  right: 4px;
  text-align: center;
  font-size: 10px;
  color: #fff;
  background: rgba(15, 23, 42, 0.78);
  border-radius: 6px;
  padding: 2px 0;
}

.dispatch-meta {
  min-width: 0;
  flex: 1;
}

.dispatch-prod {
  font-size: 14px;
  font-weight: 650;
  color: var(--text, #111827);
  margin-bottom: 4px;
}

.dispatch-sub {
  font-size: 12px;
  line-height: 1.55;
  color: var(--muted, #6b7280);
}

.dispatch-footer {
  display: flex;
  align-items: center;
  width: 100%;
}
</style>
