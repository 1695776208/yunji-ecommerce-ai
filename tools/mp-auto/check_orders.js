/**
 * 静态实测：拿真实接口数据跑一遍订单列表的卡片映射（buildOrder）。
 * 小程序页面不能 require 出内部函数，这里用 vm 把页面脚本当脚本执行，
 * 顶层的 function 声明会挂到 context 上，于是可以直接调用 buildOrder。
 */
const fs = require('fs')
const path = require('path')
const vm = require('vm')
const http = require('http')

const ROOT = path.resolve(__dirname, '../../miniprogram')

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
            reject(new Error('非 JSON 响应: ' + buf.slice(0, 120)))
          }
        })
      })
      .on('error', reject)
  })
}

const cid = process.argv[2] || 'wx-mxk91e77-pe9por3x'

const sandbox = {
  console,
  // 页面脚本是相对 pages/orders/ 写的，require 要按它的目录解析，否则会去找 tools/ 下的路径
  require: (p) => require(path.resolve(ROOT, 'pages/orders', p)),
  getApp: () => ({ globalData: { clientId: cid } }),
  Page: () => {},
  wx: { showToast() {}, navigateTo() {} },
  module: { exports: {} },
}
sandbox.global = sandbox
vm.createContext(sandbox)

const src = fs.readFileSync(path.join(ROOT, 'pages/orders/orders.js'), 'utf8')
vm.runInContext(src, sandbox, { filename: 'orders.js' })

if (typeof sandbox.buildOrder !== 'function') {
  console.error('FAIL: buildOrder 没有暴露出来，映射逻辑无法被验证')
  process.exit(1)
}

fetchJson('http://127.0.0.1:3000/api/orders?size=50&clientId=' + encodeURIComponent(cid))
  .then((body) => {
    if (body.code !== 0) throw new Error('接口返回 ' + JSON.stringify(body).slice(0, 200))
    const rows = body.data.items || []
    console.log(`账号 ${cid} 订单数: ${body.data.total}（本页 ${rows.length}）`)
    const cards = rows.slice(0, 6).map(sandbox.buildOrder)
    cards.forEach((c, i) => {
      const g = c.goods[0] || {}
      console.log(
        `\n#${i + 1} ${c.id}  [${c.status}] ${c.tagClass}` +
          `\n   商品: ${g.title ? g.title.slice(0, 26) : '(无)'} | ¥${g.priceText} × ${g.qty} = ¥${g.lineText}` +
          `\n   图: ${g.image ? '有 ' + g.image.slice(-32) : '缺失!'}` +
          `\n   寄往: ${c.hasAddress ? c.addrName + ' ' + c.addrText : '(无地址)'}` +
          `\n   合计: 共 ${c.qty} 件 实付 ¥${c.amountText} | 时间 ${c.createdText}` +
          `\n   退款: ${c.refunding ? '退款中·' + c.refundNote : c.refunded ? '已退款' : '无'}`
      )
    })

    // 断言：每张卡必须有商品行、有图（无图仅在商品本身没图时允许）、有金额
    let bad = 0
    const all = rows.map(sandbox.buildOrder)
    all.forEach((c) => {
      if (!c.goods.length) { console.log('NO_GOODS', c.id); bad++ }
      if (!c.id || !c.status) { console.log('NO_HEAD', c.id); bad++ }
      if (c.goods.some((g) => !g.priceText || !g.lineText)) { console.log('NO_PRICE', c.id); bad++ }
    })
    const noImg = all.filter((c) => !c.goods.some((g) => g.image))
    console.log(`\n映射检查: ${all.length} 单，结构异常 ${bad} 个，缺图 ${noImg.length} 个`)
    if (noImg.length) console.log('缺图单号: ' + noImg.map((c) => c.id).join(', '))
    process.exit(bad ? 1 : 0)
  })
  .catch((e) => {
    console.error('FAIL:', e.message)
    process.exit(1)
  })
