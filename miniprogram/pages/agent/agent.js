const {
  agentRequest,
  statusLabel,
  statusClass,
  fmtTime,
} = require('../../utils/agent')

const app = getApp()

Page({
  data: {
    items: [],
    allItems: [],
    keyword: '',
    summary: { counts: {}, total: 0 },
    filters: [
      { label: '全部', value: '' },
      { label: '待接入', value: 'waiting' },
      { label: '人工中', value: 'human' },
      { label: 'AI 中', value: 'ai' },
      { label: '已结束', value: 'closed' },
    ],
    filter: '',
    agentName: '',
    loading: true,
    error: '',
  },

  onLoad: function () {
    if (!app.globalData.agentToken) {
      wx.redirectTo({ url: '/pages/role/role' })
      return
    }
    this.setData({ agentName: app.globalData.agentName || '演示客服' })
  },

  onShow: function () {
    if (app.globalData.agentToken) this.load()
  },

  onPullDownRefresh: function () {
    this.load().then(function () {
      wx.stopPullDownRefresh()
    })
  },

  setFilter: function (e) {
    this.setData({ filter: e.currentTarget.dataset.value || '' })
    this.load()
  },

  onKeyword: function (e) {
    const kw = (e.detail.value || '').trim().toLowerCase()
    this.setData({ keyword: kw })
    this.applyKeyword()
  },

  clearKeyword: function () {
    this.setData({ keyword: '' })
    this.applyKeyword()
  },

  /** 搜索只在前端过滤已加载的会话：列表本身不大，不值得为它加接口 */
  applyKeyword: function () {
    const kw = this.data.keyword
    const rows = this.data.allItems.filter(function (x) {
      if (!kw) return true
      return (x.clientId || '').toLowerCase().indexOf(kw) >= 0 ||
        (x.lastMessage || '').toLowerCase().indexOf(kw) >= 0 ||
        (x.handoffReason || '').toLowerCase().indexOf(kw) >= 0
    })
    this.setData({ items: rows })
  },

  load: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    const suffix = this.data.filter ? '?status=' + encodeURIComponent(this.data.filter) : ''
    return agentRequest('/api/chat/agent/conversations' + suffix)
      .then(function (r) {
        const rows = (r.items || []).map(function (x) {
          const cid = x.clientId || '匿名访客'
          return Object.assign({}, x, {
            statusText: statusLabel(x.status),
            statusClass: statusClass(x.status),
            timeText: fmtTime(x.updatedAt),
            avatarText: cid.slice(0, 1).toUpperCase(),
          })
        })
        that.setData({
          allItems: rows,
          summary: r.summary || { counts: {}, total: 0 },
          loading: false,
        })
        that.applyKeyword()
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  openConv: function (e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    wx.navigateTo({ url: '/pages/agentChat/agentChat?cid=' + encodeURIComponent(id) })
  },

  goRole: function () {
    wx.navigateTo({ url: '/pages/role/role' })
  },

  goUser: function () {
    app.setRole('user')
    wx.switchTab({ url: '/pages/index/index' })
  },

  logout: function () {
    const that = this
    wx.showModal({
      title: '退出客服登录',
      content: '退出后当前坐席令牌会清除，顾客端不受影响。确定吗？',
      success: function (res) {
        if (!res.confirm) return
        app.clearAgent()
        that.setData({ items: [], allItems: [] })
        wx.redirectTo({ url: '/pages/role/role' })
      },
    })
  },
})
