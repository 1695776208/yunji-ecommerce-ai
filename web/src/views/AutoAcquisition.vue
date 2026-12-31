<template>
  <div class="page-container acq-page">
    <PageHeader
      title="多平台自动获客中心"
      subtitle="打通抖音 / 小红书 / 视频号 / 快手 / 微信私域：AI 视频自动发布、单作品获客转化追踪、公域评论意向捕获与 AI 秒回"
    >
      <template #actions>
        <el-button type="primary" @click="openCreateDialog()">
          <el-icon><Promotion /></el-icon>
          <span>新建自动发布</span>
        </el-button>
        <el-button @click="importDialogVisible = true">
          <el-icon><Download /></el-icon>
          <span>导入平台评论</span>
        </el-button>
      </template>
    </PageHeader>

    <!-- 顶部说明：仅在最上方提示当前为模拟数据及真实接入落地路径，下方为完整业务看板 -->
    <div class="sim-notice-banner">
      <div class="sim-notice-head">
        <div class="sim-notice-title">
          <el-tag type="warning" size="small" effect="dark" round>数据与接入说明</el-tag>
          <span>当前看板展示为模拟运行数据（用于全链路功能演示）；下方看板结构与真实生产环境保持一致。</span>
        </div>
        <el-button link type="primary" size="small" @click="handleResetDemo">重置演示数据</el-button>
      </div>
      <div class="sim-notice-steps">
        <div class="sim-step">
          <b>① 主体资质与备案：</b>完成企业/个体工商户营业执照认证、域名 ICP 备案，以及微信小程序、抖店、小红书专业号等主体绑定；
        </div>
        <div class="sim-step">
          <b>② 开放平台授权：</b>申请抖音开放平台、小红书开放平台、微信视频号/小程序开放接口 OAuth 2.0 授权，或对接企微/第三方矩阵 Webhook 网关；
        </div>
        <div class="sim-step">
          <b>③ 实时回流归因：</b>在「渠道配置与接口接入」填入 AppKey 或 Webhook 回调地址后，自动同步真实播放、评论线索与小程序归因成交。
        </div>
      </div>
    </div>

    <!-- 顶部全局获客漏斗 KPI -->
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">全渠道累计曝光</div>
        <div class="kpi-value">{{ formatNumber(summary.totalViews) }}</div>
        <div class="kpi-sub">已发布 {{ summary.publishedPosts }} 条 · 排期 {{ summary.scheduledPosts }} 条</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">捕获高意向客资</div>
        <div class="kpi-value accent">{{ formatNumber(summary.totalLeads) }}</div>
        <div class="kpi-sub">待回复线索 {{ summary.pendingReplies }} 条</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">获客转化订单</div>
        <div class="kpi-value success">{{ formatNumber(summary.totalOrders) }}</div>
        <div class="kpi-sub">来自公域视频 &amp; 私信承接</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">客资下单转化率</div>
        <div class="kpi-value brand">{{ summary.conversionRate }}%</div>
        <div class="kpi-sub">下单数 / 获客线索数</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">自动获客 GMV</div>
        <div class="kpi-value">¥{{ formatNumber(Math.round(summary.totalGmv)) }}</div>
        <div class="kpi-sub">含公域带货与私域复购</div>
      </div>
    </div>

    <!-- 多平台矩阵筛选卡片：点开抖音 / 小红书 / 视频号 / 快手 / 微信私域 -->
    <div class="channel-strip">
      <div
        class="channel-card"
        :class="{ active: activePlatform === 'all' }"
        @click="selectPlatform('all')"
      >
        <div class="ch-head">
          <span class="ch-badge all">全</span>
          <div class="ch-title">
            <div class="ch-name">全部平台</div>
            <div class="ch-account">5 大渠道统一汇总</div>
          </div>
        </div>
        <div class="ch-metrics">
          <span>作品 <b>{{ summary.totalPosts }}</b></span>
          <span>获客 <b>{{ summary.totalLeads }}</b></span>
          <span>转化 <b>{{ summary.conversionRate }}%</b></span>
        </div>
      </div>

      <div
        v-for="ch in channels"
        :key="ch.id"
        class="channel-card"
        :class="{ active: activePlatform === ch.platform }"
        @click="selectPlatform(ch.platform)"
      >
        <div class="ch-head">
          <span class="ch-badge" :class="ch.platform">{{ platformShort(ch.platform) }}</span>
          <div class="ch-title">
            <div class="ch-name">
              {{ ch.name }}
              <el-tag size="small" :type="ch.authMode === 'webhook' ? 'success' : 'info'" effect="plain">
                {{ ch.status }}
              </el-tag>
            </div>
            <div class="ch-account">{{ ch.accountName }}</div>
          </div>
        </div>
        <div class="ch-metrics">
          <span>视频 <b>{{ ch.stats.postsCount }}</b></span>
          <span>获客 <b>{{ ch.stats.leadsCount }}</b></span>
          <span>转化 <b>{{ ch.stats.conversionRate }}%</b></span>
        </div>
      </div>
    </div>

    <!-- 主工作区 Tabs -->
    <el-card class="main-card" shadow="never">
      <el-tabs v-model="activeTab" class="acq-tabs">
        <!-- Tab 1: 多平台自动发布与视频转化 -->
        <el-tab-pane name="posts">
          <template #label>
            <span>视频发布与转化漏斗 ({{ posts.length }})</span>
          </template>

          <div class="tab-toolbar">
            <div class="toolbar-left">
              <el-radio-group v-model="postStatusFilter" size="small" @change="loadPosts">
                <el-radio-button value="all">全部状态</el-radio-button>
                <el-radio-button value="已发布">已发布</el-radio-button>
                <el-radio-button value="定时排期">定时排期</el-radio-button>
              </el-radio-group>
              <span class="filter-hint" v-if="activePlatform !== 'all'">
                当前筛选平台：<b>{{ platformLabel(activePlatform) }}</b>
              </span>
            </div>
            <div class="toolbar-right">
              <el-button size="small" @click="loadAll">刷新数据</el-button>
            </div>
          </div>

          <el-table :data="posts" v-loading="loadingPosts" stripe class="acq-table">
            <el-table-column label="作品与素材" min-width="310">
              <template #default="{ row }">
                <div class="post-cell">
                  <div class="post-thumb" @click="openMediaPreview(row)">
                    <img :src="row.coverUrl || '/uploads/flow-poster-p-002-p1.jpg'" alt="cover" />
                    <span class="play-pill" v-if="row.mediaType === 'video'">▶ 视频</span>
                    <span class="play-pill poster" v-else>图文</span>
                  </div>
                  <div class="post-info">
                    <div class="post-title-row">
                      <el-tag size="small" :class="['plat-tag', row.platform]" effect="dark">
                        {{ row.platformName }}
                      </el-tag>
                      <span class="post-title" :title="row.title">{{ row.title }}</span>
                    </div>
                    <div class="post-meta">
                      关联商品：{{ row.productTitle }}
                      <span v-if="row.publishedAt"> · 发布于 {{ row.publishedAt }}</span>
                      <span v-else-if="row.scheduledAt"> · 排期 {{ row.scheduledAt }}</span>
                    </div>
                    <div class="post-hook" v-if="row.pinnedComment">
                      置顶钩子：{{ row.pinnedComment }}
                    </div>
                  </div>
                </div>
              </template>
            </el-table-column>

            <el-table-column label="发布状态" width="110" align="center">
              <template #default="{ row }">
                <el-tag :type="row.status === '已发布' ? 'success' : 'warning'" size="small">
                  {{ row.status }}
                </el-tag>
              </template>
            </el-table-column>

            <el-table-column label="曝光 / 互动" width="130">
              <template #default="{ row }">
                <div class="num-main">{{ formatNumber(row.views) }} 播放</div>
                <div class="num-sub">赞 {{ formatNumber(row.likes) }} · 评 {{ row.commentsCount }}</div>
              </template>
            </el-table-column>

            <el-table-column label="获客 / 下单" width="130">
              <template #default="{ row }">
                <div class="num-main accent">{{ row.leadsCount }} 位客资</div>
                <div class="num-sub success">{{ row.ordersCount }} 单 · ¥{{ formatNumber(Math.round(row.gmv)) }}</div>
              </template>
            </el-table-column>

            <el-table-column label="下单转化率" width="150">
              <template #default="{ row }">
                <div class="cvr-box">
                  <div class="cvr-val">{{ row.leadConversionRate }}%</div>
                  <el-progress
                    :percentage="Math.min(100, Math.round(row.leadConversionRate * 2.5))"
                    :stroke-width="6"
                    :show-text="false"
                    :color="row.leadConversionRate >= 18 ? '#12b76a' : '#2563eb'"
                  />
                  <div class="num-sub">播单比 {{ row.viewConversionRate }}%</div>
                </div>
              </template>
            </el-table-column>

            <el-table-column label="操作" width="230" fixed="right">
              <template #default="{ row }">
                <div class="row-actions">
                  <el-button
                    v-if="row.status !== '已发布'"
                    type="primary"
                    link
                    size="small"
                    @click="handlePublishNow(row)"
                  >
                    立即发布
                  </el-button>
                  <el-button
                    type="primary"
                    link
                    size="small"
                    @click="handleSimulateTraffic(row)"
                  >
                    同步最新数据
                  </el-button>
                  <el-button link size="small" @click="jumpToPostLeads(row)">
                    看评论
                  </el-button>
                  <el-button link size="small" @click="copyPublishPack(row)">
                    复制发布包
                  </el-button>
                  <el-button type="danger" link size="small" @click="handleDeletePost(row)">
                    删除
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <!-- Tab 2: 公域评论捕获与 AI 获客沟通 -->
        <el-tab-pane name="leads">
          <template #label>
            <span>公域评论与 AI 获客沟通 ({{ leads.length }})</span>
          </template>

          <div class="tab-toolbar">
            <div class="toolbar-left">
              <el-radio-group v-model="leadIntentFilter" size="small" @change="loadLeads">
                <el-radio-button value="all">全部意向</el-radio-button>
                <el-radio-button value="高意向">高意向</el-radio-button>
                <el-radio-button value="中意向">中意向</el-radio-button>
              </el-radio-group>
              <el-select v-model="leadStatusFilter" size="small" style="width: 130px" @change="loadLeads">
                <el-option label="全部回复状态" value="all" />
                <el-option label="待回复" value="待回复" />
                <el-option label="AI已自动回复" value="AI已自动回复" />
                <el-option label="人工已回复" value="人工已回复" />
                <el-option label="已转下单" value="已转下单" />
              </el-select>
              <el-tag v-if="filterPostId" closable size="small" @close="clearPostFilter">
                已筛选作品：{{ filterPostTitle }}
              </el-tag>
            </div>
            <div class="toolbar-right">
              <el-button size="small" type="primary" plain @click="importDialogVisible = true">
                + 导入客户评论
              </el-button>
            </div>
          </div>

          <div class="leads-list" v-loading="loadingLeads">
            <el-empty v-if="!leads.length" description="暂无匹配的客户评论线索" />
            <div v-for="lead in leads" :key="lead.id" class="lead-card">
              <div class="lead-top">
                <div class="lead-user">
                  <el-tag size="small" :class="['plat-tag', lead.platform]" effect="dark">
                    {{ lead.platformName }}
                  </el-tag>
                  <span class="lead-name">{{ lead.customerName }}</span>
                  <span class="lead-source">{{ lead.sourceType }}</span>
                  <el-tag
                    size="small"
                    :type="lead.intentLevel === '高意向' ? 'danger' : lead.intentLevel === '中意向' ? 'warning' : 'info'"
                  >
                    {{ lead.intentLevel }}
                  </el-tag>
                  <el-tag v-for="tag in lead.intentTags" :key="tag" size="small" effect="plain">
                    {{ tag }}
                  </el-tag>
                </div>
                <div class="lead-status">
                  <el-tag
                    size="small"
                    :type="
                      lead.replyStatus === '已转下单'
                        ? 'success'
                        : lead.replyStatus === '待回复'
                          ? 'warning'
                          : 'primary'
                    "
                  >
                    {{ lead.replyStatus }}
                    <span v-if="lead.replyStatus === '已转下单' && lead.orderAmount">
                      · ¥{{ lead.orderAmount }}
                    </span>
                  </el-tag>
                  <span class="lead-time">{{ lead.createdAt }}</span>
                </div>
              </div>

              <div class="lead-comment">“{{ lead.commentText }}”</div>
              <div class="lead-context">
                关联商品：<b>{{ lead.productTitle }}</b>
                <span v-if="lead.postTitle"> · 来源作品：{{ lead.postTitle }}</span>
              </div>

              <div class="lead-reply-box">
                <div class="reply-controls">
                  <span class="reply-label">AI 获客回复副驾驶：</span>
                  <el-button
                    v-for="st in ['种草解答', '促单逼单', '安全引流'] as const"
                    :key="st"
                    size="small"
                    :type="lead.replyStyle === st && lead.aiReply ? 'primary' : 'default'"
                    plain
                    :loading="replyLoadingId === lead.id + st"
                    @click="handleGenerateReply(lead, st)"
                  >
                    生成{{ st }}
                  </el-button>
                </div>
                <el-input
                  v-model="lead.aiReply"
                  type="textarea"
                  :rows="2"
                  placeholder="点击上方按钮一键生成防敏高转化回复，也可手动微调后复制/发送"
                />
                <div class="reply-actions">
                  <el-button size="small" @click="copyReplyAndMark(lead, '人工已回复')">
                    复制回复并标记已回
                  </el-button>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    @click="copyReplyAndMark(lead, 'AI已自动回复')"
                  >
                    AI 自动发送回复
                  </el-button>
                  <el-button
                    v-if="lead.replyStatus !== '已转下单'"
                    size="small"
                    type="success"
                    @click="markLeadConverted(lead)"
                  >
                    标记已转下单（回写转化率）
                  </el-button>
                </div>
              </div>
            </div>
          </div>
        </el-tab-pane>

        <!-- Tab 3: 渠道配置与接口接入 -->
        <el-tab-pane name="channels">
          <template #label>
            <span>渠道配置与接口接入</span>
          </template>

          <div class="channels-config-grid">
            <div v-for="ch in channels" :key="ch.id" class="cfg-card">
              <div class="cfg-head">
                <div class="cfg-title">
                  <span class="ch-badge" :class="ch.platform">{{ platformShort(ch.platform) }}</span>
                  <div>
                    <div class="ch-name">{{ ch.name }}</div>
                    <div class="ch-account">粉丝 {{ formatNumber(ch.followers) }} · {{ ch.status }}</div>
                  </div>
                </div>
              </div>

              <el-form label-position="top" size="small" class="cfg-form">
                <el-form-item label="展示账号名">
                  <el-input v-model="ch.accountName" />
                </el-form-item>
                <el-form-item label="接入模式">
                  <el-select v-model="ch.authMode" style="width: 100%">
                    <el-option label="本地演示模式（免授权）" value="preview_sim" />
                    <el-option label="Webhook 回调模式（Dify / n8n / 矩阵工具）" value="webhook" />
                    <el-option label="官方开放平台 API（OAuth 2.0）" value="official_api" />
                  </el-select>
                </el-form-item>
                <el-form-item label="预留 Webhook 地址（可选）">
                  <el-input v-model="ch.webhookUrl" placeholder="https://your-dify-or-webhook/publish" />
                </el-form-item>
                <div class="cfg-switches">
                  <el-switch v-model="ch.autoPublishEnabled" active-text="自动发布" />
                  <el-switch v-model="ch.autoReplyEnabled" active-text="AI自动回评" />
                </div>
                <el-button type="primary" size="small" style="margin-top: 10px" @click="saveChannel(ch)">
                  保存渠道配置
                </el-button>
              </el-form>
            </div>
          </div>

          <!-- 外部私信/评论 Webhook 联调测试区 -->
          <div class="webhook-lab">
            <div class="lab-head">
              <div>
                <div class="lab-title">外部评论 / 私信 Webhook 接口联调测试</div>
                <div class="lab-desc">
                  回调地址：<code>POST /api/acquisition/inbound-webhook</code> —— 对接抖音企业号、小红书专业号、微信小程序或 Dify 工作流时，外部评论推送至此即可自动意图识别并生成回复。
                </div>
              </div>
            </div>
            <div class="lab-form">
              <el-select v-model="webhookTest.platform" style="width: 130px">
                <el-option v-for="ch in channels" :key="ch.platform" :label="ch.name" :value="ch.platform" />
              </el-select>
              <el-input
                v-model="webhookTest.customerName"
                placeholder="访客昵称"
                style="width: 140px"
              />
              <el-input
                v-model="webhookTest.commentText"
                placeholder="输入一条外部客户评论，如：这个保温杯多少钱？今天拍什么时候发？"
                style="flex: 1"
              />
              <el-button type="primary" :loading="webhookTesting" @click="testInboundWebhook">
                发送 Webhook 测试请求
              </el-button>
            </div>
            <div v-if="webhookResult" class="lab-result">
              <div class="lab-res-title">
                接口返回成功：识别为 <b>{{ webhookResult.lead.intentLevel }}</b>
                （{{ webhookResult.lead.intentTags.join(' / ') }}）·
                状态：<b>{{ webhookResult.lead.replyStatus }}</b>
              </div>
              <div class="lab-res-reply">AI 建议回复：{{ webhookResult.suggestedReply }}</div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <!-- 新建多平台自动发布弹窗 -->
    <el-dialog v-model="createDialogVisible" title="新建多平台自动获客发布任务" width="640px">
      <el-form label-position="top" size="default">
        <el-form-item label="选择目标发布平台（支持一键多平台分发）">
          <el-checkbox-group v-model="createForm.platforms">
            <el-checkbox value="douyin">抖音</el-checkbox>
            <el-checkbox value="xiaohongshu">小红书</el-checkbox>
            <el-checkbox value="video_account">微信视频号</el-checkbox>
            <el-checkbox value="kuaishou">快手</el-checkbox>
            <el-checkbox value="wechat_private">微信私域</el-checkbox>
          </el-checkbox-group>
        </el-form-item>

        <el-row :gutter="14">
          <el-col :span="12">
            <el-form-item label="关联商品">
              <el-select v-model="createForm.productId" style="width: 100%" placeholder="选择商品" @change="onPickProduct">
                <el-option v-for="p in products" :key="p.id" :label="`${p.title} (¥${p.price})`" :value="p.id" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="素材类型与发布方式">
              <div style="display: flex; gap: 8px; width: 100%">
                <el-select v-model="createForm.mediaType" style="width: 110px">
                  <el-option label="短视频" value="video" />
                  <el-option label="爆款海报" value="poster" />
                </el-select>
                <el-select v-model="createForm.publishMode" style="flex: 1">
                  <el-option label="立即自动发布" value="instant" />
                  <el-option label="定时自动排期" value="auto_schedule" />
                  <el-option label="Webhook 投递" value="webhook" />
                </el-select>
              </div>
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item v-if="createForm.publishMode === 'auto_schedule'" label="定时发布时间">
          <el-input v-model="createForm.scheduledAt" placeholder="例如：2027-01-02 18:30" />
        </el-form-item>

        <el-form-item label="爆款发布标题">
          <el-input v-model="createForm.title" placeholder="例如：还在花199买大牌？源头仓实测316保温杯太狠了！" />
        </el-form-item>

        <el-form-item label="正文文案">
          <el-input v-model="createForm.caption" type="textarea" :rows="3" placeholder="输入种草正文或口播摘要" />
        </el-form-item>

        <el-row :gutter="14">
          <el-col :span="12">
            <el-form-item label="话题标签">
              <el-input v-model="createForm.hashtags" placeholder="#源头好物 #云库存优选" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="评论区置顶引流钩子">
              <el-input v-model="createForm.pinnedComment" placeholder="同款放左下角橱窗，拍下送运费险！" />
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>
      <template #footer>
        <el-button @click="createDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="creatingPost" @click="submitCreatePost">
          提交自动发布
        </el-button>
      </template>
    </el-dialog>

    <!-- 导入平台评论弹窗 -->
    <el-dialog v-model="importDialogVisible" title="导入各平台客户评论（自动识别意向 &amp; 生成回复）" width="580px">
      <el-form label-position="top">
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="评论来源平台">
              <el-select v-model="importForm.platform" style="width: 100%">
                <el-option v-for="ch in channels" :key="ch.platform" :label="ch.name" :value="ch.platform" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="关联商品">
              <el-select v-model="importForm.productId" style="width: 100%" placeholder="选择商品">
                <el-option v-for="p in products" :key="p.id" :label="p.title" :value="p.id" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="粘贴评论内容（每行一条，支持 `昵称: 评论` 格式）">
          <el-input
            v-model="importForm.rawText"
            type="textarea"
            :rows="6"
            placeholder="例如：
