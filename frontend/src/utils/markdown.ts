/**
 * 答案正文渲染：Markdown → 安全 DOM → 引用角标
 *
 * 三件事必须按顺序做，任何一步省掉都是 bug：
 *  1. marked 解析（LLM 返回的是 Markdown，直接当纯文本显示会把 `**` `-` 原样露出来）
 *  2. DOMPurify 消毒（模型输出里出现 <script> / onerror 不是理论风险，是必然）；
 *     同时禁掉 style 属性，否则模型给的样式能覆盖整个气泡布局
 *  3. 把正文里的 [1] [2] 换成可点击角标（只能在 DOM 层做，字符串替换会误伤代码块和链接）
 *
 * 为什么不用 v-html 一把梭：v-html 之后没法给角标绑事件，
 * 而这个项目的引用联动是「点 [2] 定位到第 2 个片段」，必须拿到 DOM 节点。
 */
import { Marked } from 'marked'
import DOMPurify from 'dompurify'

const md = new Marked({
  gfm: true,
  // LLM 写中文答案习惯一行一句、不打空行。按 CommonMark 这些换行会被吃掉，
  // 变成一大坨；breaks:true 更贴近用户实际看到的排版
  breaks: true,
})

// 消毒白名单：表格、代码、列表都要留，表单类一律不留（答案里没有表单）
const FORBID_TAGS = [
  'script', 'style', 'iframe', 'object', 'embed', 'form', 'input',
  'button', 'textarea', 'select', 'link', 'meta', 'base',
]

DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  // 外链一律新窗口 + noopener，避免答案里的链接把当前页导航走
  if (node.tagName === 'A') {
    node.setAttribute('target', '_blank')
    node.setAttribute('rel', 'noopener noreferrer nofollow')
  }
})

/** Markdown 源码 → 消毒后的 HTML 字符串 */
export function renderMarkdown(src: string): string {
  const raw = md.parse(src ?? '', { async: false }) as string
  return DOMPurify.sanitize(raw, {
    FORBID_TAGS,
    FORBID_ATTR: ['style', 'srcset', 'formaction'],
    ADD_ATTR: ['target', 'rel', 'tabindex'],
  })
}

/**
 * 把容器里纯文本中的 [n] 替换成 <sup class="cite-ref" data-ref="n">n</sup>
 *
 * 走 TreeWalker 只改文本节点，跳过 a/code/pre：
 *  - 代码块里的 arr[0] 不能被当成引用
 *  - 链接 [1](url) 已经是 <a>，再套角标会破坏结构
 */
function makeCiteNode(n: number, maxRef: number): HTMLElement {
  const sup = document.createElement('sup')
  sup.className = 'cite-ref'
  sup.textContent = String(n)
  sup.dataset.ref = String(n)
  if (n >= 1 && n <= maxRef) {
    sup.setAttribute('role', 'button')
    sup.tabIndex = 0
    sup.title = `查看引用片段 ${n}`
  } else {
    // 模型编了个不存在的编号：标记为悬空，样式上弱化且不可点
    sup.classList.add('is-dangling')
    sup.title = '该编号没有对应的引用片段'
  }
  return sup
}

/**
 * 把容器里纯文本中的 [n] 替换成 <sup class="cite-ref" data-ref="n">n</sup>
 *
 * 走 TreeWalker 只改文本节点，跳过 a/code/pre：
 *  - 代码块里的 arr[0] 不能被当成引用
 *  - 链接 [1](url) 已经是 <a>，再套角标会破坏结构
 *
 * 连续的 [1][3][4] 会被包进一个 .cite-group（nowrap）：
 * 中文可以在任意字符处断行，实测不包的时候 「…15.0% [1]」留在上一行、
 * 「[3][4]。」被甩到下一行，最后那个句号还单独成了一行——角标和它标注的
 * 句子被割开，读者根本对不上。顺带把紧随的标点也收进组里。
 */
function decorateCitations(root: HTMLElement, maxRef: number): void {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      const parent = (node as Text).parentElement
      if (!parent) return NodeFilter.FILTER_REJECT
      if (parent.closest('a, code, pre')) return NodeFilter.FILTER_REJECT
      return /\[\d{1,2}\]/.test(node.nodeValue ?? '')
        ? NodeFilter.FILTER_ACCEPT
        : NodeFilter.FILTER_REJECT
    },
  })

  const targets: Text[] = []
  while (walker.nextNode()) targets.push(walker.currentNode as Text)

  for (const textNode of targets) {
    const text = textNode.nodeValue ?? ''
    const frag = document.createDocumentFragment()
    const re = /((?:\[\d{1,2}\])+)([。，；：、,.;:]?)/g
    let last = 0
    let m: RegExpExecArray | null

    while ((m = re.exec(text)) !== null) {
      if (m.index > last) {
        frag.appendChild(document.createTextNode(text.slice(last, m.index)))
      }

      const group = document.createElement('span')
      group.className = 'cite-group'
      const inner = /\[(\d{1,2})\]/g
      let mm: RegExpExecArray | null
      while ((mm = inner.exec(m[1])) !== null) {
        group.appendChild(makeCiteNode(Number(mm[1]), maxRef))
      }
      // 紧跟的标点一起 nowrap，避免句号被挤到下一行开头
      if (m[2]) group.appendChild(document.createTextNode(m[2]))
      frag.appendChild(group)

      last = m.index + m[0].length
    }

    if (last < text.length) {
      frag.appendChild(document.createTextNode(text.slice(last)))
    }
    textNode.parentNode?.replaceChild(frag, textNode)
  }
}

/**
 * 把一段 Markdown 画进容器，并挂好引用角标。
 * maxRef 传当前答案的片段数，用于判断哪些编号是真的。
 */
export function paintAnswer(el: HTMLElement | null, src: string, maxRef = 0): void {
  if (!el) return
  el.innerHTML = renderMarkdown(src)
  decorateCitations(el, maxRef)
}
