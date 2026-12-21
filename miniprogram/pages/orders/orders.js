const { request, assetUrl, money, fmtTime } = require('../../utils/request')

const app = getApp()

const TABS = [
  { key: '', label: '全部' },
  { key: '待付款', label: '待付款' },
  { key: '已付款', label: '待发货' },
  { key: '已发货', label: '待收货' },
  { key: '已完成', label: '已完成' },
]

/** tab 显示名：空态文案要说「待发货」而不是「已付款」这种库里的话 */
function labelOf(status) {
  const hit = TABS.filter(function (t) { return t.key === status })[0]
  return hit ? hit.label : status
}

/** 卡片角标：电商惯例，待办橙、在途绿、结束灰 */
const TAG_CLASS = {
  待付款: 'st-pay',
  已付款: 'st-await',
  已发货: 'st-ship',
  已完成: 'st-done',
  退款中: 'st-refund',
  已退款: 'st-done',
}

/** 状态文案：已付款=已付款待发货，展示成「待发货」更贴近顾客认知 */
const STATUS_LABEL = {
  已付款: '待发货',
  退款中: '退款中',
}

/** 退款说明：只描述状态机事实，编不出「尺寸不合适」这种原因就不编 */
const REFUND_NOTE = {
  退款中: '退款申请已提交，客服处理后原路退回',
  已退款: '货款已原路退回支付账户',
}

/**
 * 把后端订单拍成列表卡片需要的结构。
 *
 * 逐条商品都要出图 —— 老订单没有 items（早期下单只存了 product/qty），
 * 这时用后端给的 image（商品主图兜底）和总额/数量反推单价，不能留空行。
 */
function buildOrder(o) {
  const amount = Number(o.amount || 0)
  const totalQty = Number(o.qty || 1) || 1
  const fallbackImg = assetUrl(o.image || '')
  const addr = o.address || {}

  let goods = (o.items || []).map(function (it, i) {
    const qty = Number(it.qty || 1) || 1
    const unit = it.price != null ? Number(it.price) : amount / totalQty
    const line = it.lineAmount != null ? Number(it.lineAmount) : unit * qty
    return {
      key: (it.productId || 'i') + '-' + i,
      title: it.title || o.product || '商品',
      qty: qty,
      priceText: money(unit),
      lineText: money(line),
      image: assetUrl(it.image || '') || fallbackImg,
    }
  })

  if (goods.length === 0) {
    goods = [
      {
        key: 'single',
        title: o.product || '商品',
        qty: totalQty,
        priceText: money(amount / totalQty),
        lineText: money(amount),
        image: fallbackImg,
      },
    ]
  }

  return {
    id: o.id,
    status: STATUS_LABEL[o.status] || o.status,
    rawStatus: o.status,
    tagClass: TAG_CLASS[o.status] || 'st-await',
    goods: goods,
    qty: totalQty,
    amountText: money(amount),
    hasAddress: !!(addr.name || addr.detail || addr.region),
    addrName: addr.name || '',
    addrText: [addr.region, addr.detail].filter(Boolean).join(' '),
    createdText: fmtTime(o.createdAt),
    refunding: o.status === '退款中',
    refunded: o.status === '已退款',
    refundNote: REFUND_NOTE[o.status] || '',
  }
}

const PAGE_SIZE = 6

Page({
  data: {
    list: [],
    pagedList: [],
    page: 1,
    totalPages: 1,
    tabs: TABS,
    status: '',
    statusLabel: '',
    loading: true,
    error: '',
    skeleton: [1, 2, 3],
    // 空列表时用下单手机号找回（换设备/清缓存后订单留在旧账号下）
    claimPhone: '',
    claiming: false,
  },

  onLoad: function (options) {
    // 从「我的」按状态进来时只认 TABS 里的 key；传进来别的字样（例如把 tab 文案当初状态）
    // 一律回落成「全部」——否则会过滤出一个空列表，还一个 tab 都不高亮，看着像订单丢了
    const raw = (options && options.status) || ''
    const status = TABS.filter(function (t) { return t.key === raw }).length ? raw : ''
    this.setData({ status: status, statusLabel: labelOf(status) })
  },

  onShow: function () {
    this.load()
  },

  onPullDownRefresh: function () {
    const that = this
    this.load().then(function () {
      wx.stopPullDownRefresh()
    })
  },

  load: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    // clientId 由 request.js 统一附加，这里不再手拼，否则会出现重复的同名参数
    let url = '/api/orders?size=100'
    if (this.data.status) url += '&status=' + encodeURIComponent(this.data.status)

    return request(url)
      .then(function (data) {
        const list = (data.items || []).map(buildOrder)
        const totalPages = Math.max(1, Math.ceil(list.length / PAGE_SIZE))
        const page = 1
        that.setData({
          list: list,
          pagedList: list.slice(0, PAGE_SIZE),
          page: page,
          totalPages: totalPages,
          loading: false,
        })
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  prevPage: function () {
    if (this.data.page <= 1) return
    const next = this.data.page - 1
    const start = (next - 1) * PAGE_SIZE
    this.setData({
      page: next,
      pagedList: this.data.list.slice(start, start + PAGE_SIZE),
    })
    wx.pageScrollTo({ scrollTop: 0, duration: 180 })
  },

  nextPage: function () {
    if (this.data.page >= this.data.totalPages) return
    const next = this.data.page + 1
    const start = (next - 1) * PAGE_SIZE
    this.setData({
      page: next,
      pagedList: this.data.list.slice(start, start + PAGE_SIZE),
    })
    wx.pageScrollTo({ scrollTop: 0, duration: 180 })
  },

  onTab: function (e) {
    const key = e.currentTarget.dataset.key
    const status = TABS.filter(function (t) { return t.key === key }).length ? key : ''
    this.setData({ status: status, statusLabel: labelOf(status) })
    this.load()
  },

  /** 空态里的「看全部订单」：当前筛选没单，但账号下有单，别让人以为订单没了 */
  showAll: function () {
    this.setData({ status: '', statusLabel: '' })
    this.load()
  },

  goDetail: function (e) {
    wx.navigateTo({ url: '/pages/orderDetail/orderDetail?id=' + e.currentTarget.dataset.id })
  },

  /** 卡片右下「联系客服」：直接进会话页，比先进详情再找入口少一步 */
  contactService: function (e) {
    const id = e.currentTarget.dataset.id
    wx.navigateTo({
      url: '/pages/chat/chat' + (id ? '?orderId=' + encodeURIComponent(id) : ''),
    })
  },

  onClaimPhone: function (e) {
    this.setData({ claimPhone: e.detail.value || '' })
  },

  /** 用下单手机号找回订单：核验一致后把旧账号下的订单关联到当前账号 */
  claimOrders: function () {
    const that = this
    const phone = (this.data.claimPhone || '').trim()
    if (!/^1[3-9]\d{9}$/.test(phone)) {
      wx.showToast({ title: '请输入 11 位下单手机号', icon: 'none' })
      return
    }
    if (this.data.claiming) return
    this.setData({ claiming: true })
    request('/api/orders/claim', { method: 'POST', data: { phone: phone } })
      .then(function (r) {
        that.setData({ claiming: false, claimPhone: '' })
        wx.showToast({
          title: r.claimed > 0 ? '已找回 ' + r.claimed + ' 笔订单' : '订单已在当前账号',
          icon: 'success',
        })
        that.load()
      })
      .catch(function (err) {
        that.setData({ claiming: false })
        wx.showToast({ title: err.message, icon: 'none', duration: 3000 })
      })
  },

  goShop: function () {
    wx.switchTab({ url: '/pages/index/index' })
  },
})