小陈同学: 这个保温杯多少钱？装咖啡会不会串味？
爱露营的杰克: 求链接！今天下单几天能到广东？"
          />
        </el-form-item>
        <el-checkbox v-model="importForm.autoGenerateReply">导入后立即为每条评论预生成 AI 获客回复</el-checkbox>
      </el-form>
      <template #footer>
        <el-button @click="importDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="importingLeads" @click="submitImportLeads">
          立即导入并分析意向
        </el-button>
      </template>
    </el-dialog>

    <!-- 视频/海报预览弹窗 -->
    <el-dialog v-model="previewVisible" :title="previewPost?.title || '素材预览'" width="520px" destroy-on-close>
      <div class="media-preview-box" v-if="previewPost">
        <video
          v-if="previewPost.mediaType === 'video'"
          :src="previewPost.mediaUrl"
          controls
          autoplay
          class="preview-video"
        />
        <img v-else :src="previewPost.mediaUrl || previewPost.coverUrl" class="preview-img" alt="poster" />
        <div class="preview-meta">
          <div><b>正文：</b>{{ previewPost.caption }}</div>
          <div style="margin-top: 6px"><b>标签：</b>{{ previewPost.hashtags }}</div>
          <div style="margin-top: 6px" v-if="previewPost.externalPostUrl">
            <b>预览追踪链接：</b><code>{{ previewPost.externalPostUrl }}</code>
          </div>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import PageHeader from '@/components/PageHeader.vue'
