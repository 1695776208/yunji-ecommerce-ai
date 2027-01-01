const { request, assetUrl, money } = require('../../utils/request')

const app = getApp()

/** 会话 id 按用户隔离：不同 clientId 的对话不会串在一起 */
function convId() {
  return 'mp-' + (app.globalData.clientId || 'anon')
}

/**
 * 人工坐席闭环：
 * - status=ai         AI 自动回复
 * - status=waiting    已转人工，等待坐席接入；用户消息不再触发 AI
 * - status=human      坐席已接入，用户消息由坐席回复
 * 用户端每 3 秒调 /chat/session 拉增量消息（游标 created_ms），坐席回复 3 秒内可见。
 */
const POLL_MS = 3000

const QUICK = [
  '不是要退货，我就想问316和304内胆有什么区别',
  '急着用，今天拍露营椅店里有现成的吗',
  '搬家了忘了切换默认收货点，麻烦重新弄到新小区',
  '物流一直卡在揽收没动静咋回事',
]

/** 订单卡 / 地址卡：后端把 meta 存成 JSON，AI 回复与客服回复都会带同一份结构 */
function decorateCard(card) {
  if (!card) return null
  const addr = card.address || {}
  const items = card.items || []
  // 卡片头图：优先用后端给的 image，老数据回落到明细第一条，和订单列表同一口径
  const rawImage = card.image || (items[0] && items[0].image) || ''
  const out = Object.assign({}, card, {
    amountText: money(card.amount),
    qtyText: card.qty ? '× ' + card.qty : '',
    addressText: [addr.region, addr.detail].filter(Boolean).join(' '),
    createdText: String(card.createdAt || '').slice(5, 16),
    statusClass: cardClass(card.status),
    image: assetUrl(rawImage),
    isAddress: card.kind === 'address_card',
  })
  if (out.isAddress) {
    // 地址卡表单的初值就是订单当前地址，顾客只改要改的那几项
    out.form = {
      name: addr.name || '',
      phone: addr.phone || '',
      region: addr.region || '',
      detail: addr.detail || '',
    }
  }
  return out
}

function decorateMsg(m) {
  const out = Object.assign({}, m, { card: decorateCard(m.card) })
  // AI 的「意图 xx · 来源 xx」对顾客是噪音，只在卡片上留一句「依据」
  if (m.role === 'ai' && m.card) out.meta = ''
  return out
}

/** 卡片状态 → 配色 */
function cardClass(status) {
  if (status === '已完成') return 'oc-ok'
  if (status === '已发货') return 'oc-ship'
  if (status === '待付款') return 'oc-warn'
  if (status === '退款中' || status === '已退款') return 'oc-out'
  return 'oc-paid'
}

