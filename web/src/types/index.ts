/** 全局领域类型：页面与 Mock/真实 API 共用，后端就绪后据此生成 OpenAPI 客户端 */

export type Platform = '拼多多' | '1688' | '微信公众号' | '今日头条' | '知乎' | '小红书' | '抖音'
export type AssetFormat = '图文笔记' | '短视频脚本' | '长图文'
export type IndexStatus = '已索引' | '索引中' | '未索引' | '失败'

/** 商品 */
export interface Product {
  id: string
  title: string
  image: string
  platform: Platform
  price: number
  cost: number
  stock: number
  sales: number
  status: '在售' | '下架'
  source: 'API 采集' | '表格导入' | '手动录入'
  description?: string
  /** 外部平台唯一键（如 1688 产品ID），手动录入的商品为空 */
  externalId?: string
  /** 货源链接（1688 详情页） */
  sourceUrl?: string
  supplier?: string
}

/** Excel 导入：预览（只解析不落库） */
export interface ImportPreviewRow {
  rowNo: number
  title: string
  externalId: string
  sourceUrl: string
  imageUrl: string
  cost: number
  stock: number | null
  sales: number
  supplier: string
  extra: Record<string, string>
  problems: string[]
}

export interface ImportPreview {
  sheetName: string
  totalRows: number
  headers: string[]
  mapping: Record<string, string>
  unmapped: string[]
  missingRequired: string[]
  warnings: string[]
  canImport: boolean
  rows: ImportPreviewRow[]
}

/** Excel 导入：执行结果 */
export interface ImportItem {
  rowNo: number
  title: string
  externalId: string
  action: 'created' | 'updated' | 'skipped' | 'failed'
  reason: string
  productId?: string
  image?: string
  imageNote?: string
  price?: number
  stock?: number
}

export interface ImportResult {
  batch: string
  total: number
  created: number
  updated: number
  skipped: number
  failed: number
  imageOk: number
  imageFailed: number
  items: ImportItem[]
  warnings: string[]
  unmapped: string[]
}

/** 爆款知识库素材 */
export interface KnowledgeAsset {
  id: string
  title: string
  platform: Platform
  format: AssetFormat
  industry: string
  score: number
  content: string
  tags: string[]
  status: IndexStatus
  indexedAt: string
}

/** RAG 检索命中片段 */
export interface RagHit {
  assetId: string
  title: string
  excerpt: string
  score: number
  /** 原始余弦相似度，检索门槛只看这一个数 */
  vectorScore: number
  platform: Platform
}

/** 免费/AI 生成的海报图资产 */
export interface PosterAsset {
  id: string
  batchId: string
  productId: string
  storyboardId: string
  seq: number
  role: string
  camera: '特写' | '中景' | '全景' | '俯拍' | string
  title: string
  prompt: string
  imageUrl: string
  ratio: string
  provider: string
  model: string
  createdAt: string
}

export interface PosterProviderInfo {
  id: string
  name: string
  model: string
  configured: boolean
  disabled?: boolean
  free: boolean
  supportsReferenceImage: boolean
  reason: string
  note: string
}

export interface PosterCapability {
  configured: boolean
  provider: string
  model: string
  providers: PosterProviderInfo[]
  ratios: { value: string; label: string }[]
  defaultCount: number
  visionEnabled: boolean
  visionModel: string
  reason: string
  note: string
}

/** 分镜：一个镜头 = 一段时间窗内「画面 + 口播 + 字幕」 */
export interface StoryboardShotParams {
  aiVideo?: string
  aiProvider?: string
  aiModel?: string
  useProductImage?: boolean
  usedPosterI2V?: boolean
  posterId?: string
  posterRole?: string
  posterTitle?: string
  posterCamera?: string
  posterProvider?: string
  posterModel?: string
  posterReason?: string
  [key: string]: unknown
}

export interface StoryboardShot {
  id: string
  seq: number
  start: number        // 起始秒，精确到 0.1s
  duration: number     // 持续秒
  visual: string       // 画面描述 / 分镜指令
  image?: string       // 该镜头使用的商品图/生成图
  narration: string    // 口播文案（TTS 输入）
  caption: string      // 屏幕字幕
  transition: '淡入淡出' | '推入' | '缩放' | '无'
  camera: '特写' | '中景' | '全景' | '俯拍'
  params?: StoryboardShotParams
}

/** 视频生成任务 */
export interface VideoTask {
  id: string
  storyboardId?: string
  productTitle: string
  cover: string
  status: '草稿' | '分镜就绪' | '生成中' | '已完成' | '失败'
  progress: number
  duration: number
  createdAt: string
  /** 成片地址（/media/xxx.mp4），未出片时为空 */
  output?: string
  /** 画面来源：ai=逐镜模型生成；image=商品图+运镜；空=历史数据未标注 */
  renderMode?: '' | 'ai' | 'image'
}

/** 客服会话消息 */
export interface ChatMessage {
  id: string
  role: 'user' | 'ai' | 'human'
  content: string
  time: string
  sentiment?: '正向' | '中性' | '负向'
  /** 回答依据的说明（意图 / 来源 / 引用），仅前端展示用 */
  meta?: string
}

/** 订单 */
export interface Order {
  id: string
  customer: string
  product: string
  amount: number
  status: '待付款' | '已付款' | '已发货' | '已完成' | '退款中' | '已退款'
  logistics: string
  /** 来源渠道：种子 / 后台 / 小程序 / H5 —— 用于区分演示数据与真实下单 */
  channel?: string
  createdAt: string
}

/** 统一 API 响应包 */
export interface ApiResponse<T> {
  code: number
  message: string
  data: T
  requestId: string
}