import { request } from '@/api/client'

interface ChannelStats {
  postsCount: number
  publishedCount: number
  scheduledCount: number
  views: number
  leadsCount: number
  ordersCount: number
  gmv: number
  conversionRate: number
  pendingLeads: number
}

interface AcquisitionChannelItem {
  id: string
  platform: string
  name: string
  accountName: string
  accountId: string
  authMode: 'preview_sim' | 'webhook' | 'official_api'
  webhookUrl: string
  autoPublishEnabled: boolean
  autoReplyEnabled: boolean
  status: string
  followers: number
  notes: string
  stats: ChannelStats
}

interface AcquisitionPostItem {
  id: string
  platform: string
  platformName: string
  productId: string
  productTitle: string
  mediaType: 'video' | 'poster' | 'article'
  title: string
  caption: string
  hashtags: string
  pinnedComment: string
  mediaUrl: string
  coverUrl: string
  publishMode: string
  status: string
  scheduledAt: string
  publishedAt: string
  externalPostUrl: string
  views: number
  likes: number
  commentsCount: number
  leadsCount: number
  ordersCount: number
  gmv: number
  leadConversionRate: number
  viewConversionRate: number
}

interface AcquisitionLeadItem {
  id: string
  platform: string
  platformName: string
  postId: string
  postTitle: string
  productId: string
  productTitle: string
  customerName: string
  customerHandle: string
  sourceType: string
  commentText: string
  intentLevel: string
  intentTags: string[]
  aiReply: string
  replyStyle: string
  replyStatus: string
  orderAmount: number
  createdAt: string
}

