/**
 * WXML 结构体检：
 * 1. wx:elif / wx:else 必须紧跟在同级的 wx:if / wx:elif 之后 —— 这一条正是
 *    「客服端订单列表整块不渲染」的病根：wx:elif 挂到了另一个 wx:if 的链上，
 *    条件为真时整条链被跳过，后面的列表永远不出现。
 * 2. wxml 里 bind/catch 调用的每个方法都要在 js 里定义。
 * 3. wx:for + wx:key 的清单渲染不能漏 wx:key。
 */
const fs = require('fs')
const path = require('path')

const ROOT = path.resolve(__dirname, '../../miniprogram')
const app = JSON.parse(fs.readFileSync(path.join(ROOT, 'app.json'), 'utf8'))

const VOID = new Set(['image', 'input', 'icon', 'progress', 'slider', 'switch', 'import', 'include', 'wxs'])

function parse(src) {
  const root = { tag: '#root', attrs: '', children: [], parent: null, line: 0 }
  const stack = [root]
  let i = 0
  let line = 1
  while (i < src.length) {
    const lt = src.indexOf('<', i)
    const text = src.slice(i, lt === -1 ? src.length : lt)
    line += (text.match(/\n/g) || []).length
    if (lt === -1) break
    if (src.startsWith('<!--', lt)) {
      const end = src.indexOf('-->', lt)
      line += (src.slice(lt, end).match(/\n/g) || []).length
      i = end + 3
      continue
    }
    // 扫描到标签结束，跳过引号里的 >
    let j = lt + 1
    let quote = ''
    while (j < src.length) {
      const ch = src[j]
      if (quote) {
        if (ch === quote) quote = ''
      } else if (ch === '"' || ch === "'") {
        quote = ch
      } else if (ch === '>') break
      j++
    }
    const raw = src.slice(lt + 1, j)
    const startLine = line
    line += (raw.match(/\n/g) || []).length
    i = j + 1
    if (raw.startsWith('/')) {
      const tag = raw.slice(1).trim()
      for (let k = stack.length - 1; k > 0; k--) {
        if (stack[k].tag === tag) {
          stack.length = k
          break
        }
      }
      continue
    }
    const selfClose = raw.endsWith('/')
    const body = selfClose ? raw.slice(0, -1) : raw
    const m = body.match(/^([a-zA-Z][\w-]*)\s*/)
    if (!m) continue
    const el = { tag: m[1], attrs: body.slice(m[1].length), children: [], parent: stack[stack.length - 1], line: startLine }
    el.parent.children.push(el)
    if (!selfClose && !VOID.has(el.tag)) stack.push(el)
  }
  return root
}

function has(el, name) {
  return new RegExp('(^|\\s)' + name + '(=|\\s|$)').test(el.attrs)
}

const problems = []
for (const p of app.pages) {
  const file = path.join(ROOT, p + '.wxml')
  const src = fs.readFileSync(file, 'utf8')
  const tree = parse(src)
  const walk = (el) => {
    el.children.forEach((c) => {
      if (has(c, 'wx:elif') || has(c, 'wx:else')) {
        const sibs = el.children
        const idx = sibs.indexOf(c)
        const prev = sibs[idx - 1]
        const ok = prev && (has(prev, 'wx:if') || has(prev, 'wx:elif'))
        if (!ok) problems.push(`${p}.wxml:${c.line} wx:${has(c, 'wx:if') ? 'if' : ''}${has(c, 'wx:elif') ? 'elif' : 'else'} 所在链断开（上一兄弟是 ${prev ? '<' + prev.tag + '>' : '无'}）`)
      }
      if (has(c, 'wx:for') && !has(c, 'wx:key')) problems.push(`${p}.wxml:${c.line} wx:for 缺 wx:key`)
      walk(c)
    })
  }
  walk(tree)

  // 事件处理器
  const js = fs.readFileSync(path.join(ROOT, p + '.js'), 'utf8')
  const handlers = new Set()
  const re = /(?:bind|catch)[a-zA-Z]+="([A-Za-z_][\w]*)"/g
  let m
  while ((m = re.exec(src))) handlers.add(m[1])
  handlers.forEach((h) => {
    if (!new RegExp('\\b' + h + '\\s*[:(]').test(js)) problems.push(`${p}.wxml 调用 ${h}() 但 ${p}.js 里没有`)
  })
}

console.log(`检查 ${app.pages.length} 个页面`)
if (problems.length) {
  console.log('问题:')
  problems.forEach((x) => console.log('  - ' + x))
  process.exit(1)
} else {
  console.log('结构校验通过：wx:if/elif/else 链完整、wx:for 都有 wx:key、事件处理器都有实现')
}
