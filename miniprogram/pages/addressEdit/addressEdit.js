const { request } = require('../../utils/request')

const TAGS = ['家', '公司', '学校']

Page({
  data: {
    id: '',
    name: '',
    phone: '',
    region: '',
    detail: '',
    tag: '',
    tags: TAGS,
    isDefault: false,
    saving: false,
    loading: false,
  },

  onLoad: function (options) {
    const id = (options && options.id) || ''
    this.setData({ id: id })
    wx.setNavigationBarTitle({ title: id ? '编辑地址' : '新增地址' })
    if (id) this.load(id)
  },

  load: function (id) {
    const that = this
    this.setData({ loading: true })
    request('/api/shop/addresses')
      .then(function (list) {
        const hit = (list || []).filter(function (a) { return a.id === id })[0]
        if (!hit) {
          wx.showToast({ title: '地址不存在', icon: 'none' })
          wx.navigateBack()
          return
        }
        that.setData({
          name: hit.name,
          phone: hit.phone,
          region: hit.region,
          detail: hit.detail,
          tag: hit.tag || '',
          isDefault: !!hit.isDefault,
          loading: false,
        })
      })
      .catch(function (err) {
        that.setData({ loading: false })
        wx.showToast({ title: err.message, icon: 'none' })
      })
  },

  onInput: function (e) {
    const field = e.currentTarget.dataset.field
    const obj = {}
    obj[field] = e.detail.value
    this.setData(obj)
  },

  pickRegion: function (e) {
    this.setData({ region: (e.detail.value || []).join('') })
  },

  onTag: function (e) {
    const tag = e.currentTarget.dataset.tag
    // 再点一次取消
    this.setData({ tag: this.data.tag === tag ? '' : tag })
  },

  onDefault: function (e) {
    this.setData({ isDefault: e.detail.value })
  },

  save: function () {
    const that = this
    const d = this.data
    if (this.data.saving) return

    if (!d.name.trim()) return wx.showToast({ title: '请填写收货人', icon: 'none' })
    if (!/^1\d{10}$/.test(d.phone.trim())) {
      return wx.showToast({ title: '请填写 11 位手机号', icon: 'none' })
    }
    if (!d.region.trim()) return wx.showToast({ title: '请选择所在地区', icon: 'none' })
    if (!d.detail.trim()) return wx.showToast({ title: '请填写详细地址', icon: 'none' })

    const body = {
      name: d.name.trim(),
      phone: d.phone.trim(),
      region: d.region.trim(),
      detail: d.detail.trim(),
      tag: d.tag,
      isDefault: d.isDefault,
    }
    this.setData({ saving: true })

    const req = d.id
      ? request('/api/shop/addresses/' + d.id, { method: 'PUT', data: body })
      : request('/api/shop/addresses', { method: 'POST', data: body })

    req
      .then(function () {
        that.setData({ saving: false })
        wx.showToast({ title: '已保存', icon: 'success' })
        setTimeout(function () { wx.navigateBack() }, 500)
      })
      .catch(function (err) {
        that.setData({ saving: false })
        wx.showModal({ title: '保存失败', content: err.message, showCancel: false })
      })
  },
})
