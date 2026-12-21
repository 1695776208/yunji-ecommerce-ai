const { request, assetUrl, money, fmtTime, statusClass } = require('../../utils/request')

Page({
  data: {
    id: '',
    order: null,
    loading: true,
    error: '',
    acting: false,
    paying: false,
    payMode: '',        // wxpay / mock —— 决定按钮文案与提示语
    payBlockers: [],
  },

  onLoad: function (options) {
    this.setData({ id: (options && options.id) || '' })
    this.load()
    this.loadPayConfig()
  },

  onShow: function () {
    if (this.data.id && this.data.order) this.load()
  },

  /** 支付能力探测：没配商户号就明确告诉用户这是演示支付 */
  loadPayConfig: function () {
    const that = this
    request('/api/pay/config')
      .then(function (cfg) {
        that.setData({ payMode: cfg.mode, payBlockers: cfg.blockers || [] })
      })
      .catch(function () {
        that.setData({ payMode: '' })
      })
  },

  load: function () {
    const that = this
    if (!this.data.id) {
      this.setData({ loading: false, error: '缺少订单号' })
      return
    }
    this.setData({ loading: true, error: '' })
    request('/api/orders/' + this.data.id)
      .then(function (o) {
        const items = (o.items || []).map(function (it) {
          return Object.assign({}, it, {
            image: assetUrl(it.image),
            priceText: money(it.price),
            lineText: money(it.lineAmount),
          })
        })
        that.setData({
          loading: false,
          order: Object.assign({}, o, {
            items: items,
            amountText: money(o.amount),
            createdAt: fmtTime(o.createdAt),
            statusClass: statusClass(o.status),
            hasAddress: !!(o.address && o.address.name),
          }),
        })
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  copyId: function () {
    wx.setClipboardData({
      data: this.data.id,
      success: function () {
        wx.showToast({ title: '订单号已复制', icon: 'none' })
      },
    })
  },

  /** 确认收货：走状态机（已发货 → 已完成），非法跃迁后端会拦 */
  confirmReceive: function () {
    const that = this
    if (this.data.acting) return
    wx.showModal({
      title: '确认收货',
      content: '确认已经收到货了吗？确认后订单变为「已完成」，可以评价。',
      success: function (res) {
        if (!res.confirm) return
        that.setData({ acting: true })
        request('/api/orders/' + that.data.id + '/status', {
          method: 'PATCH',
          data: { status: '已完成' },
        })
          .then(function () {
            that.setData({ acting: false })
            wx.showToast({ title: '已确认收货', icon: 'success' })
            that.load()
          })
          .catch(function (err) {
            that.setData({ acting: false })
            wx.showModal({ title: '操作失败', content: err.message, showCancel: false })
          })
      },
    })
  },

  goReview: function () {
    wx.navigateTo({ url: '/pages/review/review?orderId=' + this.data.id })
  },

  /** 去支付：演示模式跳转到支付宝收款码付款页；真实模式走 wx.login + JSAPI */
  pay: function () {
    const that = this
    if (this.data.paying) return

    // 演示模式：统一进付款页展示收款码，由付款页负责「我已付款/跳过」
    if (this.data.payMode === 'mock') {
      wx.navigateTo({ url: '/pages/pay/pay?id=' + this.data.id })
      return
    }

    this.setData({ paying: true })

    function prepay(code) {
      request('/api/pay/prepay', {
        method: 'POST',
        data: { orderId: that.data.id, channel: 'jsapi', code: code || '' },
        timeout: 30000,
      })
        .then(function (res) {
          if (res.mode === 'mock') {
            that.setData({ paying: false })
            that.mockPay()
            return
          }
          // 真实微信支付：五个参数原样交给 wx.requestPayment
          const params = Object.assign({}, res.payParams)
          params.success = function () {
            that.setData({ paying: false })
            wx.showToast({ title: '支付成功', icon: 'success' })
            that.load()
          }
          params.fail = function (err) {
            that.setData({ paying: false })
            const msg = (err && err.errMsg) || ''
            if (msg.indexOf('cancel') >= 0) {
              wx.showToast({ title: '已取消支付', icon: 'none' })
            } else {
              wx.showModal({ title: '支付失败', content: msg, showCancel: false })
            }
          }
          wx.requestPayment(params)
        })
        .catch(function (err) {
          that.setData({ paying: false })
          wx.showModal({ title: '发起支付失败', content: err.message, showCancel: false })
        })
    }

    // 拿不到 code 也继续：后端可能已缓存该设备的 openid
    wx.login({
      success: function (r) { prepay(r.code) },
      fail: function () { prepay('') },
    })
  },

  /** 确认收款：更新订单状态 */
  mockPay: function () {
    const that = this
    wx.showModal({
      title: '确认付款',
      content: '请确认已完成付款，确认后订单状态将更新。',
      confirmText: '确认',
      cancelText: '取消',
      success: function (res) {
        if (!res.confirm) return
        that.setData({ paying: true })
        request('/api/pay/mock-pay', { method: 'POST', data: { orderId: that.data.id } })
          .then(function () {
            that.setData({ paying: false })
            wx.showToast({ title: '支付成功', icon: 'success' })
            that.load()
          })
          .catch(function (err) {
            that.setData({ paying: false })
            wx.showModal({ title: '操作失败', content: err.message, showCancel: false })
          })
      },
    })
  },

  goProduct: function (e) {
    wx.navigateTo({ url: '/pages/detail/detail?id=' + e.currentTarget.dataset.id })
  },

  goShop: function () {
    wx.switchTab({ url: '/pages/index/index' })
  },
})
