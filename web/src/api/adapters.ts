/**
 * 真实 API → 页面结构的适配层。
 * 目的：切到 VITE_USE_MOCK=false 后，页面模板无需大改，只换数据来源。
 */
import type { ChatMessage, KnowledgeAsset, Order, Product, RagHit, StoryboardShot, VideoTask } from '@/types'

const thumb = (label: string, from = '#6d7cff', to = '#a58bff') =>
  `data:image/svg+xml;utf8,${encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="120" height="90"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop stop-color="${from}"/><stop offset="1" stop-color="${to}"/></linearGradient></defs><rect width="120" height="90" fill="url(#g)"/><text x="60" y="52" text-anchor="middle" font-size="20" fill="#fff" font-family="sans-serif">${label}</text></svg>`,
  )}`

export interface Paged<T> {
  items: T[]
  total: number
  page: number
  size: number
}

/** 商品：后端字段已对齐，仅补占位图 */
export function adaptProducts(resp: Paged<Record<string, unknown>> | null): Product[] {
  if (!resp?.items) return []
  return resp.items.map((r) => ({
    id: String(r.id),
    title: String(r.title ?? ''),
    image: String(r.image || '') || thumb('无图'),
    platform: r.platform as Product['platform'],
    price: Number(r.price ?? 0),
    cost: Number(r.cost ?? 0),
    stock: Number(r.stock ?? 0),
    sales: Number(r.sales ?? 0),
    status: (r.status as Product['status']) ?? '在售',
    source: (r.source as Product['source']) ?? '手动录入',
    description: String(r.description ?? ''),
    externalId: String(r.externalId ?? ''),
    sourceUrl: String(r.sourceUrl ?? ''),
    supplier: String(r.supplier ?? ''),
  }))
}

/** 知识库素材 */
export function adaptAssets(resp: Paged<Record<string, unknown>> | null): KnowledgeAsset[] {
  if (!resp?.items) return []
  return resp.items.map((r) => ({
    id: String(r.id),
    title: String(r.title ?? ''),
    platform: r.platform as KnowledgeAsset['platform'],
    format: r.format as KnowledgeAsset['format'],
    industry: String(r.industry ?? ''),
    score: Number(r.score ?? 0),
    content: String(r.content ?? ''),
    tags: Array.isArray(r.tags) ? (r.tags as string[]) : [],
    status: (r.status as KnowledgeAsset['status']) ?? '未索引',
    indexedAt: String(r.indexedAt ?? ''),
  }))
}

/** RAG 命中：字段本就一致 */
export function adaptRagHits(rows: Record<string, unknown>[] | null): RagHit[] {
  if (!rows) return []
  return rows.map((r) => ({
    assetId: String(r.assetId ?? ''),
    title: String(r.title ?? ''),
    excerpt: String(r.excerpt ?? ''),
    score: Number(r.score ?? 0),
    vectorScore: Number(r.vectorScore ?? r.score ?? 0),
    platform: r.platform as RagHit['platform'],
  }))
}

/** 分镜：后端 seq 从 0 起，页面按 1 起展示 */
export function adaptShots(sb: Record<string, unknown> | null): StoryboardShot[] {
  const shots = (sb?.shots as Record<string, unknown>[] | undefined) ?? []
  return shots.map((s, i) => ({
    id: String(s.id ?? `seq-${i}`),
    // 后端 seq 已是 1-based；缺失时才按数组序兜底。曾在此再 +1，导致时间轴从 2 开始
    seq: s.seq === undefined || s.seq === null ? i + 1 : Number(s.seq),
    start: Number(s.start ?? 0),
    duration: Number(s.duration ?? 3),
    visual: String(s.visual ?? ''),
    image: String(s.image || '') || thumb('画面'),
    narration: String(s.narration ?? ''),
    caption: String(s.caption ?? ''),
    transition: (s.transition as StoryboardShot['transition']) ?? '无',
    camera: (s.camera as StoryboardShot['camera']) ?? '中景',
    params: (s.params && typeof s.params === 'object' ? (s.params as StoryboardShot['params']) : {}),
  }))
}

/** 视频任务 */
export function adaptVideoTasks(rows: Record<string, unknown>[] | null): VideoTask[] {
  if (!rows) return []
  return rows.map((r) => ({
    id: String(r.id),
    storyboardId: String(r.storyboardId ?? '') || undefined,
    productTitle: String(r.productTitle ?? ''),
    cover: String(r.cover || '') || thumb('成片'),
    status: (r.status as VideoTask['status']) ?? '草稿',
    progress: Number(r.progress ?? 0),
    duration: Number(r.duration ?? 0),
    createdAt: String(r.createdAt ?? ''),
    output: String(r.output ?? '') || undefined,
    renderMode: (String(r.renderMode ?? '') as VideoTask['renderMode']) || '',
  }))
}

/** 客服消息 */
export function adaptChat(rows: Record<string, unknown>[] | null): ChatMessage[] {
  if (!rows) return []
  return rows.map((r) => ({
    id: String(r.id),
    role: (r.role as ChatMessage['role']) ?? 'user',
    content: String(r.content ?? ''),
    time: String(r.time ?? ''),
    sentiment: (r.sentiment as ChatMessage['sentiment']) || undefined,
    meta: String(r.meta ?? '') || undefined,
  }))
}

/** 订单 */
export function adaptOrders(resp: Paged<Record<string, unknown>> | null): Order[] {
  if (!resp?.items) return []
  return resp.items.map((r) => ({
    id: String(r.id),
    customer: String(r.customer ?? ''),
    product: String(r.product ?? ''),
    amount: Number(r.amount ?? 0),
    status: (r.status as Order['status']) ?? '待付款',
    logistics: String(r.logistics ?? '') || '—',
    channel: String(r.channel ?? '') || '后台',
    createdAt: String(r.createdAt ?? ''),
  }))
}

/** 库存预警：后端 level 多了「健康」，页面只需四档 */
export function adaptAlerts(resp: Record<string, unknown> | null) {
  const items = (resp?.items as Record<string, unknown>[] | undefined) ?? []
  return items.map((r, i) => ({
    id: String(r.id ?? `a-${i}`),
    product: String(r.title ?? ''),
    stock: Number(r.stock ?? 0),
    safety: Number(r.safetyStock ?? 0),
    suggest: Number(r.restock ?? 0),
    level: (r.level as '缺货' | '紧急' | '预警' | '充足') ?? '预警',
    daysLeft: Number(r.daysLeft ?? 0),
    promotion: String(r.promotion ?? ''),
  }))
}

/** 大盘：把后端的 kpi/trend 映射成页面结构 */
export function adaptDashboard(resp: Record<string, unknown> | null) {
  const kpi = (resp?.kpi as Record<string, number> | undefined) ?? {}
  const trend = (resp?.trend as { date: string; orders: number; amount: number }[] | undefined) ?? []
  const dist = (resp?.platformDist as { name: string; value: number }[] | undefined) ?? []
  const senti = (resp?.sentiment as { positive: number; neutral: number; negative: number } | undefined) ?? {
    positive: 0,
    neutral: 0,
    negative: 0,
  }

  // 用 3 日滑移平均做预测，缺失日用均值兜底（后端数据少时也能画出趋势）
  const actuals = trend.map((t) => t.orders)
  const avg = actuals.length ? actuals.reduce((a, b) => a + b, 0) / actuals.length : 0
  const forecast = trend.map((t, i) => {
    const window = actuals.slice(Math.max(0, i - 2), i + 1)
    const pred = window.length ? window.reduce((a, b) => a + b, 0) / window.length : avg
    return { day: t.date, actual: t.orders, forecast: Math.round(pred) }
  })

  return {
    orders: kpi.orders ?? 0,
    sales: kpi.gmv ?? 0,
    onSale: kpi.onSale ?? 0,
    avgOrderValue: kpi.avgOrderValue ?? 0,
    videosDone: kpi.videosDone ?? 0,
    knowledgeAssets: kpi.knowledgeAssets ?? 0,
    negativeRate: kpi.negativeRate ?? 0,
    lowStock: kpi.lowStock ?? 0,
    platforms: dist,
    sentiment: senti,
    forecast,
  }
}