interface SimpleProduct {
  id: string
  title: string
  price: number
  image?: string
}

const route = useRoute()

const summary = reactive({
  totalPosts: 0,
  publishedPosts: 0,
  scheduledPosts: 0,
  totalViews: 0,
  totalLeads: 0,
  totalOrders: 0,
  totalGmv: 0,
  conversionRate: 0,
  pendingReplies: 0,
})

const channels = ref<AcquisitionChannelItem[]>([])
const posts = ref<AcquisitionPostItem[]>([])
const leads = ref<AcquisitionLeadItem[]>([])
const products = ref<SimpleProduct[]>([])

const activePlatform = ref<string>('all')
const activeTab = ref<string>('posts')
const postStatusFilter = ref<string>('all')
const leadIntentFilter = ref<string>('all')
const leadStatusFilter = ref<string>('all')
const filterPostId = ref<string>('')
const filterPostTitle = ref<string>('')

const loadingPosts = ref(false)
const loadingLeads = ref(false)
const replyLoadingId = ref('')

const createDialogVisible = ref(false)
const creatingPost = ref(false)
const createForm = reactive({
  platforms: ['douyin', 'xiaohongshu'] as string[],
  productId: '',
  productTitle: '',
  mediaType: 'video' as 'video' | 'poster' | 'article',
  publishMode: 'instant' as 'instant' | 'auto_schedule' | 'webhook',
  scheduledAt: '',
  title: '',
  caption: '',
  hashtags: '#源头好物 #云库存优选 #性价比推荐',
  pinnedComment: '同款源头直发链接已放左下角橱窗，拍下送运费险！',
  mediaUrl: '/media/flow-video-p-002.mp4',
  coverUrl: '/uploads/flow-poster-p-002-p1.jpg',
})