Page({
  data: {
    messages: [],
    draft: '',
    productId: '',
    product: null,
    sending: false,
    loading: true,
    error: '',
    quick: QUICK,
    sessionStatus: 'ai',
    statusText: '',
    assignee: '',
    cursor: 0,
    polling: false,
    // 我的订单（用于「查最近订单」和切换）
    myOrders: [],
    ordersLoading: false,
    showOrders: false,
    ordersLoaded: false,
    // 订单卡片提示条：卡片上的按钮需要接口能力时给出说明
    cardTip: '',
    // 选中的订单：填进输入框后给意图快捷项，不自动发送
    selectedOrderId: '',
    // 地址卡：卡片上只放一个按钮，点开才是底部弹层表单（对齐抖音/云集客服的做法）
    addrShow: false,
    addrMid: '',
    addrCard: null,
    addrForm: { name: '', phone: '', region: '', detail: '', syncToBook: false },
    addrSaving: false,
    // 地址簿（弹层里可一键带入）
    addrBook: [],
    bookLoaded: false,
    // 订单列表为空时「用下单手机号找回」
    claimPhone: '',
    claiming: false,
  },

  onLoad: function (options) {
    const pid = (options && options.productId) || ''
    // 从订单列表「联系客服」进来：把单号填好并给意图快捷项，不替顾客发问
    const oid = (options && options.orderId) || ''
    this.setData({ productId: pid })
    if (oid) this.setData({ selectedOrderId: oid, draft: '订单 ' + oid + ' ' })
    this.load()
    if (pid) this.loadProduct(pid)
    this.loadAddressBook()
  },

  onShow: function () {
    // 从其他页面返回时立刻同步一次，避免坐席刚回复却要等一个轮询周期
    if (!this.data.loading) this.pollOnce(true)
  },

  onHide: function () {
    this.stopPolling()
  },

  onUnload: function () {
    this.stopPolling()
  },

  loadProduct: function (id) {
    const that = this
    request('/api/products/' + id)
      .then(function (p) {
        that.setData({
          product: {
            id: p.id,
            title: p.title,
            image: assetUrl(p.image),
            priceText: money(p.price),
          },
        })
      })
      .catch(function () {})
  },

  load: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    request('/api/chat/messages?conversationId=' + encodeURIComponent(convId()))
      .then(function (rows) {
        const list = (rows || []).map(decorateMsg)
        const cursor = list.length ? Math.max.apply(null, list.map(function (r) { return r.createdMs || 0 })) : 0
        that.setData({ messages: list, loading: false, cursor: cursor })
        that.scrollToBottom()
        that.syncSession()
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  /** 拉会话状态 + 游标后的新消息 */
  syncSession: function () {
    const that = this
    const cid = convId()
    request('/api/chat/session?conversationId=' + encodeURIComponent(cid) + '&since=' + this.data.cursor)
      .then(function (s) {
        const status = s.status || 'ai'
        let text = ''
        if (status === 'waiting') text = '已转人工 · 客服正在赶来'
        else if (status === 'human') text = '人工客服 ' + (s.assignee || '') + ' 正在为你服务'
        else if (status === 'closed') text = '本次服务已结束'
        that.setData({
          sessionStatus: status,
          statusText: text,
          assignee: s.assignee || '',
        })
        if (s.messages && s.messages.length) {
          const incoming = s.messages
            .map(decorateMsg)
            .filter(function (m) {
              return !that.data.messages.some(function (old) { return old.id === m.id })
            })
          if (incoming.length) {
            const merged = that.data.messages.concat(incoming)
            that.setData({ messages: merged, cursor: s.cursor || that.data.cursor })
            that.scrollToBottom()
          } else {
            that.setData({ cursor: s.cursor || that.data.cursor })
          }
        }
        that.updatePolling()
      })
      .catch(function () { /* 轮询失败静默，下次重试，不打扰用户 */ })
  },

  pollOnce: function () {
    this.syncSession()
  },

  updatePolling: function () {
    const need = this.data.sessionStatus === 'waiting' || this.data.sessionStatus === 'human'
    if (need && !this.data.polling) {
      const that = this
      this.setData({ polling: true })
      this._timer = setInterval(function () { that.pollOnce() }, POLL_MS)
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

  /** 快捷提问：只填空不直接发，避免误触把「我要退款」直接甩给客服 */
  fillQuick: function (e) {
    this.setData({ draft: e.currentTarget.dataset.text || '' })
  },

  send: function (overrideText) {
    const that = this
    // 允许直接传文本（快捷意图点击时用），否则取输入框
    const text = String(typeof overrideText === 'string' ? overrideText : (this.data.draft || '')).trim()
    if (!text || this.data.sending) return

    this.setData({ sending: true, draft: '' })
    // 先乐观插一条，避免等回复前界面没反应
    const tempId = 'tmp-' + Date.now()
    const optimistic = this.data.messages.concat([
      { id: tempId, role: 'user', content: text, time: '', sentiment: '', card: null },
    ])
    this.setData({ messages: optimistic })
    this.scrollToBottom()

    request('/api/chat/messages', {
      method: 'POST',
      data: {
        conversationId: convId(),
        content: text,
        productId: this.data.productId,
        clientId: app.globalData.clientId || '',
      },
      timeout: 60000,
    })
      .then(function () {
        that.setData({ sending: false })
        // 重新拉全量：AI/人工回复与状态都在服务端，乐观消息会被真实记录替换
        that.load()
      })
      .catch(function (err) {
        that.setData({ sending: false })
        wx.showToast({ title: err.message, icon: 'none' })
        that.load()
      })
  },

  // ---------------- 我的订单 ----------------

  loadOrders: function () {
    const that = this
    if (this.data.ordersLoading) return
    this.setData({ ordersLoading: true })
    request('/api/orders?size=20', { withClient: true })
      .then(function (r) {
        const items = (r.items || []).slice(0, 10).map(function (o) {
          const addr = o.address || {}
          return Object.assign({}, o, {
            amountText: money(o.amount),
            statusClass: cardClass(o.status),
            createdText: String(o.createdAt || '').replace('T', ' ').slice(5, 16),
            addressText: [addr.region, addr.detail].filter(Boolean).join(' '),
            image: assetUrl(o.image || (o.items && o.items[0] && o.items[0].image) || ''),
          })
        })
        that.setData({ myOrders: items, ordersLoading: false, ordersLoaded: true })
      })
      .catch(function (err) {
        that.setData({ ordersLoading: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  toggleOrders: function () {
    const next = !this.data.showOrders
    this.setData({ showOrders: next })
    if (next && !this.data.ordersLoaded) this.loadOrders()
  },

  closeOrders: function () {
    this.setData({ showOrders: false })
  },

  noop: function () {},

  /**
   * 点某笔订单：只把订单号填进输入框，不自动发送。
   * 之前这里写死了「帮我查一下订单 X 的物流」并直接 send()，导致点待付款订单也会发查物流，
   * 顾客想改地址 / 取消 / 看详情时全被带偏。
   */
  pickOrder: function (e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    this.setData({
      showOrders: false,
      selectedOrderId: id,
      draft: '订单 ' + id + ' ',
    })
    wx.showToast({ title: '订单号已填入，接着说要做什么', icon: 'none' })
  },

  /** 选中订单后的意图快捷项：改地址 / 查物流 / 取消 / 其他 */
  pickIntent: function (e) {
    const intent = e.currentTarget.dataset.intent || ''
    const id = this.data.selectedOrderId
    if (!id) return
    const text = intent === 'address'
      ? '订单 ' + id + ' 我要修改收货地址'
      : (intent === 'logistics' ? '订单 ' + id + ' 的物流到哪了' : '订单 ' + id + ' 我想取消订单')
    this.setData({ draft: '', selectedOrderId: '' })
    this.send(text)
  },

  clearSelected: function () {
    this.setData({ selectedOrderId: '', draft: '' })
  },

  // ---------------- 地址卡 ----------------

  /** 地址簿：用于地址弹层里「从地址簿选择」一键带入 */
  loadAddressBook: function () {
    const that = this
    if (this.data.bookLoaded) return
    request('/api/shop/addresses')
      .then(function (rows) {
        // picker 用 range-key 显示，给每条拼一个可读的 label，避免下拉里全是「未命名」
        const list = (rows || []).map(function (a) {
          return Object.assign({}, a, {
            label: [a.name, a.phone, a.region, a.detail].filter(Boolean).join(' '),
          })
        })
        that.setData({ addrBook: list, bookLoaded: true })
      })
      .catch(function () { /* 地址簿拿不到不影响手填 */ })
  },

  /** 点卡片上的「填写新地址」：带出订单当前地址，弹出底部表单 */
  openAddr: function (e) {
    const that = this
    const mid = e.currentTarget.dataset.mid
    const msg = this.data.messages.filter(function (m) { return m.id === mid })[0] || {}
    const card = msg.card
    if (!card) return
    if (!card.canEdit && !card.done) {
      // 已发货之类：直接引导转人工，不弹一个填了也会被拒的表单
      wx.showModal({
        title: '地址已锁定',
        content: card.lockReason || '该订单当前状态不能修改地址，需要客服协助处理。',
        confirmText: '找客服',
        success: function (res) { if (res.confirm) that.requestHuman() },
      })
      return
    }
    this.setData({
      addrShow: true,
      addrMid: mid,
      addrCard: card,
      addrForm: {
        name: (card.form && card.form.name) || '',
        phone: (card.form && card.form.phone) || '',
        region: (card.form && card.form.region) || '',
        detail: (card.form && card.form.detail) || '',
        syncToBook: false,
      },
    })
    this.loadAddressBook()
  },

  closeAddr: function () {
    if (this.data.addrSaving) return
    this.setData({ addrShow: false, addrMid: '', addrCard: null })
  },

  onAddrField: function (e) {
    const field = e.currentTarget.dataset.field
    const form = Object.assign({}, this.data.addrForm, { [field]: e.detail.value || '' })
    this.setData({ addrForm: form })
  },

  onAddrRegion: function (e) {
    const form = Object.assign({}, this.data.addrForm, { region: (e.detail.value || []).join(' ') })
    this.setData({ addrForm: form })
  },

  /** 从地址簿挑一条填入表单 */
  pickBook: function (e) {
    const idx = Number(e.detail.value || 0)
    const a = this.data.addrBook[idx]
    if (!a) return
    this.setData({
      addrForm: Object.assign({}, this.data.addrForm, {
        name: a.name, phone: a.phone, region: a.region, detail: a.detail,
      }),
    })
  },

  onSyncBook: function (e) {
    const form = Object.assign({}, this.data.addrForm, { syncToBook: !!e.detail.value.length })
    this.setData({ addrForm: form })
  },

  /** 提交地址修改：成功后把卡片切成「已更新」，不用等下一次轮询 */
  submitAddr: function () {
    const that = this
    const card = this.data.addrCard
    if (!card || this.data.addrSaving) return
    const f = this.data.addrForm || {}
    if (!f.name || !f.name.trim() || !f.phone || !f.phone.trim() || !f.detail || !f.detail.trim()) {
      wx.showToast({ title: '收货人、手机号、详细地址都要填', icon: 'none' })
      return
    }
    this.setData({ addrSaving: true })
    request('/api/orders/' + encodeURIComponent(card.id) + '/address', {
      method: 'PATCH',
      data: {
        clientId: app.globalData.clientId || '',
        name: f.name,
        phone: f.phone,
        region: f.region || '',
        detail: f.detail,
        syncToBook: !!f.syncToBook,
        conversationId: convId(),
      },
    })
      .then(function (r) {
        const addr = (r && r.address) || {}
        const mid = that.data.addrMid
        const msgs = that.data.messages.map(function (m) {
          if (m.id !== mid || !m.card) return m
          return Object.assign({}, m, {
            card: decorateCard(Object.assign({}, m.card, {
              address: addr,
              status: (r && r.status) || m.card.status,
              done: true,
            })),
          })
        })
        that.setData({
          messages: msgs,
          addrSaving: false,
          addrShow: false,
          addrMid: '',
          addrCard: null,
          bookLoaded: false,
        })
        wx.showToast({ title: '地址已更新', icon: 'success' })
        that.syncSession()
      })
      .catch(function (err) {
        that.setData({ addrSaving: false })
        wx.showToast({ title: err.message, icon: 'none', duration: 3000 })
      })
  },

  // ---------------- 用手机号找回订单 ----------------

  onClaimPhone: function (e) {
    this.setData({ claimPhone: e.detail.value || '' })
  },

  /**
   * 换设备/清缓存后订单会落在旧账号下，顾客这边看起来「一单都没有」。
   * 报下单手机号核验后把订单关联到当前账号——这是顾客端唯一能自证归属的口子。
   */
  claimOrders: function () {
    const that = this
    const phone = (this.data.claimPhone || '').trim()
    if (!/^1[3-9]\d{9}$/.test(phone)) {
      wx.showToast({ title: '请输入 11 位下单手机号', icon: 'none' })
      return
    }
    if (this.data.claiming) return
    this.setData({ claiming: true })
    request('/api/orders/claim', { method: 'POST', data: { phone: phone } })
      .then(function (r) {
        that.setData({ claiming: false, claimPhone: '', bookLoaded: false })
        wx.showToast({
          title: r.claimed > 0 ? '已找回 ' + r.claimed + ' 笔订单' : '订单已在当前账号',
          icon: 'success',
        })
        that.loadOrders()
      })
      .catch(function (err) {
        that.setData({ claiming: false })
        wx.showToast({ title: err.message, icon: 'none', duration: 3000 })
      })
  },

  copyCardId: function (e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    wx.setClipboardData({
      data: id,
      success: function () { wx.showToast({ title: '订单号已复制', icon: 'none' }) },
    })
  },

  /** 卡片上的「找人工」：人工中则提示已在服务，AI 中则走转人工 */
  cardHuman: function () {
    this.requestHuman()
  },

  /** 用户主动转人工：切状态机，AI 立即停止回复 */
  requestHuman: function () {
    const that = this
    if (this.data.sessionStatus !== 'ai') {
      wx.showToast({ title: '已在人工服务中', icon: 'none' })
      return
    }
    wx.showModal({
      title: '转人工客服',
      content: '转接后由人工客服接手，AI 将暂停自动回复。确定转接吗？',
      success: function (res) {
        if (!res.confirm) return
        const reason = '用户点击转人工：' + (that.data.draft || '会话内咨询')
        request(
          '/api/chat/handoff?conversationId=' + encodeURIComponent(convId()) +
          '&clientId=' + encodeURIComponent(app.globalData.clientId || '') +
          '&reason=' + encodeURIComponent(reason),
          { method: 'POST' }
        )
          .then(function () {
            wx.showToast({ title: '已转人工，请稍候', icon: 'success' })
            that.load()
          })
          .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
      },
    })
  },

  clear: function () {
    const that = this
    wx.showModal({
      title: '清空对话',
      content: '会删除这台设备上的全部聊天记录，确定吗？',
      success: function (res) {
        if (!res.confirm) return
        request('/api/chat/messages?conversationId=' + encodeURIComponent(convId()), {
          method: 'DELETE',
        })
          .then(function () { that.load() })
          .catch(function (err) { wx.showToast({ title: err.message, icon: 'none' }) })
      },
    })
  },

  goProduct: function () {
    if (this.data.productId) {
      wx.navigateTo({ url: '/pages/detail/detail?id=' + this.data.productId })
    }
  },

  /** 切到客服端：已登录直接进列表，未登录去身份选择页一键登录 */
  goRole: function () {
    if (app.globalData.agentToken) {
      wx.navigateTo({ url: '/pages/agent/agent' })
    } else {
      wx.navigateTo({ url: '/pages/role/role' })
    }
  },
})
