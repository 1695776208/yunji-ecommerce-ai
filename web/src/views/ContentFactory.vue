<template>
  <div class="page-container">
    <PageHeader title="AI 海报工厂" subtitle="Google Flow（Nano Banana 3 / 2.1）商业视觉工坊 · 一键直出 3 张大牌商品海报、对话改图与多平台种草文案">
      <template #actions>
        <el-button type="primary" plain :icon="VideoCamera" @click="enterStoryboard" :loading="entering">去 AI 视频工厂</el-button>
        <el-button :icon="Clock" @click="openHistory">生成历史</el-button>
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
                品牌宣传海报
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
          </div>

          <!-- Tab 1: Google Flow 商业宣传海报组图（默认 3 张） -->
          <template v-if="activeTab === 'posters'">
            <div class="poster-toolbar">
              <el-select v-model="posterProvider" size="small" style="width: 268px">
                <el-option
                  v-for="p in posterProviderOptions"
                  :key="p.id"
                  :label="p.name"
                  :value="p.id"
                  :disabled="Boolean(p.disabled)"
                />
              </el-select>
              <el-select v-model="posterRatio" size="small" style="width: 132px">
                <el-option label="3:4 旗舰海报(推荐)" value="3:4" />
                <el-option label="9:16 竖屏" value="9:16" />
                <el-option label="1:1 方形" value="1:1" />
                <el-option label="16:9 横屏" value="16:9" />
              </el-select>
              <el-select v-model="posterCount" size="small" style="width: 102px">
                <el-option :value="3" label="3 张(推荐)" />
                <el-option :value="5" label="5 张" />
                <el-option :value="6" label="6 张" />
              </el-select>
              <el-input
                v-model="posterStyle"
                size="small"
                clearable
                placeholder="可选品牌美学偏好，如：暗调石材 / 暖阳桌面 / 工艺微距（留空自动定制）"
                style="flex: 1; min-width: 180px"
              />
              <el-checkbox
                v-model="ecommerceLayout"
                size="small"
                border
                style="margin-right: 0"
              >
                一步直出大牌中文排版
              </el-checkbox>
              <el-tag v-if="selectedPosterProvider?.supportsReferenceImage" size="small" type="success" effect="light">参考图高保真锁实物</el-tag>
              <el-button
                type="primary"
                size="small"
                :icon="MagicStick"
                :loading="planningDrafts"
                :disabled="posterGenerating"
                @click="planPosterDrafts"
              >
                {{ planningDrafts ? 'AI 看图策划中…' : `① AI 策划 ${posterCount} 条提示词` }}
              </el-button>
              <el-button
                v-if="posterDrafts.length"
                type="success"
                size="small"
                :icon="Picture"
                :loading="posterGenerating"
                @click="startGeneratePosters(posterDrafts)"
              >
                {{ posterGenerating ? `出图中 ${posterProgress}%` : `② 确认并出全部 ${posterDrafts.length} 张图` }}
              </el-button>
            </div>

            <div class="notice notice-info" style="margin-bottom: 14px; font-size: 12.5px">
              <span>
                <strong>Google Flow 商业海报工作流（Nano Banana 3 / 2.1 · 参考图锁实物）</strong>：
                当前出图引擎为 <strong>{{ selectedPosterProvider?.name || 'Google Flow · Nano Banana 3' }}</strong>，
                每款商品推荐生成 3 张差异化 3:4 商业海报（旗舰主视觉 / 生活场景 / 工艺材质细节），支持「对话改图」与「一键同步小程序」。
              </span>
            </div>

            <!-- 策划出的提示词草案审阅区（支持先改词、单张试跑或整批出图） -->
            <div v-if="posterDrafts.length" class="draft-panel">
              <div class="flex-between" style="margin-bottom: 10px; gap: 8px; flex-wrap: wrap">
                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                  <strong style="font-size: 13.5px">待确认的海报提示词草案</strong>
                  <el-tag size="small" type="primary" effect="light">策划模型：{{ draftPlannerModel || 'qwen4-max' }}</el-tag>
                </div>
                <div style="display: flex; gap: 6px; flex-wrap: wrap">
                  <el-button size="small" plain :loading="planningDrafts" :disabled="posterGenerating" @click="planPosterDrafts">
                    换一批提示词
                  </el-button>
                  <el-button size="small" type="success" :icon="Picture" :loading="posterGenerating" @click="startGeneratePosters(posterDrafts)">
                    确认全部 {{ posterDrafts.length }} 条并出图
                  </el-button>
                  <el-button size="small" link type="info" :disabled="posterGenerating" @click="posterDrafts = []">
                    清空草案
                  </el-button>
                </div>
              </div>

              <div class="draft-list">
                <div v-for="(d, di) in posterDrafts" :key="di" class="draft-item">
                  <div class="flex-between" style="margin-bottom: 6px; gap: 8px; flex-wrap: wrap">
                    <div style="display: flex; align-items: center; gap: 6px; flex: 1; min-width: 220px">
                      <span class="poster-role-tag">#{{ d.seq }} · {{ d.role }}</span>
                      <span class="poster-cam-tag">{{ d.camera }}</span>
                      <el-input v-model="d.title" size="small" style="max-width: 210px" placeholder="海报主标题" />
                    </div>
                    <div style="display: flex; gap: 6px">
                      <el-button
                        size="small"
                        type="primary"
                        plain
                        :loading="posterGenerating"
                        @click="startGeneratePosters([d])"
                      >
                        单张试出
                      </el-button>
                      <el-button
                        size="small"
                        link
                        type="danger"
                        :disabled="posterGenerating"
                        @click="posterDrafts.splice(di, 1)"
                      >
                        移除
                      </el-button>
                    </div>
                  </div>
                  <el-input
                    v-model="d.prompt"
                    type="textarea"
                    :rows="3"
                    size="small"
                    placeholder="可直接修改这条提示词，确认后再点右侧出图"
                  />
                </div>
              </div>
            </div>

            <div v-if="posterGenerating" class="poster-progress-box">
              <div class="flex-between" style="margin-bottom: 6px; font-size: 12.5px">
                <strong>{{ posterNote || '正在调用 Google Flow 生成商业海报…' }}</strong>
                <span class="muted">{{ posterProgress }}%</span>
              </div>
              <el-progress :percentage="posterProgress" :show-text="false" />
            </div>

            <div v-if="storyMeta.storyTheme || storyMeta.subjectLock || storyMeta.productInsights.length" class="story-lock-box">
              <div v-if="storyMeta.productInsights.length" class="story-lock-row">
                <span class="story-lock-badge tone-rag">优势洞察</span>
                <div class="rag-chip-list">
                  <el-tag
                    v-for="(ins, ii) in storyMeta.productInsights"
                    :key="ii"
                    size="small"
                    type="success"
                    effect="plain"
                  >
                    {{ ins }}
                  </el-tag>
                </div>
              </div>
              <div v-if="storyMeta.storyTheme" class="story-lock-row">
                <span class="story-lock-badge">品牌主张</span>
                <strong>{{ storyMeta.storyTheme }}</strong>
              </div>
              <div v-if="storyMeta.subjectLock" class="story-lock-row">
                <span class="story-lock-badge tone-sub">实物锁定</span>
                <span class="muted">{{ storyMeta.subjectLock }}</span>
              </div>
              <div v-if="storyMeta.styleBible" class="story-lock-row">
                <span class="story-lock-badge tone-style">美术定位</span>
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
                  </div>
                  <div class="poster-body">
                    <div class="poster-role-line">
                      <span class="poster-role-tag">#{{ p.seq }} · {{ p.role }}</span>
                      <span class="poster-cam-tag">{{ p.camera }}</span>
                    </div>
                    <div class="poster-title" :title="p.title">{{ p.title }}</div>
                    <div class="poster-meta" :title="p.prompt">{{ p.provider }}/{{ p.model }} · {{ p.ratio }}</div>
                    <div class="poster-actions">
                      <el-button
                        link
                        type="success"
                        size="small"
                        :loading="publishingPosterId === p.id"
                        :disabled="posterGenerating"
                        @click="openPublishPosterDialog(p)"
                      >
                        {{ publishedPosterIds.has(p.id) ? '已同步小程序' : '同步小程序' }}
                      </el-button>
                      <el-button
                        link
                        type="warning"
                        size="small"
                        :disabled="posterGenerating"
                        @click="pushToAcquisition('poster', p.title || selectedProduct?.title || '', p.prompt || '', p.imageUrl, p.imageUrl)"
                      >
                        一键下发获客
                      </el-button>
                      <el-button
                        link
                        type="primary"
                        size="small"
                        :loading="regeneratingPosterId === p.id"
                        :disabled="posterGenerating"
                        @click="openPromptDialog(p)"
                      >
                        对话改图
                      </el-button>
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

            <div v-else-if="!posterGenerating && !posterDrafts.length" class="ready-state" style="min-height: 320px">
              <div class="ready-icon"><el-icon :size="34"><Picture /></el-icon></div>
              <div style="font-size: 16px; font-weight: 700; margin-top: 14px">AI 策划提示词，一键直出 {{ posterCount }} 张品牌海报</div>
              <p class="muted" style="max-width: 460px">
                先调用多模态视觉模型看商品图策划 {{ posterCount }} 套商业视觉方案，
                审核微调满意后交给 <strong>Google Flow（Nano Banana 3）</strong> 直出大牌海报，并一键同步到微信小程序。
              </p>
              <el-button type="primary" :icon="MagicStick" :loading="planningDrafts" style="margin-top: 8px" @click="planPosterDrafts">
                ① AI 策划 {{ posterCount }} 条设计提示词
              </el-button>
            </div>

            <el-dialog v-model="publishDialogVisible" title="一键同步爆款海报到微信小程序" width="480px">
              <div v-if="publishTargetPoster" style="display: flex; gap: 14px; align-items: center; margin-bottom: 16px">
                <el-image
                  :src="publishTargetPoster.imageUrl"
                  style="width: 72px; height: 92px; border-radius: 10px; flex: none"
                  fit="cover"
                />
                <div style="min-width: 0">
                  <div style="font-weight: 650; font-size: 14px">{{ publishTargetPoster.title || publishTargetPoster.role }}</div>
                  <div class="muted" style="font-size: 12px; margin-top: 4px">
                    关联商品：{{ selectedProduct?.title || '未绑定商品' }}
                  </div>
                </div>
              </div>
              <el-form label-position="top">
                <el-form-item label="展示位置（可多选）">
                  <el-checkbox-group v-model="publishPlacements">
                    <el-checkbox value="home_feed">小程序首页「爆款种草」橱窗</el-checkbox>
                    <el-checkbox value="product_gallery">商品详情页顶部海报轮播</el-checkbox>
                  </el-checkbox-group>
                </el-form-item>
                <el-form-item>
                  <el-checkbox v-model="publishSetCover">同时将此海报设为商品主图（立即更新列表封面）</el-checkbox>
                </el-form-item>
              </el-form>
              <template #footer>
                <el-button @click="publishDialogVisible = false">取消</el-button>
                <el-button
                  type="primary"
                  :loading="Boolean(publishingPosterId)"
                  @click="confirmPublishPoster"
                >
                  立即同步到小程序
                </el-button>
              </template>
            </el-dialog>

            <el-dialog v-model="promptDialogVisible" title="像聊天一样改这张海报" width="620px">
              <div v-if="editingPromptPoster" style="display: flex; gap: 14px; margin-bottom: 14px; align-items: flex-start">
                <img
                  :src="editingPromptPoster.imageUrl"
                  alt="当前海报"
                  style="width: 112px; border-radius: 8px; border: 1px solid var(--border); flex: none"
                />
                <div style="flex: 1; min-width: 0">
                  <div style="font-weight: 600; font-size: 13.5px; margin-bottom: 4px">
                    #{{ editingPromptPoster.seq }} · {{ editingPromptPoster.role }} · {{ editingPromptPoster.title }}
                  </div>
                  <div class="muted" style="font-size: 12px; line-height: 1.5; margin-bottom: 8px">
                    直接用大白话告诉 AI 哪里不对，会保留你满意的部分只改你说的地方（类似 Nano Banana 对话改图）。
                  </div>
                  <div style="display: flex; flex-wrap: wrap; gap: 6px">
                    <el-tag
                      v-for="q in POSTER_QUICK_EDITS"
                      :key="q"
                      size="small"
                      effect="plain"
                      style="cursor: pointer"
                      @click="chatEditInstruction = q"
                    >
                      {{ q }}
                    </el-tag>
                  </div>
                </div>
              </div>

              <el-input
                v-model="chatEditInstruction"
                type="textarea"
                :rows="3"
                placeholder="例如：把标题文字改成深棕色纯色不要描边；副标题加上「透气冰丝面料 · 午休不压手臂」；背景柔和简洁一点"
              />
              <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 10px">
                <el-checkbox v-model="chatEditFromProduct" size="small">
                  大改场景（退回商品原图重画，而非基于当前这张微调）
                </el-checkbox>
                <el-button link size="small" @click="showAdvancedPrompt = !showAdvancedPrompt">
                  {{ showAdvancedPrompt ? '收起底层提示词' : '高级：查看/手改底层提示词' }}
                </el-button>
              </div>

              <div v-if="showAdvancedPrompt" style="margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--border)">
                <div class="muted" style="font-size: 12px; margin-bottom: 6px">底层生图提示词（可直接修改并点击右侧「按底层提示词重画」）</div>
                <el-input
                  v-model="editingPromptText"
                  type="textarea"
                  :rows="5"
                  placeholder="底层商业设计提示词"
                />
              </div>

              <template #footer>
                <el-button @click="promptDialogVisible = false">取消</el-button>
                <el-button
                  v-if="showAdvancedPrompt"
                  plain
                  :loading="Boolean(editingPromptPoster && regeneratingPosterId === editingPromptPoster.id)"
                  @click="submitCustomPromptRegenerate"
                >
                  按底层提示词重画
                </el-button>
                <el-button
                  type="primary"
                  :loading="Boolean(editingPromptPoster && regeneratingPosterId === editingPromptPoster.id)"
                  @click="submitChatEditPoster"
                >
                  AI 按我说的改这张图
                </el-button>
              </template>
            </el-dialog>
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
                <span>③ 生成文案 / Flow 3张海报 / 口播视频</span>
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
                <el-button
                  size="small"
                  type="warning"
                  plain
                  @click="pushToAcquisition('article', results[0]?.title || selectedProduct?.title || '', results[0]?.body || '', '', '')"
                >
                  推送到自动获客
                </el-button>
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

    <!-- 海报生成历史抽屉（按商品汇总展示阿里云 OSS 商业海报资产） -->
    <el-drawer v-model="historyVisible" title="海报生成历史（阿里云 OSS 资产库）" size="480px">
      <div v-for="grp in pagedPosterHistoryGroups" :key="grp.productId" class="history-item">
        <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 8px">
          <div style="min-width: 0; flex: 1">
            <div style="font-weight: 600; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
              {{ grp.productTitle }}
            </div>
            <div class="muted" style="font-size: 12px; margin-top: 2px">
              {{ grp.createdAt }} · 共 {{ grp.posters.length }} 张海报
            </div>
          </div>
          <el-tag type="primary" size="small" effect="light">Google Flow</el-tag>
        </div>
        <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px">
          <el-image
            v-for="p in grp.posters.slice(0, 3)"
            :key="p.id"
            :src="p.imageUrl"
            :preview-src-list="grp.posters.map((x: any) => x.imageUrl)"
            style="width: 100%; aspect-ratio: 3 / 4; border-radius: 6px; border: 1px solid #e2e8f0"
            fit="cover"
          />
        </div>
        <div style="display: flex; gap: 12px; margin-top: 8px">
          <el-button link type="primary" size="small" @click="jumpToHistoryProduct(grp.productId)">切换到该商品管理海报</el-button>
        </div>
      </div>
      <TablePager
        v-if="posterHistoryGroups.length > historyPageSize"
        v-model:page="historyPage"
        v-model:pageSize="historyPageSize"
        :total="posterHistoryGroups.length"
        :page-sizes="[6, 12, 24]"
        compact
        label="组商品海报"
      />
      <el-empty v-if="!posterHistoryGroups.length" description="暂无历史海报记录" :image-size="80" />
    </el-drawer>

    <!-- 成片播放 -->
    <el-dialog v-model="playerVisible" :title="playing?.productTitle || '成片预览'" width="360px" destroy-on-close>
      <video
        v-if="playing?.output"
        :src="playing.output"
        controls
        autoplay
        playsinline
        style="width: 100%; aspect-ratio: 9 / 16; background: #000; border-radius: 12px; object-fit: cover"
      />
      <div class="muted" style="font-size: 12px; margin-top: 8px">
        {{ playing?.createdAt }} · {{ playing?.duration }}s
        <a v-if="playing?.output" :href="playing.output" target="_blank" style="margin-left: 8px">下载 MP4</a>
      </div>
    </el-dialog>

    <!-- 一键下发到多平台自动获客配置弹窗 -->
    <AcquisitionDispatchDialog
      v-model="dispatchDialogVisible"
      :media-type="dispatchPayload.mediaType"
      :product-id="dispatchPayload.productId"
      :product-title="dispatchPayload.productTitle"
      :product-price="dispatchPayload.productPrice"
      :title="dispatchPayload.title"
      :caption="dispatchPayload.caption"
      :media-url="dispatchPayload.mediaUrl"
      :cover-url="dispatchPayload.coverUrl"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Plus, ArrowRight, CircleCheckFilled, MagicStick, Clock, Loading, Refresh, Picture, VideoCamera } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import TablePager from '@/components/TablePager.vue'
