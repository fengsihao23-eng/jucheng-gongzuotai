import MarkdownIt from 'markdown-it'
import hljs from 'highlight.js/lib/core'
import javascript from 'highlight.js/lib/languages/javascript'
import typescript from 'highlight.js/lib/languages/typescript'
import json from 'highlight.js/lib/languages/json'
import python from 'highlight.js/lib/languages/python'
import bash from 'highlight.js/lib/languages/bash'
import sql from 'highlight.js/lib/languages/sql'
import xml from 'highlight.js/lib/languages/xml'
import css from 'highlight.js/lib/languages/css'
import yaml from 'highlight.js/lib/languages/yaml'

for (const [name, language] of Object.entries({ javascript, typescript, json, python, bash, sql, xml, css, yaml })) {
  hljs.registerLanguage(name, language)
}

// 原生 HTML 始终作为文字显示；链接继续使用 MarkdownIt 的协议校验。
const md = new MarkdownIt({ html: false, linkify: true, breaks: false, typographer: false })
const escape = md.utils.escapeHtml
const copyIcon = '<svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><rect x="7" y="7" width="9" height="10" rx="2"/><path d="M12 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2"/></svg>'
const copyButton = (kind, label) => `<button type="button" class="md-copy" data-copy="${kind}" aria-label="${label}" title="${label}">${copyIcon}<span>${label}</span></button>`

md.renderer.rules.fence = (tokens, idx) => {
  const token = tokens[idx]
  const language = token.info.trim().split(/\s+/)[0].toLowerCase()
  let code = escape(token.content)
  // 大段纯文本无需高亮，避免流式回复期间重复解析过多内容。
  if (language && hljs.getLanguage(language) && token.content.length < 50000) {
    code = hljs.highlight(token.content, { language, ignoreIllegals: true }).value
  }
  return `<section class="md-code"><div class="md-code-bar"><span>${escape(language || 'text')}</span>${copyButton('code', '复制代码')}</div><pre tabindex="0"><code class="hljs">${code}</code></pre></section>\n`
}

md.renderer.rules.table_open = () => `<section class="md-table"><div class="md-table-scroll" tabindex="0" role="region" aria-label="数据表格，可左右滚动"><table>\n`
md.renderer.rules.table_close = () => `</table></div><div class="md-table-bar">${copyButton('table', '复制表格')}</div></section>\n`

const defaultLink = md.renderer.rules.link_open || ((tokens, idx, options, env, self) => self.renderToken(tokens, idx, options))
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  tokens[idx].attrSet('target', '_blank')
  tokens[idx].attrSet('rel', 'noopener noreferrer')
  return defaultLink(tokens, idx, options, env, self)
}

// 远程图片以可点击链接展示，避免模型输出导致浏览器自动请求外部资源。
md.renderer.rules.image = (tokens, idx) => {
  const token = tokens[idx]
  return `<a href="${escape(token.attrGet('src') || '')}" target="_blank" rel="noopener noreferrer">${escape(token.content || '查看图片')}</a>`
}

export function richText(text) {
  return md.render(String(text ?? '').replace(/\r\n?/g, '\n'))
}

// 图表明细、复制和文件导出复用同一组类目与系列。空白值始终保留为空。
export function artifactTable(art) {
  if (art.type === 'html') {
    return { header: ['项目', '说明'], rows: [['交互简报', art.title || 'HTML 简报']] }
  }
  if (art.type === 'chart') {
    const series = art.series || []
    const unit = art.unit ? '（' + art.unit + '）' : ''
    return {
      header: ['类别', ...series.map(s => s.name + unit)],
      rows: (art.categories || []).map((name, i) => [name, ...series.map(s => s.data?.[i] ?? '')]),
    }
  }
  const columns = art.columns || []
  return {
    header: columns.map(c => c.title),
    rows: (art.rows || []).map(r => columns.map(c => r[c.key] ?? '')),
  }
}

// 将 Markdown 回复清洗为适合语音朗读的简洁纯文本，跳过冗长代码块与链接语法。
export function plainSpeechText(text) {
  return String(text ?? '')
    .replace(/```[\s\S]*?```/g, '，此处包含一段代码示例，')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/^\s*#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/^\s*\d+\.\s+/gm, '')
    .replace(/[*_~>|]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

export function downloadHtmlFile(title, html) {
  const safeName = String(title || '小聚交互简报').replace(/[\\/:*?"<>|]/g, '_').slice(0, 80)
  const blob = new Blob([String(html || '')], { type: 'text/html;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = safeName + '.html'
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 2500)
}

export function printHtmlDocument(title, html) {
  // 严守零 XSS 红线：不在同源新标签页执行外部/模型 HTML；
  // 通过一次性 opaque-origin 隐藏沙箱 iframe（不含 allow-same-origin）安全触发系统打印 / 导出 PDF。
  const content = String(html || '')
  const printTrigger = '<script>window.addEventListener("load",function(){setTimeout(function(){try{window.print();}catch(e){}},260);});<\/script>'
  const srcdoc = /<\/body>/i.test(content)
    ? content.replace(/<\/body>/i, printTrigger + '</body>')
    : `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>${escape(title || '交互简报')}</title></head><body>${content}${printTrigger}</body></html>`
  const frame = document.createElement('iframe')
  frame.setAttribute('sandbox', 'allow-scripts allow-modals')
  frame.setAttribute('referrerpolicy', 'no-referrer')
  frame.setAttribute('aria-hidden', 'true')
  frame.style.cssText = 'position:fixed;right:0;bottom:0;width:1px;height:1px;border:0;opacity:0;pointer-events:none;'
  frame.srcdoc = srcdoc
  document.body.appendChild(frame)
  setTimeout(() => {
    try { frame.remove() } catch { /* ignore */ }
  }, 60000)
  return 'sandbox-print'
}

// 用户资料中的公式按原文传给表格软件，保留普通负数。复制到剪贴板时也要处理表头和制表符。
export function spreadsheetCell(value, clipboard = false) {
  const raw = String(value ?? '')
  const text = clipboard ? raw.replace(/[\r\n\t]+/g, ' ') : raw
  if (typeof value !== 'string' || !/^\s*[=+@-]/.test(text) || /^[+-]?\d+(?:\.\d+)?$/.test(text)) return text
  return "'" + text
}

export function copyGrid(rows) {
  return rows.map(row => row.map(v => spreadsheetCell(v, true)).join('\t')).join('\n')
}

export function reportMarkdown(text, artifacts) {
  const escapeCell = value => String(value ?? '').replace(/[\r\n]+/g, ' ').replace(/([\\|*_[\]<>\x60~])/g, '\\$1')
  const row = list => '| ' + list.map(escapeCell).join(' | ') + ' |'
  const parts = [text]
  for (const art of artifacts || []) {
    if (art.type === 'html') {
      parts.push('## ' + escapeCell(art.title || 'HTML 交互简报'))
      if (art.subtitle) parts.push(escapeCell(art.subtitle))
      parts.push('> （含交互式 HTML 简报，可在小聚预览栏查看或导出独立网页）')
      continue
    }
    const { header, rows } = artifactTable(art)
    parts.push('## ' + escapeCell(art.title))
    if (art.subtitle) parts.push(escapeCell(art.subtitle))
    if (art.kpis?.length) parts.push(art.kpis.map(k => '- **' + escapeCell(k.label) + '** ' + escapeCell(k.value)).join('\n'))
    parts.push([row(header), row(header.map(() => '---')), ...rows.map(row)].join('\n'))
  }
  return parts.join('\n\n')
}
