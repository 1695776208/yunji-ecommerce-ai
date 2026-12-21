const { request, assetUrl, money } = require('../../utils/request')

const LOW_STOCK = 20
const PAGE_SIZE = 6

Page({
  data: {
    banners: [],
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
    return request('/api/products?size=200')
      .then(function (data) {
        const items = (data.items || []).map(function (p) {
          const stock = Number(p.stock || 0)
          return {
            id: p.id,
            title: p.title,
            image: assetUrl(p.image),
            priceText: money(p.price),
            stock: stock,
            sales: Number(p.sales || 0),
            platform: p.platform || '优选',
            status: p.status,
            onSale: p.status === '在售' && stock > 0,
            stockClass: stock <= 0 ? 'tag-out' : stock < LOW_STOCK ? 'tag-low' : 'tag-ok',
            stockText: stock <= 0 ? '已售罄' : stock < LOW_STOCK ? '仅剩 ' + stock : '现货 ' + stock,
          }
        })

        // 轮播：取销量最高的 4 个在售商品
        const banners = items
          .filter(function (p) { return p.onSale && p.image })
          .sort(function (a, b) { return b.sales - a.sales })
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

        // 热销：真实销量排序
        const hot = items.filter(function (p) { return p.onSale })
          .sort(function (a, b) { return b.sales - a.sales })
          .slice(0, 6)

        const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE))
        const curPage = Math.min(that.data.page || 1, totalPages)
        const start = (curPage - 1) * PAGE_SIZE
        const fresh = items.slice(start, start + PAGE_SIZE)

        that.setData({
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
    wx.navigateTo({ url: '/pages/category/category?platform=' + encodeURIComponent(name) })
  },

  goSearch: function () {
    wx.navigateTo({ url: '/pages/category/category' })
  },

  goCart: function () {
    wx.switchTab({ url: '/pages/cart/cart' })
  },
})