import AcquisitionDispatchDialog from '@/components/AcquisitionDispatchDialog.vue'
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
    id: 'google_flow',
    name: 'Google Flow · Nano Banana 3（旗舰推荐 · 参考图锁实物）',
    model: 'nano3',
    configured: true,
    free: false,
    supportsReferenceImage: true,
    reason: '',
    note: '调用 Google Flow（Nano Banana 3 / 2.1）直出 3:4 商业宣传海报，支持参考图锁实物与高清中文排版',
  },
  {
    id: 'dashscope',
    name: '阿里云千问 Qwen-Image-2.0（按量计费 · 参考图锁实物）',
    model: 'qwen-image-2.0',
    configured: false,
    free: false,
    supportsReferenceImage: true,
    reason: '需要千问账户余额',
    note: '传入商品实拍图保持同款外观并替换为商业摄影场景',
  },
  {
    id: 'modelscope',
    name: '魔搭社区 Qwen-Image-Edit（参考图锁实物）',
    model: 'Qwen/Qwen-Image-Edit',
    configured: false,
    free: false,
    supportsReferenceImage: true,
    reason: '请配置魔搭社区令牌',
    note: '魔搭社区 Qwen-Image-Edit 图像编辑通道',
  },
  {
    id: 'siliconflow',
    name: '硅基流动 Qwen-Image-Edit（参考图锁实物）',
    model: 'Qwen/Qwen-Image-Edit',
    configured: false,
    free: false,
    supportsReferenceImage: true,
    reason: '请配置硅基流动 Key',
    note: '参考商品实拍图编辑同款外观',
  },
]

