const { request, BASE_URL } = require('./utils/request')

/** 生成一个设备级用户标识。没有接微信登录，所以用它区分「谁的地址/购物车/订单」。 */
function makeClientId() {
  const rand = Math.random().toString(36).slice(2, 10)
  return 'wx-' + Date.now().toString(36) + '-' + rand
}

App({
  globalData: {
    baseUrl: BASE_URL,
    clientId: '',
    // 昵称：默认给一个中性的占位，用户可在「个人中心」改
    nickname: '微信用户',
    health: null,
    // 演示双角色：user=顾客端，agent=客服端；一键登录后写本地，下次进入保持身份
    role: 'user',
    agentToken: '',
    agentName: '',
    // tabBar 页面跳转参数透传（wx.switchTab 不支持 query）
    pendingKeyword: '',
    pendingPlatform: '',
  },

  /** 切换演示身份：user 只清角色，不动客服令牌，方便来回切 */
  setRole: function (role) {
    const next = role === 'agent' ? 'agent' : 'user'
    this.globalData.role = next
    try {
      wx.setStorageSync('app_role', next)
    } catch (e) {}
  },

  /** 保存客服一键登录结果；令牌只存本地，不回显口令 */
  setAgent: function (token, name) {
    this.globalData.agentToken = token || ''
    this.globalData.agentName = name || this.globalData.agentName
    this.globalData.role = 'agent'
    try {
      wx.setStorageSync('agent_token', this.globalData.agentToken)
      wx.setStorageSync('agent_name', this.globalData.agentName)
      wx.setStorageSync('app_role', 'agent')
    } catch (e) {}
  },

  /** 退出客服身份：清令牌，避免过期令牌一直带在请求头 */
  clearAgent: function () {
    this.globalData.agentToken = ''
    this.globalData.agentName = ''
    this.globalData.role = 'user'
    try {
      wx.removeStorageSync('agent_token')
      wx.removeStorageSync('agent_name')
      wx.setStorageSync('app_role', 'user')
    } catch (e) {}
  },

  onLaunch: function () {
    let cid = ''
    try {
      cid = wx.getStorageSync('clientId') || ''
    } catch (e) {
      cid = ''
    }
    if (!cid) {
      cid = makeClientId()
      try {
        wx.setStorageSync('clientId', cid)
      } catch (e) {
        // 存储失败不致命：本次运行内仍可用，只是重启后会换新标识
      }
    }
    let nickname = ''
    try {
      nickname = wx.getStorageSync('nickname') || ''
    } catch (e) {
      nickname = ''
    }
    this.globalData.clientId = cid
    this.globalData.nickname = nickname || '微信用户'

    // 演示身份：默认顾客；客服一键登录后这里会恢复客服态
    let role = ''
    let token = ''
    let agentName = ''
    try {
      role = wx.getStorageSync('app_role') || ''
      token = wx.getStorageSync('agent_token') || ''
      agentName = wx.getStorageSync('agent_name') || ''
    } catch (e) {
      role = ''
      token = ''
      agentName = ''
    }
    this.globalData.role = role === 'agent' ? 'agent' : 'user'
    this.globalData.agentToken = token
    this.globalData.agentName = agentName

    // 启动时探一次后端，连不上就直接提示，避免每个页面各报一次错
    const that = this
    request('/api/health')
      .then(function (data) {
        that.globalData.health = data
      })
      .catch(function (err) {
        wx.showModal({
          title: '连不上后端',
          content:
            '请确认电脑上的后端已启动（双击 start.bat），并在「详情 → 本地设置」勾选「不校验合法域名」。\n\n' +
            err.message,
          showCancel: false,
        })
      })
  },
})
