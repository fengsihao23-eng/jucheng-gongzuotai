// 金额原值单位为元。原表空值、明确为零和未到月份分别处理。
export const known = value => value != null && String(value).trim() !== '' && Number.isFinite(Number(value))
export const numeric = value => known(value) ? Number(value) : null
export const amount = (value, digits = 2) => {
  if (!known(value)) return '未提供'
  const n = Number(value), unit = Math.abs(n) >= 1e8 ? 1e8 : Math.abs(n) >= 1e4 ? 1e4 : 1
  return (n / unit).toLocaleString('zh-CN', { maximumFractionDigits: digits }) + (unit === 1e8 ? ' 亿元' : unit === 1e4 ? ' 万元' : ' 元')
}
export const yuan = value => known(value) ? Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' 元' : '未提供'
export const metricNumber = value => {
  if (!known(value)) return '未提供'
  return Math.abs(value) < 10000 && Number(value) !== 0
    ? Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
    : (Number(value) / 10000).toFixed(1)
}
export const metricUnit = value => !known(value) ? '' : Math.abs(value) < 10000 && Number(value) !== 0 ? '元' : '万元'
export const month = value => Number(value.slice(5)) + '月'
export const nonzero = (rows, key) => rows.filter(row => known(row[key]) && Number(row[key]) !== 0)
export const palette = dark => dark
  ? ['#8db7fd', '#55ceb9', '#f3bb70', '#b6a4ea', '#ee9380', '#7392ad']
  : ['#254791', '#218f82', '#c18b3e', '#8172ae', '#cb705b', '#8395ac']

export function groupOptions(sign, months, period) {
  if (sign?.year?.available === false) return []
  const groups = (sign?.year?.breakdowns || []).filter(group => group.items?.length)
  const bins = new Map()
  for (const row of months) {
    if (row.month > period || !known(row.sign_amount)) continue
    const quarter = Math.ceil(Number(row.month.slice(5)) / 3)
    const item = bins.get(quarter) || { name: '第' + quarter + '季度', amount: 0, count: 0 }
    item.amount += Number(row.sign_amount)
    item.count += row.sign_count || 0
    bins.set(quarter, item)
  }
  const items = [...bins.values()]
  // 分组缺失时可用已核验的季度结构，缺失的月份不会被当作零。
  if (items.length > 1 && known(sign?.year?.amount) &&
      Math.abs(items.reduce((s, x) => s + x.amount, 0) - Number(sign.year.amount)) < 0.005) {
    groups.push({ field: 'quarter', label: '季度', items })
  }
  return groups.sort((a, b) => Number(nonzero(b.items, 'amount').length >= 2) - Number(nonzero(a.items, 'amount').length >= 2))
}

export function trend(rows, key, selected, dark) {
  const c = palette(dark), axis = dark ? '#aabbd6' : '#6b778d'
  const count = key === 'sign_count', pay = key === 'pay_amount'
  const amounts = rows.map(x => numeric(x[key]))
  const unit = !count && amounts.some(n => Math.abs(n) >= 10000) ? 10000 : 1
  const name = count ? '签约数量' : pay ? '实际回款' : '签约金额'
  const label = n => (n / unit).toLocaleString('zh-CN', { maximumFractionDigits: unit > 1 && Math.abs(n) < 100 ? 6 : 2 })
  const color = pay ? c[1] : c[0]
  const line = dark ? 'rgba(195,215,255,.13)' : '#e6ebf4'
  return {
    animationDuration: 350, animationDurationUpdate: 240, aria: { enabled: true },
    grid: { left: 3, top: 26, right: 5, bottom: 4, containLabel: true },
    tooltip: { trigger: 'axis', confine: true, renderMode: 'richText', axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(129,154,198,.1)' } },
      formatter: points => {
        const row = rows[points[0]?.dataIndex]
        if (!row) return ''
        const n = row.sign_count == null ? '' : '  ·  ' + row.sign_count + ' 份'
        return [row.month, '签约  ' + yuan(row.sign_amount) + n, '回款  ' + yuan(row.pay_amount) +
          (row.pay_count == null ? '' : '  ·  ' + row.pay_count + ' 笔')].join('\n')
      } },
    xAxis: { type: 'category', data: rows.map(x => month(x.month)), axisTick: { show: false },
      axisLine: { lineStyle: { color: line } }, splitLine: { show: false },
      axisLabel: { color: (_, i) => rows[i]?.month === selected ? color : axis, margin: 13, hideOverlap: true } },
    yAxis: { type: 'value', minInterval: count ? 1 : undefined, splitNumber: 4,
      splitLine: { lineStyle: { color: line, type: 'dashed' } }, axisLabel: { color: axis, formatter: label } },
    series: [{ type: 'bar', name, barMaxWidth: 34, barWidth: '48%',
      data: rows.map((row, index) => ({ value: amounts[index], itemStyle: { color: row.month === selected ? c[1] : color,
        borderRadius: amounts[index] < 0 ? [0, 0, 4, 4] : [4, 4, 0, 0] } })),
      emphasis: { itemStyle: { color: c[2] } },
      label: { show: true, position: 'top', distance: 5, fontSize: 11, color: axis,
        formatter: ({ value }) => value ? label(value) : '' }, labelLayout: { hideOverlap: true } }],
  }
}
