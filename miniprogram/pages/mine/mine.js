const { request, money } = require('../../utils/request')

const app = getApp()

Page({
  data: {
    nickname: '微信用户',
    clientId: '',
    counts: { all: 0, unpaid: 0, paid: 0, shipped: 0, done: 0 },
    favCount: 0,
    addrCount: 0,
    cartCount: 0,
    editing: false,
    roleText: '顾客端',
  },

  onShow: function () {
    const g = app.globalData
    this.setData({
      nickname: g.nickname || '微信用户',
      clientId: g.clientId || '',
      roleText: g.role === 'agent' ? '客服端' : '顾客端',
    })
    this.loadCounts()
  },

  loadCounts: function () {
    const that = this
    // 订单按 clientId 过滤：只看自己下的单，不混入后台种子数据
    request('/api/orders?size=200&clientId=' + encodeURIComponent(app.globalData.clientId))
      .then(function (data) {
        const items = data.items || []
        const c = { all: items.length, unpaid: 0, paid: 0, shipped: 0, done: 0 }
        items.forEach(function (o) {
          if (o.status === '待付款') c.unpaid += 1
          else if (o.status === '已付款') c.paid += 1
          else if (o.status === '已发货') c.shipped += 1
          else if (o.status === '已完成') c.done += 1
        })
        that.setData({ counts: c })
      })
      .catch(function () {})

    request('/api/shop/favorites')
      .then(function (list) { that.setData({ favCount: (list || []).length }) })
      .catch(function () {})

    request('/api/shop/addresses')
      .then(function (list) { that.setData({ addrCount: (list || []).length }) })
      .catch(function () {})

    request('/api/shop/cart')
      .then(function (data) { that.setData({ cartCount: data.checkedQty || 0 }) })
      .catch(function () {})
  },

  /** 没有接微信登录，昵称由用户自己填，存在本地 */
  startEdit: function () {
    this.setData({ editing: true })
  },

  onNickname: function (e) {
    this.setData({ nickname: (e.detail.value || '').slice(0, 16) })
  },

  saveNickname: function () {
    const name = (this.data.nickname || '').trim() || '微信用户'
    app.globalData.nickname = name
    try {
      wx.setStorageSync('nickname', name)
    } catch (e) {}
    this.setData({ nickname: name, editing: false })
    wx.showToast({ title: '已保存', icon: 'success' })
  },

  goOrders: function (e) {
    const status = (e.currentTarget.dataset.status) || ''
    wx.navigateTo({
      url: '/pages/orders/orders' + (status ? '?status=' + encodeURIComponent(status) : ''),
    })
  },

  goAddress: function () {
    wx.navigateTo({ url: '/pages/address/address' })
  },

  goFavorites: function () {
    wx.navigateTo({ url: '/pages/favorites/favorites' })
  },

  goChat: function () {
    wx.navigateTo({ url: '/pages/chat/chat' })
  },

  goRole: function () {
    wx.navigateTo({ url: '/pages/role/role' })
  },

  goCart: function () {
    wx.switchTab({ url: '/pages/cart/cart' })
  },

  copyClientId: function () {
    wx.setClipboardData({
      data: this.data.clientId,
      success: function () {
        wx.showToast({ title: '标识已复制', icon: 'none' })
      },
    })
  },
})
