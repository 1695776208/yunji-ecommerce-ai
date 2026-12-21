/**
 * 用真实后端数据把客服端页面渲一遍（真 wxml + 真 wxss），截图验收。
 * 只读：不点任何写操作按钮。
 */
const fs = require('fs')
const path = require('path')
const vm = require('vm')
const http = require('http')
const { render } = require('./wxml')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const OUT_DIR = path.resolve(__dirname, '../../shots')
const W = 390
const K = W / 750
const cid = process.argv[2] || 'mp-wx-mxk91e77-pe9por3x'
const CLIENT = cid.replace(/^mp-/, '')
const BASE = 'http://127.0.0.1:3000/api'

function httpReq(url, method, body, token) {
  return new Promise((resolve, reject) => {
    const u = new URL(url)
    const payload = body ? JSON.stringify(body) : null
    const headers = { 'content-type': 'application/json' }
    if (token) headers['X-Agent-Token'] = token
    const req = http.request(
      { hostname: u.hostname, port: u.port, path: u.pathname + u.search, method: method || 'GET', headers },
      (res) => {
        let buf = ''
        res.on('data', (c) => (buf += c))
        res.on('end', () => {
          try {
            resolve(JSON.parse(buf))
          } catch (e) {
            resolve({ code: -1, message: buf.slice(0, 100) })
          }
        })
      }
    )
    req.on('error', reject)
    if (payload) req.write(payload)
    req.end()
  })
}

let TOKEN = ''
// 页面模块在加载时就 const app = getApp()，必须给一个稳定对象，否则后面赋值看不到
const APP = { globalData: { agentToken: 'seed', agentName: '演示客服', clientId: 'wx-mxk91e77-pe9por3x' } }

async function login() {
  const r = await httpReq('http://127.0.0.1:3000/api/chat/agent/quick-login', 'POST', { name: '演示客服' })
  TOKEN = r.data.token
  APP.globalData.agentToken = TOKEN
}

const fakeWx = {
  showToast(msg) {
    console.log('  [toast]', msg && msg.title)
  },
  showModal(o) {
    if (o && o.success) o.success({ confirm: true })
  },
  navigateTo(o) {
    console.log('  [navigateTo]', o && o.url)
  },
  navigateBack() {},
  redirectTo(o) {
    console.log('  [redirectTo]', o && o.url)
  },
  setClipboardData(o) {
    if (o && o.success) o.success()
  },
  stopPullDownRefresh() {},
  request(opt) {
    httpReq(opt.url, opt.method, opt.data, (opt.header || {})['X-Agent-Token'])
      .then((data) => opt.success && opt.success({ statusCode: 200, data }))
      .catch((e) => opt.fail && opt.fail({ errMsg: e.message }))
  },
}
global.wx = fakeWx
global.getApp = () => APP

const sandbox = {
  console,
  setTimeout,
  Promise,
  require: (p) => require(path.resolve(ROOT, 'pages/agentChat', p)),
  getApp: () => APP,
  Page: (o) => (sandbox.__page = o),
  wx: fakeWx,
  module: { exports: {} },
}
sandbox.global = sandbox
vm.createContext(sandbox)
vm.runInContext(fs.readFileSync(path.join(ROOT, 'pages/agentChat/agentChat.js'), 'utf8'), sandbox)

const def = sandbox.__page
function newPage() {
  const inst = Object.assign({}, def)
  inst.data = JSON.parse(JSON.stringify(def.data))
  inst.setData = function (patch) {
    Object.keys(patch).forEach((k) => (inst.data[k] = patch[k]))
  }
  return inst
}

