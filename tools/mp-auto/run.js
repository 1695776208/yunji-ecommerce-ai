/* 小程序真机（开发者工具模拟器）实测：跑通「订单页有图 → 咨询改地址 → 出卡 → 弹层填地址」并截图 */
const automator = require('miniprogram-automator')
const path = require('path')

const OUT = path.join(__dirname, '..', '..', 'shots')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function shot(mp, name) {
  const file = path.join(OUT, name)
  await mp.screenshot({ path: file })
  console.log('SHOT', file)
}

;(async () => {
  const mp = await automator.connect({ wsEndpoint: 'ws://127.0.0.1:9420' })
  console.log('connected')

  const cid = await mp.evaluate(() => getApp().globalData.clientId)
  console.log('clientId =', cid)

  // 1. 订单页：必须有商品图
  let page = await mp.reLaunch('/pages/orders/orders')
  await sleep(2500)
  const count = await page.evaluate(() => getApp() && undefined)
  const len = (await page.data('list')).length
  console.log('订单数 =', len)
  const first = (await page.data('list'))[0]
  console.log('第一单 =', first && first.id, first && first.status, 'image =', first && first.image)
  await shot(mp, 'mp-orders.png')

  // 2. 会话页：说「我要修改收货地址」，应出地址卡
  page = await mp.reLaunch('/pages/chat/chat')
  await sleep(1500)
  const input = await page.$('.chat-input')
  await input.input('我要修改收货地址')
  await sleep(300)
  const sendBtn = await page.$('.chat-send')
  await sendBtn.tap()
  await sleep(4000)
  const msgs = await page.data('messages')
  const last = msgs[msgs.length - 1] || {}
  const card = last.card || {}
  console.log('最新 AI 回复 =', (last.content || '').slice(0, 60))
  console.log('卡片 =', card.kind, card.id, card.status, 'canEdit =', card.canEdit, 'image =', card.image)
  await shot(mp, 'mp-chat-card.png')

  // 3. 点「填写新地址」→ 底部弹层
  const editBtn = await page.$('.ac-edit-btn')
  if (!editBtn) {
    console.log('NO_EDIT_BTN')
  } else {
    await editBtn.tap()
    await sleep(1200)
    const show = await page.data('addrShow')
    console.log('弹层已打开 =', show)
    await shot(mp, 'mp-address-sheet.png')
  }

  console.log('DONE')
  process.exit(0)
})().catch((err) => {
  console.error('FAIL', err && err.message)
  process.exit(1)
})
