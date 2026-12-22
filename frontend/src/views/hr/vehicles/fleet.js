import { money } from '@/utils/format'

export const kinds = { fuel: '加油', mileage: '里程', service: '保养', repair: '维修', other: '其他费用' }
export const approvalKinds = { use: '用车申请', fuel: '加油审批', expense: '费用审批' }
export const fuelApproval = a => a.kind === 'fuel' || (a.kind === 'expense' && /加油|燃油|油费/.test(a.category))
export const approved = item => Number(item.status) === 2
export const unmatched = item => item.match !== 'shared' && (!item.vehicle_id || item.match === 'unmatched')
export const missing = value => value == null || value === ''
export const count = value => missing(value) ? '—' : Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 3 })
export const km = value => missing(value) ? '未填写' : count(value) + ' 公里'
export const approvalLabel = item => [item.occurred_on, item.category || approvalKinds[item.kind], item.applicant_name, money(item.amount), item.sp_no].filter(Boolean).join(' · ')
export const noticeTone = item => item.state === 'overdue' ? 'down' : 'warn'
export const alertText = item => {
  if (item.remaining == null) return item.message
  const n = Number(item.remaining), unit = item.unit || (item.kind === 'service_km' ? '公里' : '天')
  if (n === 0) return unit === '天' ? '今天到期' : '已到保养里程'
  return (n < 0 ? (unit === '天' ? '逾期 ' : '超过 ') : '还剩 ') + count(Math.abs(n)) + ' ' + unit
}
export function eventRequestId() {
  return [...crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, '0')).join('')
}