const activeTab = ref<'posters' | 'copy'>('posters')
const posterCap = ref<PosterCapability | null>(null)
const posterProvider = ref<string>('google_flow')
const posterRatio = ref<string>('3:4')
const posterCount = ref<number>(3)
const posterStyle = ref<string>('')
const posters = ref<PosterAsset[]>([])
const posterGenerating = ref(false)
const planningDrafts = ref(false)
const draftPlannerModel = ref('')
const posterDrafts = ref<Array<{
  seq: number
  role: string
  camera: string
  title: string
  prompt: string
  nativeTypography?: boolean
  needsProduct?: boolean
}>>([])
const lockRealShots = ref(false)
const ecommerceLayout = ref(true)
const promptDialogVisible = ref(false)
const editingPromptPoster = ref<PosterAsset | null>(null)
const editingPromptText = ref('')
const chatEditInstruction = ref('')
const chatEditFromProduct = ref(false)
const showAdvancedPrompt = ref(false)
const POSTER_QUICK_EDITS = [
  '把文字改成深炭灰纯色扁平字体，去掉描边和阴影，更清晰高级',
  '保留商品外观不变，换成真实女生自然使用的电影感温暖场景',
  '顶部文字区域背景弄得更干净柔和，不要杂乱条纹，留白更高级',
  '底部补充展示产品的核心材质、结构与使用体验卖点，介绍更全面',
]
const posterProgress = ref(0)
const posterNote = ref('')
const storyMeta = ref<{
  storyTheme: string
  subjectLock: string
  styleBible: string
  productInsights: string[]
}>({
  storyTheme: '',
  subjectLock: '',
  styleBible: '',
  productInsights: [],
})
const regeneratingPosterId = ref('')
const dispatching = ref(false)
const posterPage = ref(1)
const posterPageSize = ref(6)
const pickerKeyword = ref('')
const pickerPage = ref(1)
const pickerPageSize = ref(8)
const flowProductIds = ref<string[]>([])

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
const allHistoryPosters = ref<any[]>([])
const historyVisible = ref(false)
const historyPage = ref(1)
const historyPageSize = ref(6)
const playerVisible = ref(false)
const playing = ref<VideoTask | null>(null)
const posterHistoryGroups = computed(() => {
  const byProd = new Map<string, { productId: string; productTitle: string; createdAt: string; posters: any[] }>()
  for (const p of allHistoryPosters.value) {
    const pid = String(p.productId || p.product_id || '')
    if (!pid) continue
    if (!byProd.has(pid)) {
      const matched = products.value.find((x) => x.id === pid)
      byProd.set(pid, {
        productId: pid,
        productTitle: matched?.title || p.title || pid,
        createdAt: p.createdAt || p.created_at || '',
        posters: [],
      })
    }
    byProd.get(pid)!.posters.push({
      id: p.id,
      title: p.title,
      imageUrl: p.imageUrl || p.image_url,
    })
  }
  return Array.from(byProd.values())
})
const pagedPosterHistoryGroups = computed(() => {
  const start = (historyPage.value - 1) * historyPageSize.value
  return posterHistoryGroups.value.slice(start, start + historyPageSize.value)
})
async function openHistory() {
  historyVisible.value = true
  if (IS_MOCK) return
  try {
    const list = await api<any[]>('/posters?limit=100')
    allHistoryPosters.value = Array.isArray(list) ? list : []
  } catch {
    // ignore
  }
}
function jumpToHistoryProduct(productId: string) {
  const found = products.value.find((p) => p.id === productId)
  if (found) {
    selectedProduct.value = found
    historyVisible.value = false
  }
}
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
const results = ref<ResultItem[]>([])