const importDialogVisible = ref(false)
const importingLeads = ref(false)
const importForm = reactive({
  platform: 'douyin',
  productId: '',
  rawText: '',
  autoGenerateReply: true,
})

const previewVisible = ref(false)
const previewPost = ref<AcquisitionPostItem | null>(null)

const webhookTesting = ref(false)
const webhookTest = reactive({
  platform: 'douyin',
  customerName: '抖音潜客小张',
  commentText: '这个保温杯多少钱？装咖啡会不会串味？求发个链接！',
})
const webhookResult = ref<{ lead: AcquisitionLeadItem; suggestedReply: string; autoReplied: boolean } | null>(null)

function formatNumber(n: number) {
  return Number(n || 0).toLocaleString('zh-CN')
}

function platformShort(p: string) {
  const map: Record<string, string> = {
    douyin: '抖',
    xiaohongshu: '红',
    video_account: '视',
    kuaishou: '快',
    wechat_private: '私',
  }
  return map[p] || '渠'
}

function platformLabel(p: string) {
  return channels.value.find((c) => c.platform === p)?.name || p
}

async function loadOverview() {
  const data = await request<{ summary: typeof summary; channels: AcquisitionChannelItem[] }>('/acquisition/overview')
  Object.assign(summary, data.summary)
  channels.value = data.channels || []
}

async function loadPosts() {
  loadingPosts.value = true
  try {
    const qs = new URLSearchParams()
    if (activePlatform.value !== 'all') qs.set('platform', activePlatform.value)
    if (postStatusFilter.value !== 'all') qs.set('status', postStatusFilter.value)
    const data = await request<{ items: AcquisitionPostItem[] }>(`/acquisition/posts?${qs.toString()}`)
    posts.value = data.items || []
  } finally {
    loadingPosts.value = false
  }
}

async function loadLeads() {
  loadingLeads.value = true
  try {
    const qs = new URLSearchParams()
    if (activePlatform.value !== 'all') qs.set('platform', activePlatform.value)
    if (leadIntentFilter.value !== 'all') qs.set('intentLevel', leadIntentFilter.value)
    if (leadStatusFilter.value !== 'all') qs.set('replyStatus', leadStatusFilter.value)
    if (filterPostId.value) qs.set('postId', filterPostId.value)
    const data = await request<{ items: AcquisitionLeadItem[] }>(`/acquisition/leads?${qs.toString()}`)
    leads.value = data.items || []
  } finally {
    loadingLeads.value = false
  }
}

async function loadProducts() {
  try {
    const data = await request<{ items?: SimpleProduct[] } | SimpleProduct[]>('/products')
    const list = Array.isArray(data) ? data : data.items || []
    products.value = list
    if (!createForm.productId && list.length) {
      createForm.productId = list[0].id
      createForm.productTitle = list[0].title
      importForm.productId = list[0].id
    }
  } catch {
    // 忽略商品加载失败
  }
}

