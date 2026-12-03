const timeZone = 'Asia/Shanghai'
const monthFormat = new Intl.DateTimeFormat('sv-SE', { timeZone, year: 'numeric', month: '2-digit' })
const compactFormat = new Intl.DateTimeFormat('en-US', {
  timeZone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
const fullFormat = new Intl.DateTimeFormat('sv-SE', {
  timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

export const currentOrderMonth = () => monthFormat.format(new Date())
export const orderTime = value => value ? compactFormat.format(new Date(value)).replace(',', '') : '—'
export const fullOrderTime = value => value ? fullFormat.format(new Date(value)) : '—'
export const orderDayLabel = day => `${Number(day.slice(5, 7))}月${Number(day.slice(-2))}日`

export const orderStatuses = {
  waiting: { label: '待接单', tone: 'warning' },
  in_progress: { label: '处理中', tone: 'primary' },
  completed: { label: '已完成', tone: 'success' },
  unverified: { label: '待核对', tone: 'info' },
}

export const orderMetrics = [
  { key: 'order_count', label: '本月提交', basis: 'submitted' },
  { key: 'accepted_count', label: '其中已接单', basis: 'submitted', subset: 'accepted' },
  { key: 'completed_count', label: '当月完成', basis: 'completed' },
  { key: 'carryover_completed_count', label: '其中跨月完成', basis: 'completed', subset: 'carryover' },
]