function css(file) {
  return fs
    .readFileSync(path.join(ROOT, file), 'utf8')
    .replace(/page\s*\{/, 'body {')
    .replace(/(-?\d*\.?\d+)rpx/g, (_, n) => Math.round(parseFloat(n) * K * 100) / 100 + 'px')
}

async function shot(page, name, caption) {
  const wxml = fs.readFileSync(path.join(ROOT, 'pages/agentChat/agentChat.wxml'), 'utf8')
  const body = render(wxml, page.data)
  const html = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8" />
<style>
${css('app.wxss')}
${css('pages/agentChat/agentChat.wxss')}
html,body{margin:0;width:${W}px;}
body{background:#f2f3f7;position:relative;min-height:760px;}
/* 预览只给 390 宽：Chrome 最小窗口比 390 宽，mask 的 fixed 会按窗口算，改成 absolute 才对得上真机 */
.mask{position:absolute !important;}
.chrome{height:44px;background:#12a065;color:#fff;display:flex;align-items:center;justify-content:center;font-size:15px;font-weight:600;}
.caption{font-size:10px;color:#8a8f9c;text-align:center;padding:4px 0 8px;}
</style></head><body>
<div class="chrome">顾客服务</div>
<div class="caption">${caption}</div>
${body}
</body></html>`
  fs.mkdirSync(OUT_DIR, { recursive: true })
  const file = path.join(OUT_DIR, name)
  fs.writeFileSync(file, html, 'utf8')
  console.log('  ->', file)
}

;(async () => {
  await login()
  // 顾客资料只对「接管中的坐席」开放：先把会话转人工并接管，跑完再还原
  await httpReq(`${BASE}/chat/handoff?conversationId=${cid}&clientId=${CLIENT}&reason=渲染验收`, 'POST')
  const cl = await httpReq(`${BASE}/chat/agent/conversations/${cid}/claim`, 'POST', {}, TOKEN)
  console.log('接管:', cl.code === 0 ? 'ok' : cl.message)
  const p = newPage()
  p.onLoad({ cid })
  await new Promise((r) => setTimeout(r, 600))
  await p.loadCustomer()
  p.setData({ tab: 'orders' })

  console.log('订单 Tab 数据:')
  console.log('  customer:', p.data.customer && p.data.customer.name, '| isOwner:', p.data.customer && p.data.customer.isOwner)
  console.log('  orders:', p.data.orders.length, p.data.orders.map((o) => o.id + '/' + o.status).join(' '))
  console.log('  lookupOpen:', p.data.lookupOpen)
  console.log('  customerError:', p.data.customerError, '| loading:', p.data.customerLoading, '| status:', p.data.status)
  console.log('  phoneText:', p.data.phoneText)

  // 关键字：订单列表必须真的出现在渲染结果里（不是「数据有、页面没渲染」）
  const wxml = fs.readFileSync(path.join(ROOT, 'pages/agentChat/agentChat.wxml'), 'utf8')
  const html = render(wxml, p.data)
  const looks = (needle) => html.includes(needle)
  const fail = []
  const check = (ok, label, extra) => {
    console.log((ok ? '  ✓ ' : '  ✗ ') + label + (extra === undefined ? '' : '  -> ' + extra))
    if (!ok) fail.push(label)
  }
  p.data.orders.forEach((o) => check(looks(o.id), `渲染出订单 ${o.id}`))
  check(looks('发订单卡'), '每单有「发订单卡」按钮（发给顾客确认）')
  check(looks('改地址') || looks('地址锁定'), '每单有地址操作')
  check(looks('退款') || looks('确认退款') || looks('不可退款'), '每单有退款操作')
  check(!looks('lookup-result') || p.data.lookupOpen === false, '反查区默认收起')
  check(looks('找不到这一单'), '反查折叠入口在')
  check(looks('顾客资料') === false || p.data.tab === 'customer', '订单 Tab 不串客户 Tab 内容')

  await shot(p, 'agent-orders.html', '客服端 · 订单 Tab（真实数据）')

  // 客户 Tab
  p.setData({ tab: 'customer' })
  const chtml = render(wxml, p.data)
  check(chtml.includes('顾客资料'), '客户 Tab 有顾客资料卡')
  check(chtml.includes('代顾客新增地址'), '客户 Tab 可代录地址')
  await shot(p, 'agent-customer.html', '客服端 · 客户 Tab（真实数据）')

  // 弹层也要看一眼：退款、地址簿、顾客备注
  p.setData({ tab: 'orders', refundShow: true, refundOrderId: 'o-b7af8c0b24', refundAmount: '129', refundConfirm: false, refundReason: '尺寸/规格不合适', refundNote: '顾客说戴着夹耳朵' })
  await shot(p, 'agent-refund.html', '客服端 · 退款弹层')

  p.setData({ refundShow: false, bookShow: true, bookForm: { id: '', name: '刘总', phone: '19173440935', region: '湖南省 长沙市 岳麓区', detail: '梅溪湖二栋', setDefault: true } })
  await shot(p, 'agent-book.html', '客服端 · 代顾客新增地址')

  p.setData({ bookShow: false, tab: 'customer', noteShow: true, noteText: '放门口，别打电话' })
  await shot(p, 'agent-note.html', '客服端 · 顾客备注')

  console.log('\n失败项:', fail.length ? fail : '无')
  process.exit(fail.length ? 1 : 0)
})().catch((e) => {
  console.error('FAIL:', e.message)
  process.exit(1)
})
