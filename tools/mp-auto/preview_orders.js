/**
 * 订单列表视觉实测：把真实的 orders.wxml/wxss 结构在浏览器里按 750rpx 等比还原成 HTML，
 * 用真实接口数据渲染，然后截图跟设计稿对比。
 *
 * 只用于验收配色/间距/换行，不改动小程序源码。
 * rpx → px 按 390 宽屏换算（1rpx = 0.52px）。
 */
const fs = require('fs')
const path = require('path')
const vm = require('vm')
const http = require('http')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const OUT = path.resolve(__dirname, '../../shots/orders-preview.html')
const W = 390
const K = W / 750

const cid = process.argv[2] || 'wx-mxk91e77-pe9por3x'

function fetchJson(url) {
  return new Promise((resolve, reject) => {
    http
      .get(url, (res) => {
        let buf = ''
        res.on('data', (c) => (buf += c))
        res.on('end', () => {
          try {
            resolve(JSON.parse(buf))
          } catch (e) {
            reject(new Error('非 JSON: ' + buf.slice(0, 120)))
          }
        })
      })
      .on('error', reject)
  })
}

function css(file) {
  return fs
    .readFileSync(path.join(ROOT, file), 'utf8')
    .replace(/page\s*\{/, 'body {')
    .replace(/(-?\d*\.?\d+)rpx/g, (_, n) => (Math.round(parseFloat(n) * K * 100) / 100) + 'px')
}

// --- 复用页面的 buildOrder，保证预览和真机走同一套映射 ---
const sandbox = {
  console,
  require: (p) => require(path.resolve(ROOT, 'pages/orders', p)),
  getApp: () => ({ globalData: { clientId: cid } }),
  Page: () => {},
  wx: { showToast() {}, navigateTo() {} },
  module: { exports: {} },
}
sandbox.global = sandbox
vm.createContext(sandbox)
vm.runInContext(fs.readFileSync(path.join(ROOT, 'pages/orders/orders.js'), 'utf8'), sandbox)

const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
const money = (v) => Number(v || 0)

function card(c) {
  const goods = c.goods
    .map(
      (g) => `
      <div class="od-goods">
        <div class="od-thumb">
          ${g.image ? `<img src="${esc(g.image)}" />` : `<div class="od-thumb-ph">暂无图</div>`}
          ${money(g.qty) > 1 ? `<div class="od-badge">×${g.qty}</div>` : ''}
        </div>
        <div class="od-goods-main">
          <div class="od-title">${esc(g.title)}</div>
          <div class="od-unit">¥${g.priceText} × ${g.qty}</div>
        </div>
        <div class="od-line-amt">¥${g.lineText}</div>
      </div>`
    )
    .join('')

  const addr = c.hasAddress
    ? `<div class="od-addr"><div class="od-addr-k">寄往</div><div class="od-addr-v">${esc(c.addrName)} ${esc(c.addrText)}</div></div>`
    : `<div class="od-addr od-addr-empty"><div class="od-addr-k">寄往</div><div class="od-addr-v">下单时未填写收货地址</div></div>`

  const refund = c.refunding
    ? `<div class="od-refund"><div class="od-refund-tag">退款中 · 待处理</div><div class="od-refund-note">${esc(c.refundNote)}</div></div>`
    : c.refunded
    ? `<div class="od-refunded">已原路退款 ¥${c.amountText}</div>`
    : ''

  return `
  <div class="od-card">
    <div class="od-head">
      <div class="od-no">${esc(c.id)}</div>
      <div class="od-tag ${c.tagClass}">${esc(c.status)}</div>
    </div>
    ${goods}
    ${addr}
    ${refund}
    <div class="od-foot">
      <div class="od-time">${esc(c.createdText)}</div>
      <div class="od-sum">
        <div class="od-sum-qty">共 ${c.qty} 件</div>
        <div class="od-sum-k">实付</div>
        <div class="od-sum-amt">¥${c.amountText}</div>
      </div>
    </div>
    <div class="od-actions"><div class="od-btn">联系客服</div></div>
  </div>`
}

fetchJson('http://127.0.0.1:3000/api/orders?size=50&clientId=' + encodeURIComponent(cid)).then((body) => {
  const rows = (body.data && body.data.items) || []
  const real = rows.map(sandbox.buildOrder)

  // 视觉验收用样本：退款中/已退款/多件/长标题，这些状态真实库里未必有，只用来验证样式分支
  const fixture = [
    sandbox.buildOrder({
      id: 'MP202612072893',
      product: '【周杰伦同款】1MORE万魔 Mini10蓝牙入耳式耳机舒适跑步运动耳机',
      qty: 1,
      amount: 90,
      status: '退款中',
      createdAt: '2026-12-07 06:04',
      address: { name: '姜', phone: '13700000000', region: '山西省太原市小店区', detail: '12号街' },
      image: rows[0] && rows[0].image,
      items: [],
    }),
    sandbox.buildOrder({
      id: 'MP202612079779',
      product: '【周杰伦同款】1MORE万魔 Mini10蓝牙入耳式耳机',
      qty: 2,
      amount: 180,
      status: '已付款',
      createdAt: '2026-12-07 04:27',
      address: { name: '姜三', phone: '13700000000', region: '北京市东城区', detail: '111号' },
      image: rows[0] && rows[0].image,
      items: [
        { productId: 'p1', title: '【周杰伦同款】1MORE万魔 Mini10蓝牙入耳式耳机', qty: 2, price: 90, lineAmount: 180, image: rows[0] && rows[0].image },
      ],
    }),
    sandbox.buildOrder({
      id: 'MP202612077129',
      product: '便携蓝牙音箱 户外防水',
      qty: 1,
      amount: 129,
      status: '已退款',
      createdAt: '2026-12-07 02:11',
      address: { name: '刘总', phone: '13700000000', region: '湖南省长沙市岳麓区', detail: '梅溪湖' },
      image: rows[0] && rows[0].image,
      items: [],
    }),
  ]

  const list = process.env.FIXTURE === '0' ? real : fixture.concat(real)
  const html = `<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<meta name="viewport" content="width=${W}, initial-scale=1" />
<title>我的订单 · 视觉实测</title>
<style>
${css('app.wxss')}
${css('pages/orders/orders.wxss')}
html, body { margin: 0; width: ${W}px; }
body { background: #f4f5f7; }
.statusbar { height: 46px; background: #1c2340; color: #fff; display: flex; align-items: center; padding: 0 20px; font-size: 12px; }
.navbar { height: 40px; background: #1c2340; color: #fff; display: flex; align-items: center; justify-content: center; font-size: 16px; font-weight: 600; position: relative; }
.navbar .back { position: absolute; left: 16px; font-size: 18px; }
.caption { padding: 4px 0 10px; font-size: 11px; color: #8a8f9c; text-align: center; }
.tabs { position: static; }
</style></head>
<body>
<div class="statusbar">14:10</div>
<div class="navbar"><span class="back">‹</span>我的订单</div>
<div class="tabs">
  <div class="tab tab-on">全部</div>
  <div class="tab">待付款</div>
  <div class="tab">待发货</div>
  <div class="tab">待收货</div>
  <div class="tab">已完成</div>
</div>
<div class="container">
${list.map(card).join('')}
<div class="foot-note">只显示当前账号的订单 · 换设备可用下单手机号找回</div>
</div>
</body></html>`

  fs.mkdirSync(path.dirname(OUT), { recursive: true })
  fs.writeFileSync(OUT, html, 'utf8')
  console.log('预览已生成: ' + OUT)
  console.log('真实订单 ' + real.length + ' 单 + 视觉样本 3 张')
  real.forEach((c) => console.log('  ' + c.id + ' [' + c.status + '] ' + (c.goods[0].image ? '有图' : '无图')))
})
