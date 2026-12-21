const { request, assetUrl, money } = require('../../utils/request')

Page({
  data: {
    items: [],
    checkedQty: 0,
    checkedAmount: '0',
    allChecked: false,
    loading: true,
    error: '',
    skeleton: [1, 2, 3],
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
    return request('/api/shop/cart')
      .then(function (data) {
        that.apply(data)
        that.setData({ loading: false })
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  apply: function (data) {
    const items = (data.items || []).map(function (it) {
      return Object.assign({}, it, {
        image: assetUrl(it.image),
        priceText: money(it.price),
        lineText: money(it.lineAmount),
      })
    })
    const allChecked = items.length > 0 && items.every(function (it) { return it.checked })
    this.setData({
      items: items,
      checkedQty: data.checkedQty || 0,
      checkedAmount: money(data.checkedAmount || 0),
      allChecked: allChecked,
    })
  },

  toggleItem: function (e) {
    const that = this
    const id = e.currentTarget.dataset.id
    const checked = e.currentTarget.dataset.checked
    request('/api/shop/cart/' + id, {
      method: 'PATCH',
      data: { checked: !checked },
    })
      .then(function (data) { that.apply(data) })
      .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
  },

  toggleAll: function () {
    const that = this
    const target = !this.data.allChecked
    const list = this.data.items
    // 逐条改：后端没有批量接口，条目少时够用；失败时整批回滚刷新
    const jobs = list.map(function (it) {
      if (it.checked === target) return Promise.resolve()
      return request('/api/shop/cart/' + it.id, {
        method: 'PATCH',
        data: { checked: target },
      })
    })
    Promise.all(jobs)
      .then(function () { that.load() })
      .catch(function (err) {
        wx.showToast({ title: err.message, icon: 'none' })
        that.load()
      })
  },

  minus: function (e) {
    this.changeQty(e.currentTarget.dataset.id, e.currentTarget.dataset.qty - 1)
  },

  plus: function (e) {
    this.changeQty(e.currentTarget.dataset.id, e.currentTarget.dataset.qty + 1)
  },

  changeQty: function (id, qty) {
    const that = this
    if (qty < 1) return
    request('/api/shop/cart/' + id, { method: 'PATCH', data: { qty: qty } })
      .then(function (data) { that.apply(data) })
      .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
  },

  remove: function (e) {
    const that = this
    const id = e.currentTarget.dataset.id
    wx.showModal({
      title: '移出购物车',
      content: '确定要删除这件商品吗？',
      success: function (res) {
        if (!res.confirm) return
        request('/api/shop/cart/' + id, { method: 'DELETE' })
          .then(function (data) { that.apply(data) })
          .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
      },
    })
  },

  goDetail: function (e) {
    wx.navigateTo({ url: '/pages/detail/detail?id=' + e.currentTarget.dataset.id })
  },

  goShop: function () {
    wx.switchTab({ url: '/pages/index/index' })
  },

  checkout: function () {
    const picked = this.data.items.filter(function (it) {
      return it.checked && it.available
    })
    if (picked.length === 0) {
      wx.showToast({ title: '请先勾选可下单的商品', icon: 'none' })
      return
    }
    // 只把可下单的条目传过去；库存不足/已下架的留在购物车里
    const payload = picked.map(function (it) {
      return { productId: it.productId, qty: it.qty }
    })
    wx.navigateTo({
      url: '/pages/checkout/checkout?items=' + encodeURIComponent(JSON.stringify(payload)),
    })
  },
})