async function loadAll() {
  try {
    await Promise.all([loadOverview(), loadPosts(), loadLeads()])
  } catch (err: any) {
    ElMessage.error(err?.message || '加载自动获客数据失败，请确认后端服务已启动')
  }
}

function selectPlatform(platform: string) {
  activePlatform.value = platform
  filterPostId.value = ''
  filterPostTitle.value = ''
  loadPosts()
  loadLeads()
}

function openCreateDialog(prefill?: Partial<typeof createForm>) {
  if (prefill) {
    Object.assign(createForm, prefill)
  } else if (!createForm.title && products.value.length) {
    const p = products.value.find((x) => x.id === createForm.productId) || products.value[0]
    createForm.title = `源头仓实测！这款${p.title.slice(0, 14)}只要¥${p.price}，性价比太狠了`
    createForm.caption = `实拍对比测评，${p.title}用料扎实、支持7天无理由退换，今天下单优先发货！`
  }
  createDialogVisible.value = true
}

function onPickProduct(pid: string) {
  const p = products.value.find((x) => x.id === pid)
  if (p) {
    createForm.productTitle = p.title
    if (p.image) createForm.coverUrl = p.image
  }
}

async function submitCreatePost() {
  if (!createForm.title.trim()) {
    ElMessage.warning('请填写发布标题')
    return
  }
  if (!createForm.platforms.length) {
    ElMessage.warning('请至少选择一个发布平台')
    return
  }
  creatingPost.value = true
  try {
    const res = await request<{ count: number; compliance?: { passed: boolean; issues: string[] } }>(
      '/acquisition/posts',
      {
        method: 'POST',
        body: JSON.stringify(createForm),
      },
    )
    createDialogVisible.value = false
    ElMessage.success(`已成功推送至 ${res.count} 个平台获客队列`)
    await loadAll()
  } catch (err: any) {
    ElMessage.error(err?.message || '创建发布任务失败')
  } finally {
    creatingPost.value = false
  }
}

async function handlePublishNow(row: AcquisitionPostItem) {
  try {
    await request(`/acquisition/posts/${row.id}/publish-now`, { method: 'POST' })
    ElMessage.success(`已触发 ${row.platformName} 自动发布，并开启流量与转化追踪`)
    await loadAll()
  } catch (err: any) {
    ElMessage.error(err?.message || '发布失败')
  }
}

async function handleSimulateTraffic(row: AcquisitionPostItem) {
  try {
    const res = await request<{ growth: { addedViews: number; addedLeads: number; addedOrders: number } }>(
      `/acquisition/posts/${row.id}/simulate-traffic`,
      { method: 'POST' },
    )
    ElMessage.success(
      `已同步最新数据：+${res.growth.addedViews} 曝光，+${res.growth.addedLeads} 获客，+${res.growth.addedOrders} 转化订单，并抓回 1 条新评论`,
    )
    await loadAll()
  } catch (err: any) {
    ElMessage.error(err?.message || '同步最新数据失败')
  }
}

async function handleDeletePost(row: AcquisitionPostItem) {
  try {
    await ElMessageBox.confirm(`确认删除「${row.title}」这条发布记录吗？`, '删除确认', { type: 'warning' })
    await request(`/acquisition/posts/${row.id}`, { method: 'DELETE' })
    ElMessage.success('已删除')
    await loadAll()
  } catch {
    // 取消或报错
  }
}

function jumpToPostLeads(row: AcquisitionPostItem) {
  filterPostId.value = row.id
  filterPostTitle.value = row.title
  activeTab.value = 'leads'
  loadLeads()
}

function clearPostFilter() {
  filterPostId.value = ''
  filterPostTitle.value = ''
  loadLeads()
}

async function copyPublishPack(row: AcquisitionPostItem) {
  const pack = [
    `【目标平台】${row.platformName}`,
    `【爆款标题】${row.title}`,
    `【正文文案】${row.caption}`,
    `【话题标签】${row.hashtags}`,
    `【评论区置顶钩子】${row.pinnedComment}`,
    `【素材地址】${window.location.origin}${row.mediaUrl}`,
  ].join('\n')
  try {
    await navigator.clipboard.writeText(pack)
    ElMessage.success('已复制完整发布包，可直接粘贴到创作者中心定时发布')
  } catch {
    ElMessage.info('请手动复制该条素材信息')
  }
}

function openMediaPreview(row: AcquisitionPostItem) {
  previewPost.value = row
  previewVisible.value = true
}

async function submitImportLeads() {
  if (!importForm.rawText.trim()) {
    ElMessage.warning('请粘贴至少一条客户评论')
    return
  }
  importingLeads.value = true
  try {
    const res = await request<{ imported: number }>('/acquisition/leads/import', {
      method: 'POST',
      body: JSON.stringify(importForm),
    })
    importDialogVisible.value = false
    importForm.rawText = ''
    activeTab.value = 'leads'
    ElMessage.success(`成功导入 ${res.imported} 条客户评论，并完成意向识别`)
    await loadAll()
  } catch (err: any) {
    ElMessage.error(err?.message || '导入失败')
  } finally {
    importingLeads.value = false
  }
}

async function handleGenerateReply(lead: AcquisitionLeadItem, style: '种草解答' | '促单逼单' | '安全引流') {
  replyLoadingId.value = lead.id + style
  try {
    const res = await request<{ lead: AcquisitionLeadItem }>(`/acquisition/leads/${lead.id}/ai-reply`, {
      method: 'POST',
      body: JSON.stringify({ style, markSent: false }),
    })
    lead.aiReply = res.lead.aiReply
    lead.replyStyle = res.lead.replyStyle
    ElMessage.success(`已生成「${style}」合规话术`)
  } catch (err: any) {
    ElMessage.error(err?.message || '生成回复失败')
  } finally {
    replyLoadingId.value = ''
  }
}

