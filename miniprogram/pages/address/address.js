const { request } = require('../../utils/request')

Page({
  data: {
    list: [],
    pick: false,
    loading: true,
    error: '',
  },

  onLoad: function (options) {
    this.setData({ pick: !!(options && options.pick) })
    wx.setNavigationBarTitle({ title: options && options.pick ? '选择收货地址' : '收货地址' })
  },

  onShow: function () {
    this.load()
  },

  load: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    request('/api/shop/addresses')
      .then(function (list) {
        that.setData({ list: list || [], loading: false })
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  /** 选中即返回：确认订单页 onShow 会读这个 id */
  pickOne: function (e) {
    if (!this.data.pick) return
    const id = e.currentTarget.dataset.id
    try {
      wx.setStorageSync('pickedAddressId', id)
    } catch (err) {}
    wx.navigateBack()
  },

  goEdit: function (e) {
    const id = e.currentTarget.dataset.id || ''
    wx.navigateTo({ url: '/pages/addressEdit/addressEdit?id=' + id })
  },

  goAdd: function () {
    wx.navigateTo({ url: '/pages/addressEdit/addressEdit' })
  },

  remove: function (e) {
    const that = this
    const id = e.currentTarget.dataset.id
    wx.showModal({
      title: '删除地址',
      content: '确定删除这个收货地址吗？已下单的订单不受影响。',
      success: function (res) {
        if (!res.confirm) return
        request('/api/shop/addresses/' + id, { method: 'DELETE' })
          .then(function () {
            wx.showToast({ title: '已删除', icon: 'none' })
            that.load()
          })
          .catch(function (err) {
            wx.showToast({ title: err.message, icon: 'none' })
          })
      },
    })
  },
})
