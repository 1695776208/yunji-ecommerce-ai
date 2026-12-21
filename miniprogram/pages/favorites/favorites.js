const { request, assetUrl, money } = require('../../utils/request')

Page({
  data: {
    list: [],
    loading: true,
    error: '',
  },

  onShow: function () {
    this.load()
  },

  load: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    request('/api/shop/favorites')
      .then(function (items) {
        const list = (items || []).map(function (it) {
          return Object.assign({}, it, {
            image: assetUrl(it.image),
            priceText: money(it.price),
            stockText: it.stock > 0 ? '库存 ' + it.stock : '已售罄',
            stockClass: it.stock > 0 ? 'tag-ok' : 'tag-out',
          })
        })
        that.setData({ list: list, loading: false })
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  goDetail: function (e) {
    wx.navigateTo({ url: '/pages/detail/detail?id=' + e.currentTarget.dataset.id })
  },

  remove: function (e) {
    const that = this
    const id = e.currentTarget.dataset.id
    request('/api/shop/favorites/' + id, { method: 'POST' })
      .then(function () {
        wx.showToast({ title: '已取消收藏', icon: 'none' })
        that.load()
      })
      .catch(function (err) {
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  goShop: function () {
    wx.switchTab({ url: '/pages/index/index' })
  },
})
