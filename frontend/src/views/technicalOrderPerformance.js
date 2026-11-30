const percentFormatter = new Intl.NumberFormat('zh-CN', {
  style: 'percent',
  maximumFractionDigits: 1,
  useGrouping: false,
})

const scoreMetrics = [
  { key: 'response_rate', label: '工单及时响应率', weight: 5 },
  { key: 'completion_rate', label: '工单按期完成率', weight: 55 },
  { key: 'average_rate', label: '工单处理量', weight: 40, cap: 1.5 },
]

export const formatWorkOrderRate = value => value == null ? '—' : percentFormatter.format(value)

export function workOrderPerformance(row) {
  if (scoreMetrics.some(({ key }) => !Number.isFinite(row[key]))) return null

  let total = 0
  const breakdown = []
  for (const { key, label, weight, cap = Infinity } of scoreMetrics) {
    const rate = formatWorkOrderRate(Math.min(row[key], cap))
    // 以表格显示的百分比为准。用整数计算每项的百分之一分，避免在舍去小数时受浮点误差影响。
    const tenthsOfPercent = Math.round(Number(rate.slice(0, -1)) * 10)
    const hundredthsOfPoint = Math.trunc(tenthsOfPercent * weight / 10)
    total += hundredthsOfPoint
    breakdown.push({ key, label, rate, weight, points: (hundredthsOfPoint / 100).toFixed(2) })
  }
  return { total: (total / 100).toFixed(2), breakdown }
}
