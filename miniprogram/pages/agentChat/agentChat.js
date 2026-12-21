const { assetUrl, money } = require('../../utils/request')
const { agentRequest, statusLabel, statusClass } = require('../../utils/agent')

const app = getApp()
const POLL_MS = 3000

function emptyStats() {
  return { orderCount: 0, paidAmount: 0, unpaid: 0, toShip: 0, refunding: 0 }
}

/** 订单状态 → 徽标配色（客服端一眼看出能不能改地址/发货） */
function orderStatusClass(status) {
  if (status === '已完成') return 'os-ok'
  if (status === '已发货') return 'os-ship'
  if (status === '待付款') return 'os-warn'
  if (status === '退款中' || status === '已退款') return 'os-out'
  return 'os-paid'
}

function decorateOrder(o) {
  const addr = o.address || {}
  const items = (o.items || []).map(function (it) {
    return Object.assign({}, it, {
      image: assetUrl(it.image),
      priceText: money(it.price),
      lineText: money(it.lineAmount != null ? it.lineAmount : (it.price || 0) * (it.qty || 1)),
    })
  })
  return Object.assign({}, o, {
    amountText: money(o.amount),
    items: items,
    statusClass: orderStatusClass(o.status),
    addressText: [addr.region, addr.detail].filter(Boolean).join(' '),
    hasAddress: !!(addr.name || addr.detail),
    createdText: String(o.createdAt || '').slice(5, 16),
  })
}

/** 会话消息里的订单卡（AI 发的、客服挂进来的都是同一结构） */
function decorateCard(card) {
  if (!card) return null
  const addr = card.address || {}
  return Object.assign({}, card, {
    amountText: money(card.amount),
    qtyText: card.qty ? '× ' + card.qty : '',
    addressText: [addr.region, addr.detail].filter(Boolean).join(' '),
    createdText: String(card.createdAt || '').slice(5, 16),
    statusClass: orderStatusClass(card.status),
    image: (card.items && card.items[0] && assetUrl(card.items[0].image)) || '',
  })
}

function decorateMsg(m) {
  return Object.assign({}, m, { card: decorateCard(m.card) })
}

