const { request, assetUrl, money } = require('../../utils/request')

const app = getApp()

Page({
  data: {
    items: [],          // [{productId, qty}] 待下单明细
    lines: [],          // 带标题/图片/小计的展示用明细
    address: null,
    remark: '',
    amount: '0',
    qty: 0,
    loading: true,
    error: '',
    submitting: false,
  },

  onLoad: function (options) {
    let items = []
    try {
      if (options && options.items) {
        items = JSON.parse(decodeURIComponent(options.items))
      } else if (options && options.productId) {
        items = [{ productId: options.productId, qty: Number(options.qty || 1) }]
      }
    } catch (e) {
      items = []
    }
    if (!items.length) {
      this.setData({ loading: false, error: '没有可下单的商品' })
      return
    }
    this.setData({ items: items })
    this.load()
  },

  onShow: function () {
    // 从地址页选完地址回来要刷新
    if (this.data.items.length) this.loadAddress()
  },

  load: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    // 逐个取商品实时价格与库存：下单前必须以当前数据为准，不能信购物车里的快照
    const jobs = this.data.items.map(function (it) {
      return request('/api/products/' + it.productId).then(function (p) {
        const price = Number(p.price || 0)
        const line = Math.round(price * it.qty * 100) / 100
        return {
          productId: p.id,
          title: p.title,
          image: assetUrl(p.image),
          price: price,
          priceText: money(price),
          qty: it.qty,
          lineText: money(line),
          line: line,
          available: p.status === '在售' && p.stock >= it.qty,
          stock: p.stock,
          status: p.status,
        }
      })
    })

    Promise.all(jobs)
      .then(function (lines) {
        const bad = lines.filter(function (l) { return !l.available })
        if (bad.length) {
          that.setData({
            loading: false,
            error: '「' + bad[0].title.slice(0, 14) + '」' +
              (bad[0].status !== '在售' ? '已' + bad[0].status : '库存仅剩 ' + bad[0].stock) +
              '，请回购物车调整',
          })
          return
        }
        const amount = lines.reduce(function (s, l) { return s + l.line }, 0)
        const qty = lines.reduce(function (s, l) { return s + l.qty }, 0)
        that.setData({
          lines: lines,
          amount: money(Math.round(amount * 100) / 100),
          qty: qty,
          loading: false,
        })
        that.loadAddress()
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  loadAddress: function () {
    const that = this
    // 优先用地址页选中的那个；没有就取默认地址
    let picked = ''
    try {
      picked = wx.getStorageSync('pickedAddressId') || ''
    } catch (e) {
      picked = ''
    }
    request('/api/shop/addresses')
      .then(function (list) {
        const items = list || []
        let hit = null
        if (picked) {
          hit = items.filter(function (a) { return a.id === picked })[0] || null
        }
        if (!hit) {
          hit = items.filter(function (a) { return a.isDefault })[0] || items[0] || null
        }
        that.setData({ address: hit })
      })
      .catch(function () {
        that.setData({ address: null })
      })
  },

  goAddress: function () {
    wx.navigateTo({ url: '/pages/address/address?pick=1' })
  },

  onRemark: function (e) {
    this.setData({ remark: (e.detail.value || '').slice(0, 100) })
  },

  submit: function () {
    const that = this
    if (this.data.submitting) return
    if (!this.data.address) {
      wx.showToast({ title: '请先添加收货地址', icon: 'none' })
      return
    }
    this.setData({ submitting: true })

    const body = {
      items: this.data.items,
      addressId: this.data.address.id,
      remark: this.data.remark,
      customer: this.data.address.name,
      channel: '小程序',
      // 下单必须显式带 clientId：不带的话订单归属为空，顾客之后在客服里永远查不到自己这一单。
      // 这里不做「为空就放过」的处理，宁可让用户先补齐身份再下单。
      clientId: (app.globalData && app.globalData.clientId) || '',
    }
    if (!body.clientId) {
      this.setData({ submitting: false })
      wx.showToast({ title: '身份未就绪，请返回首页重进后下单', icon: 'none' })
      return
    }
    request('/api/orders/submit', { method: 'POST', data: body, timeout: 30000 })
      .then(function (order) {
        that.setData({ submitting: false })
        try {
          wx.removeStorageSync('pickedAddressId')
        } catch (e) {}
        // 演示流程：下单后先进付款页展示收款码，替代原来的直接进订单详情
        wx.redirectTo({ url: '/pages/pay/pay?id=' + order.id })
      })
      .catch(function (err) {
        that.setData({ submitting: false })
        wx.showModal({ title: '下单失败', content: err.message, showCancel: false })
      })
  },
})
