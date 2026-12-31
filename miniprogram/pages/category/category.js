const { request, assetUrl, money } = require('../../utils/request')

const LOW_STOCK = 20
const PAGE_SIZE = 8

Page({
  data: {
    all: [],
    list: [],
    pagedList: [],
    page: 1,
    totalPages: 1,
    scrollTop: 0,
    platforms: [],
    platform: '',
    keyword: '',
    sort: 'default',
    sorts: [
      { key: 'default', label: '综合' },
      { key: 'sales', label: '销量' },
      { key: 'priceAsc', label: '价格↑' },
      { key: 'priceDesc', label: '价格↓' },
    ],
    loading: true,
    error: '',
    skeleton: [1, 2, 3, 4],
  },

  onLoad: function (options) {
    const platform = options && options.platform ? decodeURIComponent(options.platform) : ''
    this.setData({ platform: platform })
    this.load()
  },

  onShow: function () {
    const app = getApp()
    const g = (app && app.globalData) || {}
    const hasPending = Boolean(g.pendingPlatform || g.pendingKeyword)
    if (hasPending) {
      const nextPlatform = g.pendingPlatform || ''
      const nextKeyword = g.pendingKeyword || ''
      g.pendingPlatform = ''
      g.pendingKeyword = ''
      this.setData({ platform: nextPlatform, keyword: nextKeyword })
      if (this.data.all && this.data.all.length) {
        this.apply(true)
      } else {
        this.load()
      }
    }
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
    return request('/api/products?size=200')
      .then(function (data) {
        const items = (data.items || []).map(function (p) {
          const stock = Number(p.stock || 0)
          return {
            id: p.id,
            title: p.title,
            image: assetUrl(p.image),
            price: Number(p.price || 0),
            priceText: money(p.price),
            stock: stock,
            sales: Number(p.sales || 0),
            platform: p.platform || '优选',
            onSale: p.status === '在售' && stock > 0,
            stockClass: stock <= 0 ? 'tag-out' : stock < LOW_STOCK ? 'tag-low' : 'tag-ok',
            stockText: stock <= 0 ? '已售罄' : stock < LOW_STOCK ? '仅剩 ' + stock : '现货 ' + stock,
          }
        })

        const counts = {}
        items.forEach(function (p) {
          counts[p.platform] = (counts[p.platform] || 0) + 1
        })
        const platforms = [{ name: '全部', count: items.length }].concat(
          Object.keys(counts)
            .map(function (k) { return { name: k, count: counts[k] } })
            .sort(function (a, b) { return b.count - a.count })
        )

        that.setData({ all: items, platforms: platforms, loading: false })
        that.apply(true)
      })
      .catch(function (err) {
        that.setData({ loading: false, error: err.message })
      })
  },

  apply: function (resetPage) {
    const kw = (this.data.keyword || '').trim().toLowerCase()
    const pf = this.data.platform
    const sort = this.data.sort

    const list = this.data.all.filter(function (p) {
      if (kw && p.title.toLowerCase().indexOf(kw) < 0) return false
      if (pf && pf !== '全部' && p.platform !== pf) return false
      return true
    })

    if (sort === 'sales') {
      list.sort(function (a, b) { return b.sales - a.sales })
    } else if (sort === 'priceAsc') {
      list.sort(function (a, b) { return a.price - b.price })
    } else if (sort === 'priceDesc') {
      list.sort(function (a, b) { return b.price - a.price })
    }

    const totalPages = Math.max(1, Math.ceil(list.length / PAGE_SIZE))
    const page = resetPage ? 1 : Math.min(this.data.page || 1, totalPages)
    const start = (page - 1) * PAGE_SIZE
    this.setData({
      list: list,
      pagedList: list.slice(start, start + PAGE_SIZE),
      page: page,
      totalPages: totalPages,
      scrollTop: 0,
    })
  },

  prevPage: function () {
    if (this.data.page <= 1) return
    const next = this.data.page - 1
    const start = (next - 1) * PAGE_SIZE
    this.setData({
      page: next,
      pagedList: this.data.list.slice(start, start + PAGE_SIZE),
      scrollTop: 0,
    })
  },

  nextPage: function () {
    if (this.data.page >= this.data.totalPages) return
    const next = this.data.page + 1
    const start = (next - 1) * PAGE_SIZE
    this.setData({
      page: next,
      pagedList: this.data.list.slice(start, start + PAGE_SIZE),
      scrollTop: 0,
    })
  },

  onKeyword: function (e) {
    this.setData({ keyword: (e.detail.value || '').trim() })
    this.apply(true)
  },

  onClear: function () {
    this.setData({ keyword: '' })
    this.apply(true)
  },

  onPlatform: function (e) {
    this.setData({ platform: e.currentTarget.dataset.name })
    this.apply(true)
  },

  onSort: function (e) {
    this.setData({ sort: e.currentTarget.dataset.key })
    this.apply(true)
  },

  goDetail: function (e) {
    wx.navigateTo({ url: '/pages/detail/detail?id=' + e.currentTarget.dataset.id })
  },
})
