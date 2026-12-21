const { BASE_URL } = require('../config')

/**
 * 统一请求：后端返回 {code, message, data}，code === 0 才算成功。
 * 失败一律 reject，页面里用 try/catch 提示，不静默吞错。
 *
 * `clientId` 由 app.js 注入；小程序端接口（地址/购物车/收藏/评价）靠它识别用户。
 */
function request(path, options) {
  const opt = options || {}
  const app = getApp()
  const cid = (app && app.globalData && app.globalData.clientId) || ''

  // clientId 一律放查询串，并且写操作额外在 body 里再带一份。
  // 原因：后端地址/购物车/收藏/评价接口用 Query 读取，只认 URL 上的 clientId；
  // 订单接口从请求体读 payload.clientId。两处都要有，缺任何一边都会 400。
  let url = BASE_URL + path
  let data = opt.data
  if (cid && opt.withClient !== false) {
    url += (url.indexOf('?') >= 0 ? '&' : '?') + 'clientId=' + encodeURIComponent(cid)
    const method = opt.method || 'GET'
    if (method !== 'GET' && method !== 'DELETE' && data && typeof data === 'object' && !Array.isArray(data)) {
      data = Object.assign({}, data, { clientId: cid })
    }
  }

  return new Promise(function (resolve, reject) {
    wx.request({
      url: url,
      method: opt.method || 'GET',
      data: data || undefined,
      header: Object.assign({ 'content-type': 'application/json' }, opt.header || {}),
      timeout: opt.timeout || 20000,
      success: function (res) {
        const body = res.data
        if (res.statusCode >= 200 && res.statusCode < 300 && body && body.code === 0) {
          resolve(body.data)
        } else {
          const msg = (body && body.message) || ('接口返回 HTTP ' + res.statusCode)
          reject(new Error(msg))
        }
      },
      fail: function (err) {
        reject(new Error((err && err.errMsg) || '网络请求失败，请确认后端已启动'))
      },
    })
  })
}

/** 数据库里存的是 /uploads/xxx.jpg，需要拼上后端地址才能显示 */
function assetUrl(path) {
  if (!path) return ''
  if (/^https?:\/\//.test(path)) return path
  return BASE_URL + path
}

/** 金额格式化：整数不显示小数尾巴 */
function money(value) {
  const n = Number(value || 0)
  return Number.isInteger(n) ? String(n) : n.toFixed(2)
}

/** 后端时间可能是 ISO 或空格分隔，统一成 YYYY-MM-DD HH:mm */
function fmtTime(value) {
  if (!value) return ''
  return String(value).replace('T', ' ').slice(0, 16)
}

/** 订单状态 → 标签样式 */
function statusClass(status) {
  if (status === '已完成') return 'tag-ok'
  if (status === '已退款' || status === '退款中') return 'tag-out'
  if (status === '待付款') return 'tag-warn'
  return 'tag-brand'
}

module.exports = {
  request: request,
  assetUrl: assetUrl,
  money: money,
  fmtTime: fmtTime,
  statusClass: statusClass,
  BASE_URL: BASE_URL,
}
