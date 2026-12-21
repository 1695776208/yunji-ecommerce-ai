/**
 * 订单页逻辑实测：在 node 里把页面跑起来，用真实后端数据验证
 * 「按状态进来 / 切 tab / 空态 / 看全部」这几条路径到底出多少单。
 *
 * 不是看代码猜：wx.request 被接到真实接口，onLoad/onTab/load 都真的执行。
 */
const fs = require('fs')
const path = require('path')
const vm = require('vm')
const http = require('http')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const cid = process.argv[2] || 'wx-mxk91e77-pe9por3x'

function httpReq(url, method, body) {
  return new Promise((resolve, reject) => {
    const u = new URL(url)
    const payload = body ? JSON.stringify(body) : null
    const req = http.request(
      { hostname: u.hostname, port: u.port, path: u.pathname + u.search, method: method || 'GET', headers: { 'content-type': 'application/json' } },
      (res) => {
        let buf = ''
        res.on('data', (c) => (buf += c))
        res.on('end', () => {
          try {
            resolve({ statusCode: res.statusCode, data: JSON.parse(buf) })
          } catch (e) {
            resolve({ statusCode: res.statusCode, data: { code: -1, message: buf.slice(0, 80) } })
          }
        })
      }
    )
    req.on('error', reject)
    if (payload) req.write(payload)
    req.end()
  })
}

// request.js 是真实 CommonJS 模块，运行在 node 作用域，必须把 getApp / wx 挂到 global
const fakeWx = {
  showToast() {},
  navigateTo() {},
  switchTab() {},
  stopPullDownRefresh() {},
  setClipboardData() {},
  request(opt) {
    httpReq(opt.url, opt.method, opt.data).then((res) => opt.success && opt.success(res), (e) => opt.fail && opt.fail({ errMsg: e.message }))
  },
}
global.getApp = () => ({ globalData: { clientId: cid } })
global.wx = fakeWx

const sandbox = {
  console,
  setTimeout,
  Promise,
  require: (p) => require(path.resolve(ROOT, 'pages/orders', p)),
  getApp: () => ({ globalData: { clientId: cid } }),
  Page: (o) => (sandbox.__page = o),
  wx: fakeWx,
  module: { exports: {} },
}
sandbox.global = sandbox
vm.createContext(sandbox)
vm.runInContext(fs.readFileSync(path.join(ROOT, 'pages/orders/orders.js'), 'utf8'), sandbox)

const def = sandbox.__page
function newPage() {
  const inst = Object.assign({}, def)
  inst.data = JSON.parse(JSON.stringify(def.data))
  inst.setData = function (patch) {
    Object.keys(patch).forEach((k) => (inst.data[k] = patch[k]))
  }
  return inst
}

const fail = []
function check(ok, label, extra) {
  console.log((ok ? '  ✓ ' : '  ✗ ') + label + (extra === undefined ? '' : '  -> ' + extra))
  if (!ok) fail.push(label)
}

function tab(key) {
  return { currentTarget: { dataset: { key } } }
}

;(async () => {
  console.log('账号 ' + cid)

  console.log('\n1. 从「我的 → 待收货」进入（入口参数是状态原值）')
  let p = newPage()
  p.onLoad({ status: '已发货' })
  await p.load()
  check(p.data.list.length === 1, '待收货只有 1 单', p.data.list.length)
  check(p.data.status === '已发货', '筛选值保留', p.data.status)
  check(p.data.list[0].id === 'o-b7af8c0b24', '命中的是已发货那单', p.data.list[0] && p.data.list[0].id)

  console.log('\n2. 入口传了 tab 文案而不是状态（就是「进去空了、点全部才有」那种）')
  p = newPage()
  p.onLoad({ status: '待收货' })
  await p.load()
  check(p.data.status === '', '非法筛选值回落成「全部」', JSON.stringify(p.data.status))
  check(p.data.list.length === 2, '于是列表不为空', p.data.list.length)

  console.log('\n3. 点「待发货」tab（已付款，这账号 0 单）→ 空态应能一键看全部')
  p = newPage()
  p.onLoad({})
  await p.load()
  p.onTab(tab('已付款'))
  await new Promise((r) => setTimeout(r, 300))
  check(p.data.status === '已付款', '筛选切到已付款', p.data.status)
  check(p.data.list.length === 0, '这个状态下确实是 0 单', p.data.list.length)
  check(!!p.data.statusLabel, '空态文案有 tab 名（待发货）', p.data.statusLabel)
  p.showAll()
  await new Promise((r) => setTimeout(r, 300))
  check(p.data.status === '' && p.data.list.length === 2, '点「看全部订单」回到 2 单', p.data.list.length)

  console.log('\n4. tab 循环一圈，每个 tab 的数量')
  for (const key of ['', '待付款', '已付款', '已发货', '已完成']) {
    const q = newPage()
    q.onLoad({ status: key })
    await q.load()
    console.log(`     ${key || '(全部)'} -> ${q.data.list.length} 单，标签「${q.data.statusLabel || '-'}」`)
  }

  console.log('\n5. 卡片字段是否齐全')
  p = newPage()
  p.onLoad({})
  await p.load()
  const c = p.data.list[0]
  check(!!c.id && !!c.status && !!c.tagClass, '单号/状态/角标')
  check(c.goods.length > 0 && !!c.goods[0].image, '商品行有图', c.goods[0] && c.goods[0].image)
  check(!!c.goods[0].priceText && !!c.goods[0].lineText, '单价与行小计')
  check(!!c.addrName || c.hasAddress === false, '寄往信息', c.addrText)
  check(!!c.amountText && !!c.createdText, '实付与时间')

  console.log('\n失败项:', fail.length ? fail : '无')
  process.exit(fail.length ? 1 : 0)
})()
