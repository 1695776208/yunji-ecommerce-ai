import type { ApiResponse } from '@/types'

/** 类型化错误体系 */
export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly code: string,
    public readonly requestId: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

const USE_MOCK = import.meta.env.VITE_USE_MOCK !== 'false'

/** 供页面判断走 Mock 结构还是真实 API 结构 */
export const IS_MOCK = USE_MOCK

/** 结构化日志（前端侧）：不打印令牌与隐私字段 */
export function log(level: 'info' | 'warn' | 'error', action: string, meta: Record<string, unknown> = {}) {
  const entry = { ts: new Date().toISOString(), level, action, ...meta }
  if (level === 'error') console.error(JSON.stringify(entry))
  else console.info(JSON.stringify(entry))
}

let seq = 0
const newRequestId = () => `req-${Date.now()}-${++seq}`

export interface ApiRequestOptions extends RequestInit {
  /** 单次请求超时（毫秒），默认 15s；AI 单镜生成视频/重画海报等长耗时接口可调大 */
  timeoutMs?: number
  /** 失败重试次数，默认 2（即最多尝试 3 次）；不可幂等的 AI 生图/生视频 POST 建议传 0 */
  retries?: number
}

async function rawRequest<T>(path: string, init?: ApiRequestOptions): Promise<T> {
  const requestId = newRequestId()
  const controller = new AbortController()
  const timeoutMs = init?.timeoutMs ?? 15_000
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  const { timeoutMs: _t, retries: _r, ...fetchInit } = init ?? {}
  try {
    const response = await fetch(`/api${path}`, {
      ...fetchInit,
      signal: controller.signal,
      headers: {
        'Content-Type': 'application/json',
        'X-Request-Id': requestId,
        ...fetchInit?.headers,
      },
    })
    const payload = (await response.json().catch(() => null)) as ApiResponse<T> | null
    if (!response.ok) {
      const msg = payload?.message || `请求失败 (${response.status})`
      throw new ApiError(msg, response.status, String(payload?.code ?? 'HTTP_ERROR'), payload?.requestId || requestId)
    }
    if (!payload) {
      throw new ApiError('响应不是有效 JSON', response.status, 'INVALID_JSON', requestId)
    }
    if (payload.code !== 0) {
      throw new ApiError(payload.message, response.status, String(payload.code), payload.requestId)
    }
    return payload.data
  } finally {
    clearTimeout(timer)
  }
}

/** 4xx 不重试；5xx / 网络错误按 retries 重试（默认最多 3 次） */
export async function request<T>(path: string, init?: ApiRequestOptions): Promise<T> {
  const maxAttempts = Math.max(1, (init?.retries ?? 2) + 1)
  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    try {
      return await rawRequest<T>(path, init)
    } catch (error) {
      const status = error instanceof ApiError ? error.status : 0
      if (status >= 400 && status < 500) throw error
      log('warn', 'api.retry', { path, attempt: attempt + 1, status })
      if (attempt === maxAttempts - 1) throw error
    }
  }
  throw new Error('unreachable')
}

/** Mock / 真实 API 统一入口：后端就绪后只需把 VITE_USE_MOCK 改为 false */
export async function api<T>(path: string, init?: ApiRequestOptions, mockFactory?: () => T): Promise<T> {
  if (USE_MOCK && mockFactory) {
    log('info', 'api.mock', { path })
    await new Promise((resolve) => setTimeout(resolve, 120))
    return mockFactory()
  }
  return request<T>(path, init)
}

export interface UploadedFile {
  url: string
  filename: string
  originalName: string
  size: number
  contentType: string
  format: string
}

/** 文件上传（multipart）：不能复用 request()，因为它强制 JSON 头会破坏 boundary */
export async function uploadFile(path: string, file: File): Promise<UploadedFile> {
  const requestId = newRequestId()
  const form = new FormData()
  form.append('file', file)
  const response = await fetch(`/api${path}`, {
    method: 'POST',
    body: form,
    headers: { 'X-Request-Id': requestId },
  })
  const payload = await response.json().catch(() => ({
    code: -1,
    message: `上传响应不是 JSON（HTTP ${response.status}）`,
    requestId,
  }))
  if (!response.ok || payload.code !== 0) {
    throw new ApiError(payload.message || '上传失败', response.status, String(payload.code), requestId)
  }
  log('info', 'api.upload', { path, size: file.size, url: payload.data?.url })
  return payload.data as UploadedFile
}

/** Excel 导入：multipart + 额外表单字段（超时放宽到 180s，因为要下载远程主图） */
export async function uploadExcel<T>(path: string, file: File, fields: Record<string, string> = {}): Promise<T> {
  const requestId = newRequestId()
  const form = new FormData()
  form.append('file', file)
  for (const [key, value] of Object.entries(fields)) form.append(key, value)
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 180_000)
  try {
    const response = await fetch(`/api${path}`, {
      method: 'POST',
      body: form,
      headers: { 'X-Request-Id': requestId },
      signal: controller.signal,
    })
    const payload = await response.json().catch(() => ({
      code: -1,
      message: `响应不是 JSON（HTTP ${response.status}）`,
      requestId,
    }))
    if (!response.ok || payload.code !== 0) {
      throw new ApiError(payload.message || '导入失败', response.status, String(payload.code), requestId)
    }
    log('info', 'api.import', { path, size: file.size })
    return payload.data as T
  } finally {
    clearTimeout(timer)
  }
}