const filteredPickerProducts = computed(() => {
  const kw = pickerKeyword.value.trim().toLowerCase()
  if (!kw) return products.value
  return products.value.filter((p) => p.title.toLowerCase().includes(kw) || p.platform.toLowerCase().includes(kw))
})

const pagedPickerProducts = computed(() => {
  const start = (pickerPage.value - 1) * pickerPageSize.value
  return filteredPickerProducts.value.slice(start, start + pickerPageSize.value)
})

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
    const flow = cap.providers?.find((p) => p.id === 'google_flow' && p.configured)
    const dash = cap.providers?.find((p) => p.id === 'dashscope' && p.configured)
    const firstReady = cap.providers?.find((p) => p.configured)
    if (flow) posterProvider.value = 'google_flow'
    else if (dash) posterProvider.value = 'dashscope'
    else if (firstReady) posterProvider.value = firstReady.id
    else if (cap.provider) posterProvider.value = cap.provider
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
    const list = await api<PosterAsset[]>(`/posters?product_id=${encodeURIComponent(productId)}&poster_only=true&limit=20`)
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

  try {
    const t = await api<never>('/video-tasks')
    tasks.value = adaptVideoTasks(t)
  } catch {
    tasks.value = []
  }

  // 自动识别已生成 Google Flow 海报的商品，默认优先展示有 Flow 样片的商品
  try {
    const allPosters = await api<PosterAsset[]>('/posters?poster_only=true&limit=60')
    const seen = new Set<string>()
    const featuredIds: string[] = []
    for (const item of allPosters || []) {
      if (item.productId && !seen.has(item.productId)) {
        seen.add(item.productId)
        featuredIds.push(item.productId)
      }
    }
    flowProductIds.value = featuredIds
  } catch {
    flowProductIds.value = []
  }

  if (products.value.length) {
    const firstFeatured = flowProductIds.value
      .map((id) => products.value.find((item) => item.id === id))
      .find((item): item is Product => Boolean(item))
    selectedProduct.value = firstFeatured || products.value[0]
    await loadProductPosters(selectedProduct.value.id)
  }
})

