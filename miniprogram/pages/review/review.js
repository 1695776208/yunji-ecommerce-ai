const { request } = require('../../utils/request')

const app = getApp()

Page({
  data: {
    orderId: '',
    order: null,
    rating: 5,
    ratings: [1, 2, 3, 4, 5],
    content: '',
    nickname: '',
    submitting: false,
    loading: true,
    error: '',
  },

  onLoad: function (options) {
    const id = (options && options.orderId) || ''
    this.setData({ orderId: id, nickname: app.globalData.nickname || '' })
    if (!id) {
      this.setData({ loading: false, error: '缺少订单号' })
      return
    }
    this.load(id)
  },

  load: function (id) {
    const that = this
    request('/api/orders/' + id)
      .then(function (o) {
        that.setData({ order: o, loading: false })
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  onRating: function (e) {
    this.setData({ rating: Number(e.currentTarget.dataset.n) })
  },

  onContent: function (e) {
    this.setData({ content: (e.detail.value || '').slice(0, 200) })
  },

  onNickname: function (e) {
    this.setData({ nickname: (e.detail.value || '').slice(0, 16) })
  },

  submit: function () {
    const that = this
    if (this.data.submitting) return
    if (!this.data.content.trim()) {
      return wx.showToast({ title: '请写点评价内容', icon: 'none' })
    }
    this.setData({ submitting: true })
    request('/api/shop/reviews', {
      method: 'POST',
      data: {
        orderId: this.data.orderId,
        rating: this.data.rating,
        content: this.data.content.trim(),
        nickname: this.data.nickname.trim(),
      },
    })
      .then(function () {
        that.setData({ submitting: false })
        wx.showToast({ title: '评价已提交', icon: 'success' })
        setTimeout(function () { wx.navigateBack() }, 600)
      })
      .catch(function (err) {
        that.setData({ submitting: false })
        wx.showModal({ title: '提交失败', content: err.message, showCancel: false })
      })
  },
})
