const { request, assetUrl, money } = require('../../utils/request')

const LOW_STOCK = 20
const PAGE_SIZE = 6

Page({
  data: {
    banners: [],
    currentBanner: 0,
    showcaseItems: [],
    videoShowcaseCount: 0,
    activeVideo: null,
    searchKeyword: '',
    searchResults: [],
    categories: [],
    hot: [],
    allItems: [],
    fresh: [],
    page: 1,
    totalPages: 1,
    stats: { total: 0, on: 0 },
    loading: true,
    error: '',
    skeleton: [1, 2, 3, 4],
  },

  onShow: function () {
    this.load()
  },

  onPullDownRefresh: function () {
    const that = this
    this.load().then(function () {
      wx.stopPullDownRefresh()
    })
  },

  load: function () {
    const that = this
    this.setData({ loading: true, error: '' })
    return Promise.all([
      request('/api/products?size=200'),
      request('/api/showcase?placement=home_feed&limit=20').catch(function () { return { items: [] } }),
    ])
      .then(function (results) {
        const data = results[0] || {}
        const showcaseRes = results[1] || {}

        // 爆款橱窗排序：所有带视频的项排最前面（p-002 保温杯优先），海报紧随其后
        const rawShowcase = ((showcaseRes && showcaseRes.items) || []).map(function (it) {
          return {
            id: it.id,
            mediaType: it.mediaType,
            productId: it.productId || '',
            productTitle: it.productTitle || it.title || '',
            title: it.title || 'AI 爆款精选',
            mediaUrl: assetUrl(it.mediaUrl),
            coverUrl: assetUrl(it.coverUrl || it.mediaUrl),
            sortOrder: Number(it.sortOrder || 0),
          }
        })
        rawShowcase.sort(function (a, b) {
          const av = a.mediaType === 'video' ? 1 : 0
          const bv = b.mediaType === 'video' ? 1 : 0
          if (bv !== av) return bv - av
          if (a.productId === 'p-002' && b.productId !== 'p-002') return -1
          if (b.productId === 'p-002' && a.productId !== 'p-002') return 1
          return b.sortOrder - a.sortOrder
        })

        const videoPidSet = {}
        const coverByPid = {}
        let videoCount = 0
        rawShowcase.forEach(function (it) {
          if (it.mediaType === 'video' && it.productId) {
            videoPidSet[it.productId] = true
            videoCount += 1
          }
          if (it.productId && it.coverUrl && !coverByPid[it.productId]) {
            coverByPid[it.productId] = it.coverUrl
          }
        })

        const items = (data.items || []).map(function (p) {
          const stock = Number(p.stock || 0)
          const hasVideo = Boolean(videoPidSet[p.id])
          return {
            id: p.id,
            title: p.title,
            image: coverByPid[p.id] || assetUrl(p.image),
            priceText: money(p.price),
            stock: stock,
            sales: Number(p.sales || 0),
            platform: p.platform || '优选',
            status: p.status,
            hasVideo: hasVideo,
            onSale: p.status === '在售' && stock > 0,
            stockClass: stock <= 0 ? 'tag-out' : stock < LOW_STOCK ? 'tag-low' : 'tag-ok',
            stockText: stock <= 0 ? '已售罄' : stock < LOW_STOCK ? '仅剩 ' + stock : '现货 ' + stock,
          }
        })

        // 有视频的商品排最前面，方便直观体现「后台一键下发视频 → 小程序置顶展示」
        items.sort(function (a, b) {
          const av = a.hasVideo ? 1 : 0
          const bv = b.hasVideo ? 1 : 0
          if (bv !== av) return bv - av
          if (a.id === 'p-002' && b.id !== 'p-002') return -1
          if (b.id === 'p-002' && a.id !== 'p-002') return 1
          return b.sales - a.sales
        })

        // 轮播：有口播视频的旗舰商品优先排前面（保温杯第一屏）
        const banners = items
          .filter(function (p) { return p.onSale && p.image })
          .slice(0, 4)

        // 分类：按平台聚合，数量为真实在售数
        const map = {}
        items.forEach(function (p) {
          if (!map[p.platform]) map[p.platform] = { name: p.platform, count: 0, icon: String(p.platform || '').slice(0, 1) }
          map[p.platform].count += 1
        })
        const categories = Object.keys(map)
          .map(function (k) { return map[k] })
          .sort(function (a, b) { return b.count - a.count })

        // 热销：真实销量排序（有视频爆款也靠前）
        const hot = items.filter(function (p) { return p.onSale }).slice(0, 6)

        const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE))
        const curPage = Math.min(that.data.page || 1, totalPages)
        const start = (curPage - 1) * PAGE_SIZE
        const fresh = items.slice(start, start + PAGE_SIZE)

        that.setData({
          showcaseItems: rawShowcase,
          videoShowcaseCount: videoCount,
          banners: banners,
          categories: categories,
          hot: hot,
          allItems: items,
          fresh: fresh,
          page: curPage,
          totalPages: totalPages,
          stats: {
            total: items.length,
            on: items.filter(function (p) { return p.onSale }).length,
          },
          loading: false,
        })
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  onSearchInput: function (e) {
    const kw = (e && e.detail && e.detail.value) ? e.detail.value : ''
    const q = kw.trim().toLowerCase()
    if (!q) {
      this.setData({ searchKeyword: '', searchResults: [] })
      return
    }
    const matches = (this.data.allItems || [])
      .filter(function (p) {
        return (p.title || '').toLowerCase().indexOf(q) >= 0 || (p.platform || '').toLowerCase().indexOf(q) >= 0
      })
      .slice(0, 6)
    this.setData({ searchKeyword: kw, searchResults: matches })
  },

  onClearSearch: function () {
    this.setData({ searchKeyword: '', searchResults: [] })
  },

  onSearchConfirm: function () {
    const kw = (this.data.searchKeyword || '').trim()
    if (!kw) {
      this.goSearch()
      return
    }
    const matches = (this.data.allItems || []).filter(function (p) {
      return (p.title || '').toLowerCase().indexOf(kw.toLowerCase()) >= 0
    })
    if (matches.length === 1) {
      this.setData({ searchKeyword: '', searchResults: [] })
      wx.navigateTo({ url: '/pages/detail/detail?id=' + matches[0].id })
      return
    }
    this.goCategoryWithKeyword()
  },

  goDetailFromSearch: function (e) {
    const id = e.currentTarget.dataset.id
    this.setData({ searchKeyword: '', searchResults: [] })
    wx.navigateTo({ url: '/pages/detail/detail?id=' + id })
  },

  goCategoryWithKeyword: function () {
    const app = getApp()
    if (app && app.globalData) {
      app.globalData.pendingKeyword = (this.data.searchKeyword || '').trim()
      app.globalData.pendingPlatform = ''
    }
    this.setData({ searchKeyword: '', searchResults: [] })
    wx.switchTab({ url: '/pages/category/category' })
  },

  onBannerChange: function (e) {
    this.setData({ currentBanner: (e && e.detail && e.detail.current) || 0 })
  },

  onTapShowcase: function (e) {
    const idx = Number(e.currentTarget.dataset.index || 0)
    const item = (this.data.showcaseItems || [])[idx]
    if (!item) return
    try { wx.vibrateShort({ type: 'light' }) } catch (_) {}
    if (item.mediaType === 'video' && item.mediaUrl) {
      this.setData({ activeVideo: item })
      return
    }
    if (item.productId) {
      wx.navigateTo({ url: '/pages/detail/detail?id=' + item.productId })
    } else if (item.mediaUrl) {
      wx.previewImage({ urls: [item.mediaUrl], current: item.mediaUrl })
    }
  },

  closeVideoModal: function () {
    this.setData({ activeVideo: null })
  },

  goVideoProduct: function () {
    const v = this.data.activeVideo
    this.setData({ activeVideo: null })
    if (v && v.productId) {
      wx.navigateTo({ url: '/pages/detail/detail?id=' + v.productId })
    }
  },

  prevPage: function () {
    if (this.data.page <= 1) return
    const next = this.data.page - 1
    const start = (next - 1) * PAGE_SIZE
    this.setData({
      page: next,
      fresh: this.data.allItems.slice(start, start + PAGE_SIZE),
    })
    wx.pageScrollTo({ selector: '#collection-section', duration: 220 })
  },

  nextPage: function () {
    if (this.data.page >= this.data.totalPages) return
    const next = this.data.page + 1
    const start = (next - 1) * PAGE_SIZE
    this.setData({
      page: next,
      fresh: this.data.allItems.slice(start, start + PAGE_SIZE),
    })
    wx.pageScrollTo({ selector: '#collection-section', duration: 220 })
  },

  goDetail: function (e) {
    wx.navigateTo({ url: '/pages/detail/detail?id=' + e.currentTarget.dataset.id })
  },

  goCategory: function (e) {
    const name = e.currentTarget.dataset.name || ''
    const app = getApp()
    if (app && app.globalData) {
      app.globalData.pendingPlatform = name
      app.globalData.pendingKeyword = ''
    }
    wx.switchTab({ url: '/pages/category/category' })
  },

  goSearch: function () {
    const app = getApp()
    if (app && app.globalData) {
      app.globalData.pendingKeyword = (this.data.searchKeyword || '').trim()
      app.globalData.pendingPlatform = ''
    }
    wx.switchTab({ url: '/pages/category/category' })
  },

  goCart: function () {
    wx.switchTab({ url: '/pages/cart/cart' })
  },
})