async function copyReplyAndMark(lead: AcquisitionLeadItem, nextStatus: 'AI已自动回复' | '人工已回复') {
  if (!lead.aiReply?.trim()) {
    ElMessage.warning('请先点击上方按钮生成 AI 回复或手动输入回复内容')
    return
  }
  try {
    await navigator.clipboard.writeText(lead.aiReply)
  } catch {
    // 忽略剪贴板权限限制
  }
  try {
    await request(`/acquisition/leads/${lead.id}/status`, {
      method: 'PATCH',
      body: JSON.stringify({ replyStatus: nextStatus, aiReply: lead.aiReply }),
    })
    lead.replyStatus = nextStatus
    ElMessage.success(nextStatus === 'AI已自动回复' ? '已通过 AI 自动发送回复' : '已复制回复并标记为已回复')
    await loadOverview()
  } catch (err: any) {
    ElMessage.error(err?.message || '更新状态失败')
  }
}

async function markLeadConverted(lead: AcquisitionLeadItem) {
  try {
    const updated = await request<AcquisitionLeadItem>(`/acquisition/leads/${lead.id}/status`, {
      method: 'PATCH',
      body: JSON.stringify({ replyStatus: '已转下单', aiReply: lead.aiReply }),
    })
    lead.replyStatus = updated.replyStatus
    lead.orderAmount = updated.orderAmount
    ElMessage.success(`已标记成交 ¥${updated.orderAmount}，对应视频转化率已自动更新！`)
    await loadAll()
  } catch (err: any) {
    ElMessage.error(err?.message || '标记成交失败')
  }
}

async function saveChannel(ch: AcquisitionChannelItem) {
  try {
    const updated = await request<AcquisitionChannelItem>(`/acquisition/channels/${ch.id}`, {
      method: 'PUT',
      body: JSON.stringify({
        accountName: ch.accountName,
        authMode: ch.authMode,
        webhookUrl: ch.webhookUrl,
        autoPublishEnabled: ch.autoPublishEnabled,
        autoReplyEnabled: ch.autoReplyEnabled,
      }),
    })
    Object.assign(ch, updated)
    ElMessage.success(`${ch.name} 渠道配置已保存`)
  } catch (err: any) {
    ElMessage.error(err?.message || '保存渠道配置失败')
  }
}

async function testInboundWebhook() {
  if (!webhookTest.commentText.trim()) {
    ElMessage.warning('请输入测试评论内容')
    return
  }
  webhookTesting.value = true
  try {
    const res = await request<{ lead: AcquisitionLeadItem; suggestedReply: string; autoReplied: boolean }>(
      '/acquisition/inbound-webhook',
      {
        method: 'POST',
        body: JSON.stringify({
          platform: webhookTest.platform,
          customerName: webhookTest.customerName,
          commentText: webhookTest.commentText,
          sourceType: '私信咨询',
        }),
      },
    )
    webhookResult.value = res
    ElMessage.success('Webhook 接入测试成功，线索已实时写入公域评论池！')
    await loadAll()
  } catch (err: any) {
    ElMessage.error(err?.message || 'Webhook 测试失败')
  } finally {
    webhookTesting.value = false
  }
}

async function handleResetDemo() {
  try {
    await request('/acquisition/reset-demo', { method: 'POST' })
    ElMessage.success('已重置多平台自动获客演示数据')
    await loadAll()
  } catch (err: any) {
    ElMessage.error(err?.message || '重置失败')
  }
}

onMounted(async () => {
  await Promise.all([loadProducts(), loadAll()])
  // 支持从 AI 海报工厂 / 视频工厂带参数跳转预填发布弹窗
  if (route.query.prefill === '1') {
    openCreateDialog({
      productId: String(route.query.productId || createForm.productId),
      productTitle: String(route.query.productTitle || createForm.productTitle),
      title: String(route.query.title || ''),
      caption: String(route.query.caption || ''),
      mediaType: (String(route.query.mediaType || 'poster') as 'video' | 'poster' | 'article'),
      mediaUrl: String(route.query.mediaUrl || createForm.mediaUrl),
      coverUrl: String(route.query.coverUrl || createForm.coverUrl),
    })
  }
})
</script>

<style scoped>
.sim-notice-banner {
  background: linear-gradient(135deg, rgba(254, 249, 195, 0.55), rgba(239, 246, 255, 0.72));
  border: 1px solid rgba(245, 158, 11, 0.28);
  border-radius: 14px;
  padding: 12px 16px;
  margin-bottom: 16px;
}

.sim-notice-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.sim-notice-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.sim-notice-steps {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--text-2);
}

.sim-step {
  background: rgba(255, 255, 255, 0.65);
  border-radius: 10px;
  padding: 8px 10px;
  border: 1px solid rgba(148, 163, 184, 0.18);
}

.sim-step b {
  color: var(--text);
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 16px;
}

.kpi-card {
  background: var(--glass-card);
  backdrop-filter: blur(18px);
  border: 1px solid var(--glass-border);
  border-radius: 16px;
  padding: 16px 18px;
}

.kpi-label {
  font-size: 12.5px;
  color: var(--muted);
}

.kpi-value {
  font-size: 26px;
  font-weight: 720;
  color: var(--text);
  margin: 6px 0 4px;
  letter-spacing: -0.5px;
}

