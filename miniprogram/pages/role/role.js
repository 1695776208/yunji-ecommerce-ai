const { request } = require('../../utils/request')

const app = getApp()

Page({
  data: {
    role: 'user',
    agentName: '',
    agentReady: false,
    quickLogin: true,
    configNote: '演示模式：客服一键登录，无需口令',
    logging: false,
  },

  onShow: function () {
    this.setData({
      role: app.globalData.role || 'user',
      agentName: app.globalData.agentName || '',
      agentReady: !!app.globalData.agentToken,
    })
    this.loadConfig()
  },

  loadConfig: function () {
    const that = this
    request('/api/chat/agent/config', { withClient: false })
      .then(function (c) {
        that.setData({
          quickLogin: !!c.quickLogin,
          configNote: c.note || '演示模式：客服一键登录，无需口令',
        })
      })
      .catch(function () {
        that.setData({ quickLogin: false, configNote: '未能读取坐席配置，请确认后端已启动' })
      })
  },

  /** 顾客端：不需要登录，直接沿用设备 clientId */
  enterUser: function () {
    app.setRole('user')
    wx.showToast({ title: '已进入顾客端', icon: 'success' })
    const that = this
    setTimeout(function () { that.goHome() }, 500)
  },

  /** 客服端：服务端一键签发坐席令牌，演示不用输口令 */
  enterAgent: function () {
    const that = this
    if (!this.data.quickLogin) {
      wx.showModal({
        title: '一键登录未开启',
        content: this.data.configNote,
        showCancel: false,
      })
      return
    }
    if (this.data.logging) return
    this.setData({ logging: true })
    request('/api/chat/agent/quick-login', {
      method: 'POST',
      withClient: false,
      data: { name: '演示客服' },
    })
      .then(function (r) {
        app.setAgent(r.token, r.agent)
        wx.showToast({ title: '客服已登录', icon: 'success' })
        setTimeout(function () {
          wx.navigateTo({ url: '/pages/agent/agent' })
        }, 500)
      })
      .catch(function (err) {
        wx.showToast({ title: err.message, icon: 'none' })
      })
      .then(function () {
        that.setData({ logging: false })
      })
  },

  goAgentList: function () {
    if (!app.globalData.agentToken) {
      wx.showToast({ title: '请先一键登录客服', icon: 'none' })
      return
    }
    wx.navigateTo({ url: '/pages/agent/agent' })
  },

  goHome: function () {
    wx.switchTab({ url: '/pages/index/index' })
  },

  goChat: function () {
    wx.navigateTo({ url: '/pages/chat/chat' })
  },
})