function togglePlatform(name: string) {
  picked.value = picked.value.includes(name) ? picked.value.filter((p) => p !== name) : [...picked.value, name]
}
function pickProduct(row: Product) {
  selectedProduct.value = row
  pickerVisible.value = false
  storyMeta.value = { storyTheme: '', subjectLock: '', styleBible: '', productInsights: [] }
  posterDrafts.value = []
  loadProductPosters(row.id)
}

async function planPosterDrafts() {
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：请连接真实后端调用 Qwen4-Max 生成设计提示词')
    return
  }
  if (!selectedProduct.value?.id) {
    ElMessage.warning('请先选择一个商品')
    return
  }
  activeTab.value = 'posters'
  planningDrafts.value = true
  try {
    const res = await api<{
      plannerModel?: string
      storyTheme?: string
      subjectLock?: string
      styleBible?: string
      productInsights?: string[]
      drafts?: Array<{
        seq: number
        role: string
        camera: string
        title: string
        prompt: string
        nativeTypography?: boolean
        needsProduct?: boolean
      }>
    }>('/posters/plan', {
      method: 'POST',
      timeoutMs: 90_000,
      retries: 0,
      body: JSON.stringify({
        productId: selectedProduct.value.id,
        referenceImage: uploadUrl.value || '',
        count: posterCount.value,
        ratio: posterRatio.value,
        style: posterStyle.value.trim(),
        ecommerceLayout: ecommerceLayout.value,
      }),
    })
    draftPlannerModel.value = res.plannerModel || 'qwen4-max'
    posterDrafts.value = res.drafts || []
    storyMeta.value = {
      storyTheme: res.storyTheme || '',
      subjectLock: res.subjectLock || '',
      styleBible: res.styleBible || '',
      productInsights: res.productInsights || [],
    }
    ElMessage.success(`已由 ${draftPlannerModel.value} 策划生成 ${posterDrafts.value.length} 条设计提示词，请审阅或微调后出图`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    planningDrafts.value = false
  }
}