.kpi-value.accent { color: #f97316; }
.kpi-value.success { color: #12b76a; }
.kpi-value.brand { color: var(--brand); }

.kpi-sub {
  font-size: 11.5px;
  color: var(--muted);
}

.channel-strip {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}

.channel-card {
  background: var(--glass-card);
  border: 1px solid var(--glass-border);
  border-radius: 14px;
  padding: 13px 14px;
  cursor: pointer;
  transition: transform 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}

.channel-card:hover {
  transform: translateY(-2px);
  border-color: var(--brand);
}

.channel-card.active {
  border-color: var(--brand);
  box-shadow: 0 8px 20px -10px rgba(37, 99, 235, 0.45);
  background: var(--glass-active-bg);
}

.ch-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.ch-badge {
  width: 32px;
  height: 32px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  color: #fff;
  font-weight: 700;
  font-size: 13px;
  flex: none;
}

.ch-badge.all { background: linear-gradient(135deg, #3b82f6, #1d4ed8); }
.ch-badge.douyin { background: linear-gradient(135deg, #111827, #374151); }
.ch-badge.xiaohongshu { background: linear-gradient(135deg, #ff2442, #e11d48); }
.ch-badge.video_account { background: linear-gradient(135deg, #f59e0b, #ea580c); }
.ch-badge.kuaishou { background: linear-gradient(135deg, #fb923c, #f97316); }
.ch-badge.wechat_private { background: linear-gradient(135deg, #10b981, #059669); }

.ch-title { min-width: 0; flex: 1; }
.ch-name {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--text);
  display: flex;
  align-items: center;
  gap: 6px;
}
.ch-account {
  font-size: 11.5px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  margin-top: 2px;
}

.ch-metrics {
  display: flex;
  justify-content: space-between;
  font-size: 11.5px;
  color: var(--text-2);
}

.ch-metrics b { color: var(--text); font-weight: 650; }

.main-card {
  border-radius: 18px;
  border: 1px solid var(--glass-border);
  background: var(--glass-card);
}

.tab-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.toolbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.filter-hint { font-size: 12.5px; color: var(--muted); }

.post-cell {
  display: flex;
  gap: 12px;
  align-items: center;
}

.post-thumb {
  position: relative;
  width: 68px;
  height: 86px;
  border-radius: 10px;
  overflow: hidden;
  flex: none;
  cursor: pointer;
  background: #0f172a;
}

.post-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.play-pill {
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

.post-info { min-width: 0; flex: 1; }
.post-title-row { display: flex; align-items: center; gap: 6px; }
.post-title {
  font-weight: 620;
  font-size: 13.5px;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.post-meta { font-size: 12px; color: var(--muted); margin-top: 4px; }
.post-hook {
  font-size: 11.5px;
  color: var(--brand);
  margin-top: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plat-tag { border: none; }
.plat-tag.douyin { background: #1f2937; }
.plat-tag.xiaohongshu { background: #e11d48; }
.plat-tag.video_account { background: #ea580c; }
.plat-tag.kuaishou { background: #f97316; }
.plat-tag.wechat_private { background: #059669; }

.num-main { font-size: 13.5px; font-weight: 650; color: var(--text); }
.num-main.accent { color: #f97316; }
.num-sub { font-size: 11.5px; color: var(--muted); margin-top: 3px; }
.num-sub.success { color: #12b76a; font-weight: 550; }

.cvr-box { display: flex; flex-direction: column; gap: 4px; }
.cvr-val { font-size: 14px; font-weight: 700; color: var(--brand); }

.row-actions { display: flex; flex-wrap: wrap; gap: 6px; }

.leads-list { display: flex; flex-direction: column; gap: 12px; }
.lead-card {
  border: 1px solid var(--glass-border);
  border-radius: 14px;
  padding: 14px 16px;
  background: var(--glass-pill);
}
.lead-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.lead-user { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.lead-name { font-weight: 650; font-size: 14px; color: var(--text); }
.lead-source { font-size: 12px; color: var(--muted); }
.lead-status { display: flex; align-items: center; gap: 10px; }
.lead-time { font-size: 12px; color: var(--muted); }

.lead-comment {
  margin: 10px 0 6px;
  font-size: 14px;
  font-weight: 550;
  color: var(--text);
  line-height: 1.5;
}
.lead-context { font-size: 12px; color: var(--muted); margin-bottom: 10px; }

.lead-reply-box {
  background: var(--glass-card);
  border: 1px solid var(--glass-border);
  border-radius: 12px;
  padding: 10px 12px;
}
.reply-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.reply-label { font-size: 12.5px; font-weight: 600; color: var(--text-2); }
.reply-actions {
  display: flex;
  gap: 8px;
  margin-top: 8px;
  flex-wrap: wrap;
}

.channels-config-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 20px;
}

.cfg-card {
  border: 1px solid var(--glass-border);
  border-radius: 14px;
  padding: 16px;
  background: var(--glass-pill);
}
.cfg-head { margin-bottom: 12px; }
.cfg-title { display: flex; align-items: center; gap: 10px; }
.cfg-switches { display: flex; gap: 16px; margin-top: 4px; }

.webhook-lab {
  border: 1px dashed var(--brand);
  border-radius: 14px;
  padding: 16px;
  background: var(--glass-active-bg);
}
.lab-title { font-weight: 650; font-size: 14px; color: var(--text); }
.lab-desc { font-size: 12.5px; color: var(--text-2); margin: 4px 0 12px; }
.lab-form { display: flex; gap: 10px; flex-wrap: wrap; }
.lab-result {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--glass-card);
  font-size: 13px;
}
.lab-res-reply { margin-top: 6px; color: var(--brand); font-weight: 550; }

.media-preview-box { display: flex; flex-direction: column; gap: 12px; align-items: center; }
.preview-video { width: 100%; max-height: 460px; border-radius: 12px; background: #000; }
.preview-img { width: 100%; max-height: 460px; object-fit: contain; border-radius: 12px; }
.preview-meta { width: 100%; font-size: 13px; color: var(--text-2); line-height: 1.6; }

@media (max-width: 1280px) {
  .kpi-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .channel-strip { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .channels-config-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
