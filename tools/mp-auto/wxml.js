/**
 * 极简 WXML 渲染器（只覆盖这个项目用到的语法，够用来做真机前的视觉/结构验收）：
 * - {{ }} 插值（支持三元、比较、!、属性访问）
 * - wx:if / wx:elif / wx:else
 * - wx:for / wx:for-item / wx:for-index / wx:key
 * - 标签映射：view→div、text→span、image→img、scroll-view→div、input→input、picker→div
 *
 * 为什么要它：微信开发者工具的自动化端口在有些机器上起不来（cli auto 不监听），
 * 又必须验证「订单列表到底渲染没渲染」这类问题——只能自己把 wxml 跑一遍。
 */
const MAP = {
  view: 'div',
  text: 'span',
  image: 'img',
  'scroll-view': 'div',
  picker: 'div',
  input: 'input',
  button: 'button',
  swiper: 'div',
  'swiper-item': 'div',
  navigator: 'div',
  block: null,
}

function tokenize(src) {
  const nodes = []
  let i = 0
  while (i < src.length) {
    const lt = src.indexOf('<', i)
    if (lt === -1) {
      if (src.slice(i).trim()) nodes.push({ type: 'text', text: src.slice(i) })
      break
    }
    if (lt > i) nodes.push({ type: 'text', text: src.slice(i, lt) })
    if (src.startsWith('<!--', lt)) {
      const end = src.indexOf('-->', lt)
      i = end === -1 ? src.length : end + 3
      continue
    }
    let j = lt + 1
    let quote = ''
    while (j < src.length) {
      const ch = src[j]
      if (quote) {
        if (ch === quote) quote = ''
      } else if (ch === '"' || ch === "'") quote = ch
      else if (ch === '>') break
      j++
    }
    const raw = src.slice(lt + 1, j)
    i = j + 1
    if (raw.startsWith('/')) {
      nodes.push({ type: 'close', tag: raw.slice(1).trim() })
      continue
    }
    const selfClose = raw.endsWith('/')
    const body = selfClose ? raw.slice(0, -1) : raw
    const m = body.match(/^([\w-]+)/)
    if (!m) continue
    nodes.push({ type: 'open', tag: m[1], attrs: parseAttrs(body.slice(m[1].length)), selfClose })
  }
  return nodes
}

function parseAttrs(s) {
  const out = {}
  const re = /([\w:.\-]+)(?:\s*=\s*"([^"]*)"|\s*=\s*'([^']*)')?/g
  let m
  while ((m = re.exec(s))) out[m[1]] = m[2] !== undefined ? m[2] : m[3] !== undefined ? m[3] : ''
  return out
}

function build(nodes) {
  const root = { tag: '#root', attrs: {}, children: [] }
  const stack = [root]
  for (const n of nodes) {
    if (n.type === 'text') {
      if (n.text.trim()) stack[stack.length - 1].children.push({ tag: '#text', text: n.text })
      continue
    }
    if (n.type === 'close') {
      for (let k = stack.length - 1; k > 0; k--) {
        if (stack[k].tag === n.tag) {
          stack.length = k
          break
        }
      }
      continue
    }
    const el = { tag: n.tag, attrs: n.attrs, children: [] }
    stack[stack.length - 1].children.push(el)
    if (!n.selfClose) stack.push(el)
  }
  return root
}

const cache = new Map()
function evalExpr(expr, scope) {
  let fn = cache.get(expr)
  if (!fn) {
    try {
      fn = new Function('scope', 'with (scope) { return (' + expr + '); }')
    } catch (e) {
      fn = () => ''
    }
    cache.set(expr, fn)
  }
  try {
    return fn(scope)
  } catch (e) {
    return ''
  }
}

function interp(str, scope) {
  if (typeof str !== 'string') return str
  // 只有一个 {{}} 时才整体取值；「{{a}} {{b}}」这种要逐段替换，
  // 用 [\s\S]+? 会把多段一起吞掉，算出个空串（这就是收货行显示为空的原因）
  const only = str.match(/^\{\{([^{}]+)\}\}$/)
  if (only) return evalExpr(only[1], scope)
  return str.replace(/\{\{([\s\S]+?)\}\}/g, (_, e) => {
    const v = evalExpr(e, scope)
    return v === undefined || v === null || v === false ? '' : String(v)
  })
}

const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;')

function renderChildren(children, scope) {
  let out = ''
  let chainDone = false
  for (const c of children) {
    if (c.tag === '#text') {
      out += esc(interp(c.text, scope))
      chainDone = false
      continue
    }
    const a = c.attrs || {}
    const hasIf = 'wx:if' in a
    const hasElif = 'wx:elif' in a
    const hasElse = 'wx:else' in a
    if (hasIf) {
      const pass = !!interp(a['wx:if'], scope)
      chainDone = pass
      if (pass) out += renderNode(c, scope)
      continue
    }
    if (hasElif) {
      if (chainDone) continue
      const pass = !!interp(a['wx:elif'], scope)
      if (pass) {
        chainDone = true
        out += renderNode(c, scope)
      }
      continue
    }
    if (hasElse) {
      if (!chainDone) out += renderNode(c, scope)
      chainDone = false
      continue
    }
    chainDone = false
    out += renderNode(c, scope)
  }
  return out
}

function renderNode(el, scope) {
  const a = el.attrs || {}
  // wx:for 优先级高于 wx:if（和微信一致：先循环，再按 item 判断）
  if ('wx:for' in a) {
    const list = interp(a['wx:for'], scope) || []
    const itemKey = a['wx:for-item'] || 'item'
    const idxKey = a['wx:for-index'] || 'index'
    let out = ''
    const arr = Array.isArray(list) ? list : []
    arr.forEach((v, i) => {
      const s = Object.create(scope)
      s[itemKey] = v
      s[idxKey] = i
      if ('wx:if' in a && !interp(a['wx:if'], s)) return
      out += renderNodeBody(el, s)
    })
    return out
  }
  return renderNodeBody(el, scope)
}

function renderNodeBody(el, scope) {
  const a = el.attrs || {}
  const tag = MAP[el.tag] === undefined ? el.tag : MAP[el.tag]
  const inner = renderChildren(el.children || [], scope)
  if (tag === null) return inner // <block>

  if (tag === 'img') {
    const src = interp(a.src || '', scope)
    return `<img ${a.class ? `class="${esc(interp(a.class, scope))}"` : ''} src="${esc(src)}" />`
  }
  if (tag === 'input') {
    const val = interp(a.value || '', scope)
    return `<input class="${esc(interp(a.class || '', scope))}" value="${esc(val)}" placeholder="${esc(interp(a.placeholder || '', scope))}" />`
  }

  const cls = a.class ? ` class="${esc(interp(a.class, scope))}"` : ''
  const style = a.style ? ` style="${esc(interp(a.style, scope))}"` : ''
  return `<${tag}${cls}${style}>${inner}</${tag}>`
}

function normalize(html) {
  // 小程序里 text 是行内，div 里的裸文字也要有落点
  return html.replace(/>\s+</g, '><')
}

function render(wxml, data) {
  return normalize(renderChildren(build(tokenize(wxml)).children, Object.assign({}, data)))
}

module.exports = { render }