Page({
  data: {
    cid: '',
    agentName: '',
    tab: 'chat',
    // ---- 会话 ----
    messages: [],
    draft: '',
    sending: false,
    loading: true,
    error: '',
    status: 'ai',
    statusText: '',
    statusShort: '',
    statusClass: 'st-ai',
    assignee: '',
    cursor: 0,
    polling: false,
    scrollInto: '',
    quick: [
      '您好，我是人工客服，请问有什么可以帮您？',
      '我帮您核实一下，请稍等。',
      '已经为您处理好了，还有其他需要吗？',
      '地址已经帮您改好，订单页面可以看到最新地址。',
    ],
    // ---- 顾客档案 ----
    customer: null,
    avatarText: '客',
    stats: emptyStats(),
    orders: [],
    addresses: [],
    customerLoading: false,
    customerError: '',
    // ---- 改地址弹层 ----
    addrShow: false,
    addrOrderId: '',
    addrSaving: false,
    addrForm: { name: '', phone: '', region: '', detail: '', syncToBook: true },
    // ---- 代发货弹层 ----
    shipShow: false,
    shipOrderId: '',
    shipNo: '',
    shipSaving: false,
    // ---- 备注弹层 ----
    remarkShow: false,
    remarkOrderId: '',
    remarkText: '',
    remarkSaving: false,
    // ---- 按单号挂订单 ----
    orderNo: '',
    attaching: false,
    // ---- 按单号反查归属 ----
    lookupNo: '',
    lookuping: false,
    lookupResult: null,
    // ---- 按手机号查订单 / 核身关联 ----
    phoneQuery: '',
    phoneLoading: false,
    phoneResult: null,
    claiming: false,
    // 反查区默认收起：主视线留给订单本身，找不到单再展开
    lookupOpen: false,
    // ---- 退款弹层 ----
    refundShow: false,
    refundOrderId: '',
    refundAmount: '',
    refundConfirm: false,
    refundReason: '',
    refundNote: '',
    refundReasons: ['尺寸/规格不合适', '商品有瑕疵', '不想要了', '物流太久', '拍错了'],
    refundSaving: false,
    // ---- 顾客地址簿编辑弹层 ----
    bookShow: false,
    bookSaving: false,
    bookForm: { id: '', name: '', phone: '', region: '', detail: '', setDefault: false },
    // ---- 顾客备注弹层 ----
    noteShow: false,
    noteSaving: false,
    noteText: '',
    phoneText: '',
  },

  onLoad: function (options) {
    if (!app.globalData.agentToken) {
      wx.redirectTo({ url: '/pages/role/role' })
      return
    }
    const cid = (options && options.cid) || ''
    if (!cid) {
      wx.showToast({ title: '会话不存在', icon: 'none' })
      return
    }
    this.setData({
      cid: cid,
      agentName: app.globalData.agentName || '演示客服',
    })
    this.loadAll()
    this.loadCustomer()
  },

  onShow: function () {
    if (this.data.cid && !this.data.loading) this.syncSession()
  },

  onHide: function () {
    this.stopPolling()
  },

  onUnload: function () {
    this.stopPolling()
  },

  // ---------------- 会话 ----------------

  loadAll: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/messages')
      .then(function (rows) {
        const list = (rows || []).map(decorateMsg)
        const cursor = list.length
          ? Math.max.apply(null, list.map(function (m) { return m.createdMs || 0 }))
          : 0
        that.setData({ messages: list, cursor: cursor, loading: false })
        that.scrollToBottom()
        that.syncSession()
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  /** 用用户侧 session 接口拿状态与增量消息：人工回复和顾客新消息都会在这里出现 */
  syncSession: function () {
    const that = this
    const path = '/api/chat/session?conversationId=' +
      encodeURIComponent(this.data.cid) + '&since=' + this.data.cursor
    agentRequest(path)
      .then(function (s) {
        const status = s.status || 'ai'
        let text = statusLabel(status)
        if (status === 'waiting') text = '顾客等待接入 · 请点「接入会话」'
        else if (status === 'human') {
          text = s.assignee === that.data.agentName
            ? '你正在为顾客服务'
            : '人工服务中 · ' + (s.assignee || '')
        }
        that.setData({
          status: status,
          statusText: text,
          statusShort: statusLabel(status),
          statusClass: statusClass(status),
          assignee: s.assignee || '',
        })
        if (s.messages && s.messages.length) {
          const incoming = s.messages
            .map(decorateMsg)
            .filter(function (m) {
              return !that.data.messages.some(function (old) { return old.id === m.id })
            })
          if (incoming.length) {
            that.setData({
              messages: that.data.messages.concat(incoming),
              cursor: s.cursor || that.data.cursor,
            })
            that.scrollToBottom()
          } else {
            that.setData({ cursor: s.cursor || that.data.cursor })
          }
        }
        that.updatePolling()
      })
      .catch(function () { /* 轮询失败静默重试，不打扰客服 */ })
  },

  updatePolling: function () {
    const need = this.data.status === 'waiting' || this.data.status === 'human'
    if (need && !this.data.polling) {
      const that = this
      this.setData({ polling: true })
      this._timer = setInterval(function () { that.syncSession() }, POLL_MS)
    } else if (!need && this.data.polling) {
      this.stopPolling()
    }
  },

  stopPolling: function () {
    if (this._timer) {
      clearInterval(this._timer)
      this._timer = null
    }
    if (this.data.polling) this.setData({ polling: false })
  },

  scrollToBottom: function () {
    const list = this.data.messages
    if (list.length) {
      this.setData({ scrollInto: 'msg-' + list[list.length - 1].id })
    }
  },

  onDraft: function (e) {
    this.setData({ draft: e.detail.value || '' })
  },

  quickTap: function (e) {
    this.setData({ draft: e.currentTarget.dataset.text || '' })
  },

  /** AI 回复当草稿采纳：填进输入框，坐席可改完再发，避免手打一遍 */
  adoptDraft: function (e) {
    const text = e.currentTarget.dataset.content || ''
    if (!text) return
    if (this.data.status !== 'human') {
      wx.showToast({ title: '请先接入会话', icon: 'none' })
      return
    }
    this.setData({ draft: text })
    wx.showToast({ title: '已填入输入框，可修改后发送', icon: 'none' })
  },

  claim: function () {
    const that = this
    agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/claim', {
      method: 'POST',
    })
      .then(function () {
        wx.showToast({ title: '已接入', icon: 'success' })
        that.syncSession()
        that.loadCustomer()
      })
      .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
  },

  send: function () {
    const that = this
    const text = (this.data.draft || '').trim()
    if (!text || this.data.sending) return
    if (this.data.status !== 'human') {
      wx.showToast({ title: '请先接入会话', icon: 'none' })
      return
    }
    this.setData({ sending: true, draft: '' })
    agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/reply', {
      method: 'POST',
      data: {
        conversationId: this.data.cid,
        content: text,
      },
    })
      .then(function () {
        that.setData({ sending: false })
        that.loadAll()
      })
      .catch(function (err) {
        that.setData({ sending: false, draft: text })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  release: function () {
    const that = this
    wx.showModal({
      title: '移交 AI',
      content: '移交后会话交回智能客服继续服务，确定吗？',
      success: function (res) {
        if (!res.confirm) return
        agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(that.data.cid) + '/release', {
          method: 'POST',
          data: { conversationId: that.data.cid, note: '客服已处理完成' },
        })
          .then(function () {
            wx.showToast({ title: '已移交 AI', icon: 'success' })
            that.syncSession()
          })
          .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
      },
    })
  },

  close: function () {
    const that = this
    wx.showModal({
      title: '结束会话',
      content: '结束后顾客需重新发起咨询，确定吗？',
      success: function (res) {
        if (!res.confirm) return
        agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(that.data.cid) + '/close', {
          method: 'POST',
          data: { conversationId: that.data.cid, note: '' },
        })
          .then(function () {
            wx.showToast({ title: '已结束', icon: 'success' })
            that.syncSession()
          })
          .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
      },
    })
  },

  // ---------------- 顾客档案 / 订单 ----------------

  loadCustomer: function () {
    const that = this
    this.setData({ customerLoading: true, customerError: '' })
    return agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/customer')
      .then(function (p) {
        const name = p.name || '微信用户'
        that.setData({
          customer: p,
          avatarText: name.slice(0, 1),
          stats: p.stats || emptyStats(),
          orders: (p.orders || []).map(decorateOrder),
          addresses: p.addresses || [],
          // WXML 里不能 join，手机号列表在这里先拼好
          phoneText: (p.phones || []).join(' / ') || '未留',
          customerLoading: false,
        })
      })
      .catch(function (err) {
        that.setData({ customerLoading: false, customerError: err.message })
      })
  },

  switchTab: function (e) {
    const tab = e.currentTarget.dataset.tab || 'chat'
    this.setData({ tab: tab })
    if (tab !== 'chat') this.loadCustomer()
  },

  /** 反查区展开/收起 */
  toggleLookup: function () {
    this.setData({ lookupOpen: !this.data.lookupOpen })
  },

  /** 输入订单号把这一单挂进当前会话：抖音/淘宝客服台里最常用的一步 */
  onOrderNo: function (e) {
    this.setData({ orderNo: e.detail.value || '' })
  },

  attachOrder: function () {
    const that = this
    const no = (this.data.orderNo || '').trim()
    if (!no) {
      wx.showToast({ title: '请输入订单号', icon: 'none' })
      return
    }
    if (this.data.status !== 'human') {
      wx.showToast({ title: '请先接入会话', icon: 'none' })
      return
    }
    if (this.data.attaching) return
    this.setData({ attaching: true })
    agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/attach-order', {
      method: 'POST',
      data: { conversationId: this.data.cid, orderNo: no },
    })
      .then(function () {
        that.setData({ attaching: false, orderNo: '', tab: 'chat' })
        wx.showToast({ title: '已发送订单信息', icon: 'success' })
        that.loadAll()
      })
      .catch(function (err) {
        that.setData({ attaching: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  /** 从订单列表面板里把某一单挂进会话 */
  attachFromList: function (e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    this.setData({ orderNo: id })
    this.attachOrder()
  },

  /** 顾客说的单号不在列表里：按号反查归属，当场给出原因 */
  onLookupNo: function (e) {
    this.setData({ lookupNo: e.detail.value || '' })
  },

  doLookup: function () {
    const that = this
    const no = (this.data.lookupNo || '').trim()
    if (!no) {
      wx.showToast({ title: '请输入订单号', icon: 'none' })
      return
    }
    if (this.data.lookuping) return
    this.setData({ lookuping: true })
    agentRequest(
      '/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) +
      '/lookup-order?orderNo=' + encodeURIComponent(no)
    )
      .then(function (r) {
        that.setData({ lookuping: false, lookupResult: r })
      })
      .catch(function (err) {
        that.setData({ lookuping: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  /** 按手机号查顾客订单：只读，先看清归属再决定要不要关联 */
  onPhoneQuery: function (e) {
    this.setData({ phoneQuery: e.detail.value || '' })
  },

  pickPhone: function (e) {
    const phone = e.currentTarget.dataset.phone || ''
    if (!phone) return
    this.setData({ phoneQuery: phone })
    this.doPhoneQuery()
  },

  doPhoneQuery: function () {
    const that = this
    const phone = (this.data.phoneQuery || '').trim()
    if (!/^1[3-9]\d{9}$/.test(phone)) {
      wx.showToast({ title: '请输入 11 位手机号', icon: 'none' })
      return
    }
    if (this.data.phoneLoading) return
    this.setData({ phoneLoading: true, phoneResult: null })
    agentRequest(
      '/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) +
      '/orders-by-phone?phone=' + encodeURIComponent(phone)
    )
      .then(function (r) {
        that.setData({ phoneLoading: false, phoneResult: r })
        if (!r.count) wx.showToast({ title: '这个号码名下没有订单', icon: 'none' })
      })
      .catch(function (err) {
        that.setData({ phoneLoading: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  /** 核验通过后把订单关联到当前顾客（会改订单归属，写系统消息） */
  claimByPhone: function () {
    const that = this
    const phone = (this.data.phoneQuery || '').trim()
    if (!phone || this.data.claiming) return
    wx.showModal({
      title: '关联订单',
      content: '确认已与顾客核对过手机号？关联后这些订单会归属到当前顾客，并写一条会话通知。',
      success: function (res) {
        if (!res.confirm) return
        that.setData({ claiming: true })
        agentRequest(
          '/api/chat/agent/conversations/' + encodeURIComponent(that.data.cid) + '/claim-orders',
          { method: 'POST', data: { conversationId: that.data.cid, phone: phone } }
        )
          .then(function (r) {
            that.setData({ claiming: false, phoneResult: null })
            wx.showToast({ title: '已关联 ' + (r.claimed || []).length + ' 笔订单', icon: 'success' })
            const p = r.profile || null
            if (p) {
              const name = p.name || '微信用户'
              that.setData({
                customer: p,
                avatarText: name.slice(0, 1),
                stats: p.stats || emptyStats(),
                orders: (p.orders || []).map(decorateOrder),
                addresses: p.addresses || [],
              })
            } else {
              that.loadCustomer()
            }
            that.loadAll()
          })
          .catch(function (err) {
            that.setData({ claiming: false })
            wx.showToast({ title: err.message, icon: 'none', duration: 3000 })
          })
      },
    })
  },

  /** 把「地址修改卡」推给顾客：可改的单直接推，已锁定的也会推但卡上说明原因 */
  sendAddrCard: function (e) {
    const that = this
    const id = e.currentTarget.dataset.id
    if (!id) return
    if (this.data.status !== 'human') {
      wx.showToast({ title: '请先接入会话', icon: 'none' })
      return
    }
    if (this.data.attaching) return
    this.setData({ attaching: true })
    agentRequest('/api/chat/agent/orders/' + encodeURIComponent(id) + '/address-card', {
      method: 'POST',
      data: { conversationId: this.data.cid },
    })
      .then(function (r) {
        that.setData({ attaching: false, tab: 'chat' })
        wx.showToast({
          title: r && r.canEdit ? '已发送改地址卡' : '已发送（该单地址已锁定）',
          icon: 'none',
        })
        that.loadAll()
      })
      .catch(function (err) {
        that.setData({ attaching: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  /** 把订单摘要直接发进会话，顾客不用自己去找订单号 */
  notifyOrder: function (e) {
    const id = e.currentTarget.dataset.id
    const order = this.data.orders.filter(function (o) { return o.id === id })[0]
    if (!order) return
    if (this.data.status !== 'human') {
      wx.showToast({ title: '请先接入会话', icon: 'none' })
      return
    }
    const lines = [
      '为您核对订单 ' + order.id,
      '商品：' + (order.product || '—') + ' × ' + order.qty,
      '金额：¥' + order.amountText,
      '状态：' + order.status,
    ]
    if (order.logistics) lines.push('物流：' + order.logistics)
    if (order.addressText) lines.push('收货：' + order.addressText)
    const that = this
    agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/reply', {
      method: 'POST',
      data: { conversationId: this.data.cid, content: lines.join('\n') },
    })
      .then(function () {
        wx.showToast({ title: '已同步给顾客', icon: 'success' })
        that.setData({ tab: 'chat' })
        that.loadAll()
      })
      .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
  },

  copyId: function (e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    wx.setClipboardData({
      data: id,
      success: function () { wx.showToast({ title: '单号已复制', icon: 'none' }) },
    })
  },

  // ---------------- 改地址 ----------------

  openAddr: function (e) {
    const id = e.currentTarget.dataset.id
    const order = this.data.orders.filter(function (o) { return o.id === id })[0]
    if (!order) return
    const addr = order.address || {}
    // 订单没留地址时，用顾客地址簿的默认地址兜底，客服少敲几个字
    const fallback = this.data.addresses[0] || {}
    this.setData({
      addrShow: true,
      addrOrderId: id,
      addrForm: {
        name: addr.name || fallback.name || '',
        phone: addr.phone || fallback.phone || '',
        region: addr.region || fallback.region || '',
        detail: addr.detail || fallback.detail || '',
        syncToBook: true,
      },
    })
  },

  closeAddr: function () {
    this.setData({ addrShow: false })
  },

  noop: function () {},

  onAddrInput: function (e) {
    const field = e.currentTarget.dataset.field
    const form = Object.assign({}, this.data.addrForm)
    form[field] = e.detail.value || ''
    this.setData({ addrForm: form })
  },

  onRegionChange: function (e) {
    const value = e.detail.value || []
    const form = Object.assign({}, this.data.addrForm)
    form.region = value.join(' ')
    this.setData({ addrForm: form })
  },

  toggleSync: function () {
    const form = Object.assign({}, this.data.addrForm)
    form.syncToBook = !form.syncToBook
    this.setData({ addrForm: form })
  },

  saveAddr: function () {
    const that = this
    const f = this.data.addrForm
    if (!f.name.trim() || !f.phone.trim() || !f.detail.trim()) {
      wx.showToast({ title: '收货人、手机号、详细地址都要填', icon: 'none' })
      return
    }
    if (this.data.addrSaving) return
    this.setData({ addrSaving: true })
    agentRequest('/api/chat/agent/orders/' + encodeURIComponent(this.data.addrOrderId) + '/address', {
      method: 'PATCH',
      data: {
        conversationId: this.data.cid,
        name: f.name,
        phone: f.phone,
        region: f.region,
        detail: f.detail,
        syncToBook: f.syncToBook,
      },
    })
      .then(function () {
        that.setData({ addrSaving: false, addrShow: false })
        wx.showToast({ title: '地址已修改', icon: 'success' })
        that.loadCustomer()
        that.syncSession()
      })
      .catch(function (err) {
        that.setData({ addrSaving: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  // ---------------- 代发货 ----------------

  openShip: function (e) {
    this.setData({
      shipShow: true,
      shipOrderId: e.currentTarget.dataset.id || '',
      shipNo: '',
    })
  },

  closeShip: function () {
    this.setData({ shipShow: false })
  },

  onShipInput: function (e) {
    this.setData({ shipNo: e.detail.value || '' })
  },

  saveShip: function () {
    const that = this
    if (this.data.shipSaving) return
    this.setData({ shipSaving: true })
    agentRequest('/api/chat/agent/orders/' + encodeURIComponent(this.data.shipOrderId) + '/ship', {
      method: 'POST',
      data: { conversationId: this.data.cid, logistics: this.data.shipNo },
    })
      .then(function () {
        that.setData({ shipSaving: false, shipShow: false })
        wx.showToast({ title: '已发货', icon: 'success' })
        that.loadCustomer()
        that.syncSession()
      })
      .catch(function (err) {
        that.setData({ shipSaving: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  // ---------------- 备注 ----------------

  openRemark: function (e) {
    const id = e.currentTarget.dataset.id
    const order = this.data.orders.filter(function (o) { return o.id === id })[0]
    this.setData({
      remarkShow: true,
      remarkOrderId: id,
      remarkText: (order && order.remark) || '',
    })
  },

  closeRemark: function () {
    this.setData({ remarkShow: false })
  },

  onRemarkInput: function (e) {
    this.setData({ remarkText: e.detail.value || '' })
  },

  saveRemark: function () {
    const that = this
    if (this.data.remarkSaving) return
    this.setData({ remarkSaving: true })
    agentRequest('/api/chat/agent/orders/' + encodeURIComponent(this.data.remarkOrderId) + '/remark', {
      method: 'POST',
      data: { conversationId: this.data.cid, remark: this.data.remarkText },
    })
      .then(function () {
        that.setData({ remarkSaving: false, remarkShow: false })
        wx.showToast({ title: '备注已保存', icon: 'success' })
        that.loadCustomer()
      })
      .catch(function (err) {
        that.setData({ remarkSaving: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },


  // ---------------- 退款 ----------------

  /** 已付款/已发货 → 提交退款申请；退款中 → 确认退款到账。同一个弹层两种话术 */
  openRefund: function (e) {
    const id = e.currentTarget.dataset.id
    const order = this.data.orders.filter(function (o) { return o.id === id })[0]
    if (!order) return
    if (!order.canRefund && !order.canConfirmRefund) {
      wx.showToast({
        title: order.status === '已退款' ? '这单已经退款完成' : '当前状态不能退款',
        icon: 'none',
      })
      return
    }
    if (this.data.status !== 'human') {
      wx.showToast({ title: '请先接入会话', icon: 'none' })
      return
    }
    this.setData({
      refundShow: true,
      refundOrderId: id,
      refundAmount: order.amountText,
      refundConfirm: !!order.canConfirmRefund,
      refundReason: order.refundReason || '',
      refundNote: '',
    })
  },

  closeRefund: function () {
    this.setData({ refundShow: false })
  },

  pickRefundReason: function (e) {
    this.setData({ refundReason: e.currentTarget.dataset.v || '' })
  },

  onRefundNote: function (e) {
    this.setData({ refundNote: e.detail.value || '' })
  },

  saveRefund: function () {
    const that = this
    if (this.data.refundSaving) return
    const reason = [this.data.refundReason, this.data.refundNote]
      .filter(function (x) { return x && String(x).trim() })
      .join(' · ')
    this.setData({ refundSaving: true })
    agentRequest('/api/chat/agent/orders/' + encodeURIComponent(this.data.refundOrderId) + '/refund', {
      method: 'POST',
      data: { conversationId: this.data.cid, reason: reason },
    })
      .then(function (r) {
        that.setData({ refundSaving: false, refundShow: false })
        const st = (r && r.order && r.order.status) || ''
        wx.showToast({ title: st === '已退款' ? '已确认退款到账' : '退款申请已提交', icon: 'success' })
        that.loadCustomer()
        that.syncSession()
      })
      .catch(function (err) {
        that.setData({ refundSaving: false })
        wx.showToast({ title: err.message, icon: 'none', duration: 3000 })
      })
  },

  // ---------------- 顾客地址簿（客服代录） ----------------

  openBook: function (e) {
    const id = e.currentTarget.dataset.id || ''
    const addr = id
      ? this.data.addresses.filter(function (a) { return a.id === id })[0]
      : null
    if (this.data.status !== 'human') {
      wx.showToast({ title: '请先接入会话', icon: 'none' })
      return
    }
    this.setData({
      bookShow: true,
      bookForm: addr
        ? {
            id: addr.id,
            name: addr.name || '',
            phone: addr.phone || '',
            region: addr.region || '',
            detail: addr.detail || '',
            setDefault: !!addr.isDefault,
          }
        : { id: '', name: '', phone: '', region: '', detail: '', setDefault: false },
    })
  },

  closeBook: function () {
    this.setData({ bookShow: false })
  },

  onBookInput: function (e) {
    const field = e.currentTarget.dataset.field
    const form = Object.assign({}, this.data.bookForm)
    form[field] = e.detail.value || ''
    this.setData({ bookForm: form })
  },

  onBookRegion: function (e) {
    const form = Object.assign({}, this.data.bookForm)
    form.region = (e.detail.value || []).join(' ')
    this.setData({ bookForm: form })
  },

  toggleBookDefault: function () {
    const form = Object.assign({}, this.data.bookForm)
    form.setDefault = !form.setDefault
    this.setData({ bookForm: form })
  },

  saveBook: function () {
    const that = this
    const f = this.data.bookForm
    if (!f.name.trim() || !f.phone.trim() || !f.detail.trim()) {
      wx.showToast({ title: '收货人、手机号、详细地址都要填', icon: 'none' })
      return
    }
    if (this.data.bookSaving) return
    this.setData({ bookSaving: true })
    agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/addresses', {
      method: 'POST',
      data: {
        conversationId: this.data.cid,
        id: f.id,
        name: f.name,
        phone: f.phone,
        region: f.region,
        detail: f.detail,
        setDefault: f.setDefault,
      },
    })
      .then(function (r) {
        that.setData({ bookSaving: false, bookShow: false })
        wx.showToast({ title: (r && r.action) || '已保存', icon: 'success' })
        that.loadCustomer()
      })
      .catch(function (err) {
        that.setData({ bookSaving: false })
        wx.showToast({ title: err.message, icon: 'none', duration: 3000 })
      })
  },

  // ---------------- 顾客备注 ----------------

  openNote: function () {
    this.setData({ noteShow: true, noteText: (this.data.customer && this.data.customer.customerNote) || '' })
  },

  closeNote: function () {
    this.setData({ noteShow: false })
  },

  onNoteInput: function (e) {
    this.setData({ noteText: e.detail.value || '' })
  },

  saveNote: function () {
    const that = this
    if (this.data.noteSaving) return
    this.setData({ noteSaving: true })
    agentRequest('/api/chat/agent/conversations/' + encodeURIComponent(this.data.cid) + '/customer-note', {
      method: 'POST',
      data: { conversationId: this.data.cid, note: this.data.noteText },
    })
      .then(function () {
        that.setData({ noteSaving: false, noteShow: false })
        wx.showToast({ title: '备注已保存', icon: 'success' })
        that.loadCustomer()
      })
      .catch(function (err) {
        that.setData({ noteSaving: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  goList: function () {
    wx.navigateBack({ delta: 1 })
  },
})