async function startGeneratePosters(customList?: Array<{
  seq: number
  role: string
  camera: string
  title: string
  prompt: string
  nativeTypography?: boolean
  needsProduct?: boolean
}>) {
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：请连接真实后端以生成商业海报')
    return
  }
  if (!selectedProduct.value?.id) {
    ElMessage.warning('请先选择一个商品')
    return
  }
  const specsToRun = Array.isArray(customList) && customList.length ? customList : []
  activeTab.value = 'posters'
  posterGenerating.value = true
  posterProgress.value = 5
  posterNote.value = specsToRun.length
    ? `正在按你确认的 ${specsToRun.length} 条提示词提交生图任务…`
    : '正在提交海报生成任务…'
  try {
    const { taskId } = await api<{ taskId: string }>('/posters/generate', {
      method: 'POST',
      retries: 0,
      body: JSON.stringify({
        productId: selectedProduct.value.id,
        referenceImage: uploadUrl.value || '',
        count: specsToRun.length || posterCount.value,
        ratio: posterRatio.value,
        provider: posterProvider.value,
        style: posterStyle.value.trim(),
        autoDispatch: false,
        lockRealShots: selectedPosterProvider.value?.supportsReferenceImage ? false : lockRealShots.value,
        ecommerceLayout: ecommerceLayout.value,
        customSpecs: specsToRun,
      }),
    })
    if (!specsToRun.length) {
      storyMeta.value = { storyTheme: '', subjectLock: '', styleBible: '', productInsights: [] }
    }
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
        productInsights?: string[]
        posters: PosterAsset[]
      }>(`/posters/tasks/${taskId}`)
      posterProgress.value = t.progress || posterProgress.value
      posterNote.value = t.note || posterNote.value
      if (t.storyTheme || t.subjectLock || t.styleBible || t.productInsights?.length) {
        storyMeta.value = {
          storyTheme: t.storyTheme || storyMeta.value.storyTheme,
          subjectLock: t.subjectLock || storyMeta.value.subjectLock,
          styleBible: t.styleBible || storyMeta.value.styleBible,
          productInsights: t.productInsights?.length ? t.productInsights : storyMeta.value.productInsights,
        }
      }
      if (t.posters?.length) {
        posters.value = t.posters
      }
      if (t.status === '已完成') {
        posterProgress.value = 100
        if (t.error) ElMessage.warning(t.error)
        else ElMessage.success(t.note || `已生成 ${posters.value.length} 张商业海报`)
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

function openPromptDialog(p: PosterAsset) {
  editingPromptPoster.value = p
  editingPromptText.value = p.prompt || ''
  chatEditInstruction.value = ''
  chatEditFromProduct.value = false
  showAdvancedPrompt.value = false
  promptDialogVisible.value = true
}

async function submitChatEditPoster() {
  if (IS_MOCK || !editingPromptPoster.value) return
  const target = editingPromptPoster.value
  const inst = chatEditInstruction.value.trim()
  if (!inst) {
    ElMessage.warning('请先说一句你想怎么修改这张图')
    return
  }
  regeneratingPosterId.value = target.id
  try {
    const res = await api<{ poster: PosterAsset; message?: string }>(`/posters/${target.id}/chat-edit`, {
      method: 'POST',
      timeoutMs: 120_000,
      retries: 0,
      body: JSON.stringify({
        instruction: inst,
        ratio: posterRatio.value,
        provider: posterProvider.value,
        useOriginalProduct: chatEditFromProduct.value,
      }),
    })
    posters.value = posters.value.map((item) => (item.id === target.id ? res.poster : item))
    editingPromptPoster.value = res.poster
    editingPromptText.value = res.poster.prompt || ''
    chatEditInstruction.value = ''
    ElMessage.success(res.message || '已按你的话完成改图')
    promptDialogVisible.value = false
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    regeneratingPosterId.value = ''
  }
}

async function submitCustomPromptRegenerate() {
  if (!editingPromptPoster.value) return
  const target = editingPromptPoster.value
  const custom = editingPromptText.value.trim()
  if (!custom) {
    ElMessage.warning('提示词不能为空')
    return
  }
  await regenerateOnePoster(target, false, custom)
  promptDialogVisible.value = false
}

async function regenerateOnePoster(p: PosterAsset, useRealPhoto = false, customPrompt = '') {
  if (IS_MOCK) return
  regeneratingPosterId.value = p.id
  try {
    const res = await api<{ poster: PosterAsset; syncedShots: number }>(`/posters/${p.id}/regenerate`, {
      method: 'POST',
      timeoutMs: 120_000,
      retries: 0,
      body: JSON.stringify({
        prompt: customPrompt,
        ratio: posterRatio.value,
        provider: posterProvider.value,
        syncShots: true,
        useRealPhoto,
        referenceImage: uploadUrl.value || '',
      }),
    })
    const idx = posters.value.findIndex((item) => item.id === p.id)
    if (idx >= 0) posters.value[idx] = res.poster
    ElMessage.success(
      `第 ${p.seq} 张海报已${useRealPhoto ? '替换为实拍精修图' : '重新生成'}${res.syncedShots ? `，并同步更新 ${res.syncedShots} 个分镜镜头` : ''}`,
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
    ElMessage.warning('请先生成商业海报')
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
      ElMessage.success(`已将 ${batchPosters.length} 张海报智能派发到 ${matched} 个分镜镜头`)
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

// 一键同步爆款海报到微信小程序
const publishDialogVisible = ref(false)
const publishTargetPoster = ref<PosterAsset | null>(null)
const publishPlacements = ref<string[]>(['home_feed', 'product_gallery'])
const publishSetCover = ref(false)
const publishingPosterId = ref('')
const publishedPosterIds = ref<Set<string>>(new Set())

function openPublishPosterDialog(p: PosterAsset) {
  publishTargetPoster.value = p
  publishPlacements.value = ['home_feed', 'product_gallery']
  publishSetCover.value = false
  publishDialogVisible.value = true
}

const dispatchDialogVisible = ref(false)
const dispatchPayload = reactive({
  mediaType: 'poster' as 'poster' | 'video' | 'article',
  productId: '',
  productTitle: '',
  productPrice: 0,
  title: '',
  caption: '',
  mediaUrl: '',
  coverUrl: '',
})

function pushToAcquisition(
  mediaType: 'poster' | 'video' | 'article',
  title: string,
  caption: string,
  mediaUrl: string,
  coverUrl: string,
) {
  dispatchPayload.mediaType = mediaType
  dispatchPayload.productId = selectedProduct.value?.id || ''
  dispatchPayload.productTitle = selectedProduct.value?.title || ''
  dispatchPayload.productPrice = Number(selectedProduct.value?.price || 0)
  dispatchPayload.title = title || selectedProduct.value?.title || ''
  dispatchPayload.caption = (caption || '').slice(0, 260)
  dispatchPayload.mediaUrl = mediaUrl
  dispatchPayload.coverUrl = coverUrl
  dispatchDialogVisible.value = true
}

async function confirmPublishPoster() {
  const p = publishTargetPoster.value
  if (!p) return
  if (!publishPlacements.value.length) {
    ElMessage.warning('请至少选择一个小程序展示位')
    return
  }
  publishingPosterId.value = p.id
  try {
    const res = await api<{ message?: string; productCoverUpdated?: boolean }>('/showcase/publish', {
      method: 'POST',
      body: JSON.stringify({
        mediaType: 'poster',
        sourceId: p.id,
        productId: p.productId || selectedProduct.value?.id || '',
        title: p.title || p.role || 'AI 爆款海报',
        mediaUrl: p.imageUrl,
        coverUrl: p.imageUrl,
        placements: publishPlacements.value,
        setAsProductCover: publishSetCover.value,
      }),
    })
    publishedPosterIds.value = new Set([...publishedPosterIds.value, p.id])
    publishDialogVisible.value = false
    ElMessage.success(res.message || '已一键同步到微信小程序')
  } catch (e) {
    ElMessage.error('同步小程序失败：' + (e as Error).message)
  } finally {
    publishingPosterId.value = ''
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
.poster-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
@media (max-width: 1100px) { .poster-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.flow-showcase-bar {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  margin-bottom: 12px; padding: 8px 10px; border-radius: 12px;
  background: var(--brand-50); border: 1px solid var(--border);
}
.flow-showcase-label {
  font-size: 11.5px; font-weight: 700; color: var(--brand); letter-spacing: 0.02em; margin-right: 4px;
}
.flow-chip {
  display: inline-flex; align-items: center; gap: 7px; padding: 4px 10px 4px 5px;
  border-radius: 999px; border: 1px solid var(--border); background: var(--surface-solid);
  color: var(--text); font-size: 12px; cursor: pointer; max-width: 210px;
  transition: all 0.18s ease;
}
.flow-chip:hover { border-color: var(--brand); transform: translateY(-1px); }
.flow-chip.active {
  background: var(--brand); color: #fff; border-color: var(--brand);
  box-shadow: 0 6px 16px -6px rgba(47, 107, 255, 0.5);
}
.flow-chip-thumb { width: 22px; height: 22px; border-radius: 50%; object-fit: cover; flex: none; }
.flow-chip-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.story-lock-box { background: var(--brand-50); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; margin-bottom: 12px; display: grid; gap: 5px; font-size: 12px; line-height: 1.5; }
.story-lock-row { display: flex; align-items: flex-start; gap: 8px; }
.story-lock-badge { flex: none; background: #2f6bff; color: #fff; font-size: 10.5px; font-weight: 600; padding: 1px 7px; border-radius: 5px; margin-top: 1px; }
.story-lock-badge.tone-sub { background: #0f766e; }
.story-lock-badge.tone-style { background: #7c3aed; }
.story-lock-badge.tone-rag { background: #d97706; }
.rag-chip-list { display: flex; flex-wrap: wrap; gap: 6px; }
.draft-panel { background: var(--brand-50); border: 1px solid var(--border); border-radius: 10px; padding: 12px; margin-bottom: 14px; }
.draft-list { display: grid; gap: 10px; }
.draft-item { background: var(--surface-solid); border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.poster-card { border: 1px solid var(--border); border-radius: 14px; overflow: hidden; background: var(--surface-solid); transition: transform 0.2s ease, box-shadow 0.2s ease; }
.poster-card:hover { transform: translateY(-3px); box-shadow: var(--shadow-card); }
.poster-img-wrap { position: relative; width: 100%; background: #0f1424; overflow: hidden; }
.poster-img-wrap.ratio-3-4 { aspect-ratio: 3 / 4; }
.poster-img-wrap.ratio-9-16 { aspect-ratio: 9 / 14; }
.poster-img-wrap.ratio-1-1 { aspect-ratio: 1 / 1; }
.poster-img-wrap.ratio-16-9 { aspect-ratio: 16 / 10; }
.poster-seq { position: absolute; left: 6px; top: 6px; background: rgba(15, 20, 36, 0.72); color: #fff; font-size: 11px; padding: 2px 7px; border-radius: 6px; backdrop-filter: blur(4px); }
.poster-cam { position: absolute; right: 6px; top: 6px; background: rgba(47, 107, 255, 0.86); color: #fff; font-size: 10.5px; padding: 2px 6px; border-radius: 6px; }
.poster-body { padding: 8px 10px; }
.poster-role-line { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 4px; }
.poster-role-tag { font-size: 10.5px; color: #39415e; background: #f1f4fb; padding: 1px 6px; border-radius: 5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.poster-cam-tag { flex: none; font-size: 10px; color: #2f6bff; background: #eef3ff; padding: 1px 5px; border-radius: 4px; }
.poster-title { font-size: 12.5px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.poster-meta { font-size: 11px; color: var(--muted); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.poster-actions { display: flex; align-items: center; justify-content: space-between; margin-top: 6px; border-top: 1px solid var(--border); padding-top: 4px; }
.poster-link { font-size: 12px; color: var(--brand); text-decoration: none; }
.poster-link:hover { text-decoration: underline; }
</style>
