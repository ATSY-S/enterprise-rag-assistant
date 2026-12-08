/**
 * 答案渲染的单测：Markdown → 消毒 → 引用角标
 *
 * 为什么这三步必须分开断言：
 *  1. 消毒漏一步就是 XSS——模型输出里出现 <script> / onerror 是必然不是可能；
 *  2. 角标要在 DOM 层做。字符串替换会误伤代码块里的 arr[0] 和链接文本；
 *  3. 连续角标必须包进一个 nowrap 组，否则中文断行会把角标和它标注的句子割开。
 *
 * 这里有两条断言不用「整段 HTML 字符串相等」，改用选择器：
 * marked 的输出格式会随版本变，钉死字符串等于给自己制造升级障碍。
 */
import { describe, it, expect } from 'vitest'
import { renderMarkdown, paintAnswer } from './markdown'

/** 挂一个容器，跑完 paintAnswer 再返回 */
function paint(src: string, maxRef = 0): HTMLElement {
  const el = document.createElement('div')
  paintAnswer(el, src, maxRef)
  return el
}

describe('renderMarkdown：消毒', () => {
  it('script 标签必须消失', () => {
    const html = renderMarkdown('<p>正常</p><script>alert(1)</script>')
    expect(html).not.toContain('<script')
    expect(html).toContain('正常')
  })

  it('img 的 onerror 事件属性必须消失（最常见的 XSS 入口）', () => {
    const html = renderMarkdown('<img src="x" onerror="alert(1)">')
    expect(html.toLowerCase()).not.toContain('onerror')
  })

  it('style 属性必须消失（否则模型给的样式能压掉整个气泡布局）', () => {
    const html = renderMarkdown('<p style="position:fixed;top:0">飘起来</p>')
    expect(html.toLowerCase()).not.toContain('style=')
    expect(html).toContain('飘起来')
  })

  it('外链自动加 target 与 rel，避免把当前页导航走', () => {
    const html = renderMarkdown('[文档](https://example.com/doc)')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('rel="noopener noreferrer nofollow"')
  })

  it('表格、代码、列表这些正常排版要留下', () => {
    const md = '| a | b |\n| - | - |\n| 1 | 2 |\n\n```js\nconst x = 1\n```\n\n- 项目'
    const html = renderMarkdown(md)
    expect(html).toContain('<table')
    expect(html).toContain('<code')
    expect(html).toContain('<li')
  })

  it('单换行按 breaks:true 渲染成换行（中文答案习惯一行一句）', () => {
    const html = renderMarkdown('第一行\n第二行')
    expect(html).toContain('<br')
  })

  it('空输入不抛错', () => {
    expect(() => renderMarkdown(undefined as unknown as string)).not.toThrow()
  })
})

describe('paintAnswer：引用角标', () => {
  it('把 [1] 换成带 data-ref 的角标，并和紧跟的标点包进同一个组', () => {
    const el = paint('营收增长 15.0% [1]。', 2)
    const sup = el.querySelector('sup.cite-ref')
    expect(sup).not.toBeNull()
    expect(sup?.textContent).toBe('1')
    expect(sup?.getAttribute('data-ref')).toBe('1')
    expect(sup?.getAttribute('role')).toBe('button')
    expect(sup?.getAttribute('tabindex')).toBe('0')

    const group = sup?.closest('.cite-group')
    expect(group).not.toBeNull()
    // 句号被收进组里，断行时不会孤零零落到下一行开头
    expect(group?.textContent).toBe('1。')
  })

  it('编号超出片段数时标记为悬空且不可点', () => {
    const el = paint('这是编造的引用 [3]。', 1)
    const sup = el.querySelector('sup.cite-ref')
    expect(sup?.classList.contains('is-dangling')).toBe(true)
    expect(sup?.hasAttribute('role')).toBe(false)
    expect(sup?.hasAttribute('tabindex')).toBe(false)
  })

  it('连续角标合并成一个组（中文断行会把它们拆散）', () => {
    const el = paint('结论 [1][3][4]。', 4)
    const groups = el.querySelectorAll('.cite-group')
    expect(groups).toHaveLength(1)
    expect(groups[0].querySelectorAll('sup.cite-ref')).toHaveLength(3)
    expect(groups[0].textContent).toBe('134。')
  })

  it('两位数编号整体识别', () => {
    const el = paint('长文档 [12]。', 12)
    const sup = el.querySelector('sup.cite-ref')
    expect(sup?.textContent).toBe('12')
    expect(sup?.classList.contains('is-dangling')).toBe(false)
  })

  it('代码块里的 arr[0] 不能被当成引用', () => {
    const el = paint('看这段：\n\n```js\nconst a = arr[0]\n```\n', 5)
    expect(el.querySelectorAll('sup.cite-ref')).toHaveLength(0)
    expect(el.textContent).toContain('arr[0]')
  })

  it('链接文本里的 [2] 不能被套角标（会破坏 <a> 结构）', () => {
    const el = paint('<a href="https://example.com">[2]</a>', 5)
    expect(el.querySelectorAll('sup.cite-ref')).toHaveLength(0)
    expect(el.querySelector('a')?.textContent).toBe('[2]')
  })

  it('没有引用的答案原样保留，不产生空角标', () => {
    const el = paint('这是一段没有引用的回答。', 3)
    expect(el.querySelectorAll('sup.cite-ref')).toHaveLength(0)
    // marked 会在 <p> 后留一个换行，用 trim 比较内容本身
    expect(el.textContent?.trim()).toBe('这是一段没有引用的回答。')
  })

  it('片段数为 0 时所有编号都是悬空（宁可弱化也不能点出空面板）', () => {
    const el = paint('引用 [1] 和 [2]。', 0)
    const sups = el.querySelectorAll('sup.cite-ref')
    expect(sups).toHaveLength(2)
    sups.forEach((s) => expect(s.classList.contains('is-dangling')).toBe(true))
  })

  it('同一段里多处引用分别成组', () => {
    const el = paint('先说 [1]，再说 [2]。', 2)
    const groups = el.querySelectorAll('.cite-group')
    expect(groups).toHaveLength(2)
    expect(groups[0].textContent).toBe('1，')
    expect(groups[1].textContent).toBe('2。')
  })

  it('容器为 null 时安静返回，不抛错', () => {
    expect(() => paintAnswer(null, '文本 [1]', 1)).not.toThrow()
  })
})
