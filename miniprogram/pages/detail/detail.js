const { request, assetUrl, money } = require('../../utils/request')

const app = getApp()

Page({
  data: {
    id: '',
    product: null,
    heroImages: [],
    heroIndex: 0,
    heroVideos: [],
    mediaTab: 'image',
    reviews: { items: [], total: 0, average: 0 },
    favorited: false,
    favAnim: false,
    qty: 1,
    totalText: '0',
    loading: true,
    error: '',
    submitting: false,
    adding: false,
    imageOk: true,
    skeleton: [1, 2, 3],
  },

  onLoad: function (options) {
    this.setData({ id: (options && options.id) || '' })
    this.load()
  },

  onShow: function () {
    // 从订单评价页返回时刷新评价
    if (this.data.id) this.loadReviews()
  },

  load: function () {
    const that = this
    if (!this.data.id) {
      this.setData({ loading: false, error: '缺少商品 id' })
      return
    }
    this.setData({ loading: true, error: '' })
    request('/api/products/' + this.data.id)
      .then(function (p) {
        const price = Number(p.price || 0)
        const stock = Number(p.stock || 0)
        const product = {
          id: p.id,
          title: p.title,
          image: assetUrl(p.image),
          price: price,
          priceText: money(price),
          stock: stock,
          sales: Number(p.sales || 0),
          status: p.status,
          platform: p.platform || '未标注',
          description: p.description || '',
          supplier: p.supplier || '',
          canBuy: p.status === '在售' && stock > 0,
          specs: (p.description || '')
            .split(/[，,；;]/)
            .map(function (s) { return s.trim() })
            .filter(function (s) { return s.length > 0 }),
        }
        const showcasePosters = (p.showcasePosters || [])
          .map(function (it) { return assetUrl(it.mediaUrl) })
          .filter(function (u) { return Boolean(u) })
        // 优先把 Google Flow 精品海报放前面，商品原图作为补充兜底
        const heroImages = []
        showcasePosters.forEach(function (u) {
          if (heroImages.indexOf(u) === -1) heroImages.push(u)
        })
        if (product.image && heroImages.indexOf(product.image) === -1) {
          heroImages.push(product.image)
        }
        const heroVideos = (p.showcaseVideos || [])
          .map(function (v) {
            return {
              id: v.id,
              title: v.title || 'AI 爆款讲解视频',
              mediaUrl: assetUrl(v.mediaUrl),
              coverUrl: assetUrl(v.coverUrl || p.image),
            }
          })
          .filter(function (v) { return Boolean(v.mediaUrl) })

        that.setData({
          loading: false,
          product: product,
          heroImages: heroImages,
          heroVideos: heroVideos,
          mediaTab: heroVideos.length > 0 ? 'video' : 'image',
          qty: 1,
        })
        that.syncTotal()
        wx.setNavigationBarTitle({ title: p.title.slice(0, 12) })
        that.loadReviews()
        that.loadFavorite()
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  loadReviews: function () {
    const that = this
    request('/api/shop/reviews/' + this.data.id)
      .then(function (data) {
        that.setData({ reviews: data })
      })
      .catch(function () {
        // 评价拉不到不影响看商品，静默降级为空
      })
  },

  loadFavorite: function () {
    const that = this
    request('/api/shop/favorites')
      .then(function (items) {
        const hit = (items || []).some(function (f) { return f.productId === that.data.id })
        that.setData({ favorited: hit })
      })
      .catch(function () {})
  },

  syncTotal: function () {
    const p = this.data.product
    if (!p) return
    this.setData({ totalText: money(p.price * this.data.qty) })
  },

  onImageError: function () {
    this.setData({ imageOk: false })
  },

  onHeroChange: function (e) {
    this.setData({ heroIndex: (e && e.detail && e.detail.current) || 0 })
  },

  switchMediaTab: function (e) {
    try { wx.vibrateShort({ type: 'light' }) } catch (_) {}
    this.setData({ mediaTab: e.currentTarget.dataset.tab || 'image', heroIndex: 0 })
  },

  previewImage: function (e) {
    const urls = this.data.heroImages || []
    if (!urls.length) return
    const cur = (e && e.currentTarget && e.currentTarget.dataset && e.currentTarget.dataset.url) || urls[0]
    wx.previewImage({ urls: urls, current: cur })
  },

  minus: function () {
    if (this.data.qty > 1) {
      this.setData({ qty: this.data.qty - 1 })
      this.syncTotal()
    }
  },

  plus: function () {
    const max = this.data.product ? this.data.product.stock : 1
    if (this.data.qty < max) {
      this.setData({ qty: this.data.qty + 1 })
      this.syncTotal()
    } else {
      wx.showToast({ title: '不能超过库存', icon: 'none' })
    }
  },

  toggleFavorite: function () {
    const that = this
    try { wx.vibrateShort({ type: 'light' }) } catch (_) {}
    request('/api/shop/favorites/' + this.data.id, { method: 'POST' })
      .then(function (res) {
        that.setData({ favorited: res.favorited, favAnim: true })
        setTimeout(function () { that.setData({ favAnim: false }) }, 380)
        wx.showToast({ title: res.favorited ? '已收藏' : '已取消收藏', icon: 'none' })
      })
      .catch(function (err) {
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  addToCart: function () {
    const that = this
    const p = this.data.product
    if (!p || !p.canBuy || this.data.adding) return
    this.setData({ adding: true })
    request('/api/shop/cart', {
      method: 'POST',
      data: { productId: p.id, qty: this.data.qty },
    })
      .then(function () {
        that.setData({ adding: false })
        wx.showToast({ title: '已加入购物车', icon: 'success' })
      })
      .catch(function (err) {
        that.setData({ adding: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  /** 立即购买：跳到确认订单页，由该页统一提交（避免两处重复下单逻辑） */
  buyNow: function () {
    const p = this.data.product
    if (!p || !p.canBuy) return
    wx.navigateTo({
      url: '/pages/checkout/checkout?productId=' + p.id + '&qty=' + this.data.qty,
    })
  },

  goChat: function () {
    wx.navigateTo({ url: '/pages/chat/chat?productId=' + this.data.id })
  },

  goCart: function () {
    wx.switchTab({ url: '/pages/cart/cart' })
  },
})
