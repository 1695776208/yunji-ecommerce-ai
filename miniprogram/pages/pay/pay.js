const { request, money } = require('../../utils/request')

// 页面展示的收款码图片
const QR_URL = '/assets/alipay-qr.png'

Page({
  data: {
    id: '',
    amountText: '0',
    qrUrl: QR_URL,
    submitting: false,
  },

  onLoad: function (options) {
    const id = (options && options.id) || ''
    this.setData({ id: id })
    if (!id) {
      wx.showModal({ title: '参数错误', content: '缺少订单号', showCancel: false })
      return
    }
    this.loadOrder()
  },

  /** 以服务端订单金额为准，不信 URL 传来的数字 */
  loadOrder: function () {
    const that = this
    request('/api/orders/' + this.data.id)
      .then(function (o) {
        that.setData({ amountText: money(o.amount) })
      })
      .catch(function (err) {
        wx.showModal({
          title: '加载失败',
          content: err.message,
          showCancel: false,
        })
      })
  },

  previewQr: function () {
    wx.previewImage({ current: QR_URL, urls: [QR_URL] })
  },

  /** 确认收款：调用后端接口更新订单状态 */
  confirmPaid: function (title, content) {
    const that = this
    if (this.data.submitting) return
    wx.showModal({
      title: title,
      content: content,
      confirmText: '确认',
      success: function (res) {
        if (!res.confirm) return
        that.setData({ submitting: true })
        request('/api/pay/mock-pay', {
          method: 'POST',
          data: { orderId: that.data.id },
          timeout: 30000,
        })
          .then(function () {
            that.setData({ submitting: false })
            wx.showToast({ title: '支付成功', icon: 'success' })
            setTimeout(function () {
              wx.redirectTo({ url: '/pages/orderDetail/orderDetail?id=' + that.data.id })
            }, 800)
          })
          .catch(function (err) {
            that.setData({ submitting: false })
            wx.showModal({ title: '操作失败', content: err.message, showCancel: false })
          })
      },
    })
  },

  paid: function () {
    this.confirmPaid(
      '确认付款',
      '请确认已完成支付宝扫码付款，确认后订单状态将更新。'
    )
  },

  skip: function () {
    this.confirmPaid(
      '跳过支付',
      '确定跳过本次支付吗？订单状态将标记为已付款。'
    )
  },
})
