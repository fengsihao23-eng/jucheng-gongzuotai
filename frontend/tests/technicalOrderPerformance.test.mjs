import assert from 'node:assert/strict'
import test from 'node:test'
import { formatWorkOrderRate, workOrderPerformance } from '../src/views/technicalOrderPerformance.js'

test('按月度汇总显示的比例计算用户示例', () => {
  const result = workOrderPerformance({ response_rate: 15 / 22, completion_rate: 17 / 22, average_rate: 22 / 39.8 })
  assert.deepEqual(result.breakdown.map(({ rate }) => rate), ['68.2%', '77.3%', '55.3%'])
  assert.deepEqual(result.breakdown.map(({ points }) => points), ['3.41', '42.51', '22.12'])
  assert.equal(result.total, '68.04')
})

test('处理量按 150% 封顶计分', () => {
  const row = { response_rate: 1, completion_rate: 1, average_rate: 77 / 39.8 }
  const result = workOrderPerformance(row)
  assert.equal(formatWorkOrderRate(row.average_rate), '193.5%')
  assert.equal(result.breakdown[2].rate, '150%')
  assert.equal(result.breakdown[2].points, '60.00')
  assert.equal(result.total, '120.00')
})

test('可区分有效的零分与缺少统计分母', () => {
  const row = { response_rate: 0, completion_rate: 0, average_rate: 0 }
  assert.equal(workOrderPerformance(row).total, '0.00')
  for (const key of Object.keys(row)) {
    assert.equal(workOrderPerformance({ ...row, [key]: null }), null)
  }
})
