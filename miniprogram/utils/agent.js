const { request } = require('./request')

const app = getApp()

/** 坐席接口统一带签名令牌；令牌在 app.js 启动时从本地恢复。 */
function agentRequest(path, options) {
  const opt = options || {}
  const token = (app.globalData && app.globalData.agentToken) || ''
  if (!token) {
    return Promise.reject(new Error('客服尚未登录，请先一键登录'))
  }
  return request(path, {
    withClient: false,
    method: opt.method || 'GET',
    data: opt.data,
    timeout: opt.timeout || 20000,
    header: Object.assign(
      { 'X-Agent-Token': token },
      opt.header || {}
    ),
  })
}

function statusLabel(status) {
  if (status === 'waiting') return '待接入'
  if (status === 'human') return '人工中'
  if (status === 'ai') return 'AI 中'
  if (status === 'closed') return '已结束'
  return status || '未知'
}

function statusClass(status) {
  if (status === 'waiting') return 'st-waiting'
  if (status === 'human') return 'st-human'
  if (status === 'closed') return 'st-closed'
  return 'st-ai'
}

function fmtTime(value) {
  if (!value) return ''
  return String(value).replace('T', ' ').slice(5, 16)
}

module.exports = {
  agentRequest: agentRequest,
  statusLabel: statusLabel,
  statusClass: statusClass,
  fmtTime: fmtTime,
}
