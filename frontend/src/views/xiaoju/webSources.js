// 来源由任务真实返回。只接受可直接打开的公开网页，不从模型的正文推算链接。
const label = (value, limit) => typeof value === 'string'
  ? value.replace(/[\u202a-\u202e\u2066-\u2069]/g, '').replace(/\s+/g, ' ').trim().slice(0, limit) : ''

export function webSources(value) {
  if (!Array.isArray(value)) return []
  const items = [], seen = new Set()
  for (const [index, row] of value.entries()) {
    const url = row?.url
    if (typeof url !== 'string' || url.length > 4096 || !/^https?:\/\//i.test(url)) continue
    let link
    try { link = new URL(url) } catch { continue }
    const host = link.hostname.replace(/\.$/, '')
    // 搜索结果只链接到公开域名，忽略凭证、IP 字面量及本地地址。
    if (link.username || link.password || link.origin === location.origin ||
        !host.includes('.') || host.includes(':') || /^\d+\.\d+\.\d+\.\d+$/.test(host) ||
        /\.(localhost|local|internal|lan|home|localdomain)$/.test(host) || seen.has(link.href)) continue
    seen.add(link.href)
    const date = label(row.published_at, 30).replace(/^(\d{4}-\d\d-\d\d)T.*/, '$1')
    items.push({ number: index + 1, title: label(row.title, 200) || host, url: link.href, host,
      source: label(row.source, 60), date, snippet: label(row.snippet, 500) })
  }
  return items
}
