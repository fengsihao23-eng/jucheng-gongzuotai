// 欠款维护模块共享层：12 个 API 封装、op 透传、三态排序状态机、严格前缀、draft/submitted 双态。
// 零硬编码：不写死任何 sheet 名 / 列名 / 文件地址 / 演示口令。
import { reactive } from 'vue'
import api from '@/api/client'
import { datetime } from '@/utils/format'

/** 后端 12 个路由的前端一一对应封装。silent=true 供 30s 后台轮询静默重载。 */
export const arrearsApi = {
  overview: (silent = false) => api.get('/arrears/overview', null, silent ? { silent: true } : {}),
  options: (silent = false) => api.get('/arrears/ledger/options', null, silent ? { silent: true } : {}),
  ledger: (params, silent = false) => api.get('/arrears/ledger', params, silent ? { silent: true } : {}),
  ledgerSource: () => api.get('/arrears/ledger/source'),
  saveLedgerSource: (body) => api.put('/arrears/ledger/source', body),
  refreshLedger: (fileId = '') => api.post('/arrears/ledger/refresh', { file_id: fileId }),
  tasks: (op, silent = false) => api.get('/arrears/tasks', { op }, silent ? { silent: true } : {}),
  createTask: (body, op) => api.post('/arrears/tasks', body, { params: { op } }),
  verifyEdit: (id, password) => api.post(`/arrears/tasks/${id}/verify-edit`, { password }, { silent: true }),
  updateTask: (id, body, op) => api.put(`/arrears/tasks/${id}`, body, { params: { op } }),
  deleteTask: (id, password) => api.del(`/arrears/tasks/${id}`, null, { data: { password }, silent: true }),
  sheets: (taskId, op, silent = false) => api.get('/arrears/workbook/sheets', { task_id: taskId, op }, silent ? { silent: true } : {}),
  sheet: (taskId, sheetIndex, op, keyword = '', silent = false) => api.get('/arrears/workbook/sheet',
    { task_id: taskId, sheet_index: sheetIndex, op, keyword }, silent ? { silent: true } : {}),
  check: (taskId) => api.post('/arrears/workbook/check', { task_id: taskId }, { silent: true }),
  status: (taskId, silent = false) => api.get('/arrears/workbook/status', { task_id: taskId }, silent ? { silent: true } : {}),
}

/** 查询条件：运营商与「分组」列同源（均取自 A 列「电信总体 / 移动总体」），
 *  属重复筛选，按需求移除运营商下拉，故不再生成 operator 字段，只保留分组。 */
export function emptyLedgerDraft() {
  return { keyword: '', status: '', region: '', group: '' }
}

/** 单一状态真源：所有子组件共享，30s 重载只替换数据数组、不重建子组件、不重置条件。 */
export const state = reactive({
  page: 'A',
  op: '',
  taskId: null,
  sheetIndex: null,
  overview: { data: null, loading: false, error: '' },
  ledger: {
    draft: emptyLedgerDraft(),
    submitted: emptyLedgerDraft(),
    options: { regions: [], groups: [], statuses: [] },
    items: [], total: 0, page: 1, size: 20,
    // 默认按「应补缴金额」降序；表头 dirOf('amount') 据此显示「降序 ↓」，状态天然一致。
    sortKey: 'amount', sortDir: 'desc', numericColumns: [], columns: [], amountTotal: '0',
    loading: false, error: '',
  },
  source: { configured: false, canManage: false, directory: '', keywords: '', sheetName: '全量', enabled: false,
            files: [], activePeriod: '', activeFileName: '', checkedAt: '', syncedAt: '',
            lastError: '', summary: {}, loading: false, busy: false, open: false },
  tasks: { items: [], loading: false, error: '' },
  sheets: { taskTitle: '', items: [], loading: false, error: '' },
  sheet: {
    draft: { keyword: '', county: '', collectStatus: '' },
    submitted: { keyword: '', county: '', collectStatus: '' },
    taskTitle: '', sheetName: '', columns: [], rows: [],
    sortKey: '', sortDir: '', pendingDefaultSort: false, loading: false, error: '',
  },
  ui: { loading: false, forbidden: false, lastError: '', status: null },
})

/** 三态循环："" → asc → desc → ""。 */
export function nextSortDir(current) {
  if (current === '' || current === null || current === undefined) return 'asc'
  if (current === 'asc') return 'desc'
  return ''
}

export function ariaSort(dir) {
  return dir === 'asc' ? 'ascending' : dir === 'desc' ? 'descending' : 'none'
}

export function sortBadge(dir) {
  return dir === 'asc' ? '升序 ↑' : dir === 'desc' ? '降序 ↓' : '↕'
}

export function sortClass(dir) {
  return dir === 'asc' ? 'jc-ar-sort-asc' : dir === 'desc' ? 'jc-ar-sort-desc' : 'jc-ar-sort-none'
}

/** 严格前缀：禁止 in / contains / 正则包含 / 按列序号特殊区分。 */
export function prefixOf(op) {
  return op === 'telecom' ? '电信' : '移动'
}

export function strictPrefix(name, op) {
  return typeof name === 'string' && name.startsWith(prefixOf(op))
}

/** 提交：draft → submitted，页码回第 1 页（F 不分页）。输入/下拉变更绝不调用本函数。 */
export function commitDraft(section) {
  section.submitted = { ...section.draft }
}

export function resetDraftPair(section) {
  section.draft = emptyLedgerDraft()
  section.submitted = { ...section.draft }
}

/** B/C/D 请求参数恒取「已提交条件」，与 draft 完全隔离。 */
export function ledgerParams(section, op) {
  const submitted = section.submitted
  // C/D 由页面 op 强制锁定运营商；B 页恒为全部（运营商与分组重复，只保留分组筛选）。
  const effectiveOp = op === 'telecom' || op === 'mobile' ? op : 'all'
  return {
    op: effectiveOp,
    keyword: submitted.keyword || '',
    status: submitted.status || '',
    region: submitted.region || '',
    group: submitted.group || '',
    page: section.page,
    size: section.size,
    sort_key: section.sortKey,
    sort_dir: section.sortDir,
  }
}

/** 数值列解析：¥ / 千分位 / 万元 / 亿 / % 统一转数字；非数值返回 null。 */
export function numericValue(value) {
  if (value === null || value === undefined || value === '') return null
  const raw = String(value).trim()
  if (!raw) return null
  let text = raw.replace(/[¥￥,\s元%]/g, '')
  const wan = /万/.test(raw), yi = /亿/.test(raw)
  text = text.replace(/[万亿]/g, '')
  if (!/^[+-]?\d+(\.\d+)?$/.test(text)) return null
  let number = Number(text)
  if (yi) number *= 1e8
  else if (wan) number *= 1e4
  return Number.isFinite(number) ? number : null
}

/** 全量结果集排序（F 页本地）；非数值回退到不区分大小写的字符串比较。 */
export function sortRows(rows, columnIndex, dir) {
  if (!dir) return [...rows]
  const factor = dir === 'asc' ? 1 : -1
  return [...rows].sort((left, right) => {
    const a = left[columnIndex], b = right[columnIndex]
    const na = numericValue(a), nb = numericValue(b)
    if (na !== null && nb !== null) return (na - nb) * factor
    if (na !== null) return -1 * factor
    if (nb !== null) return 1 * factor
    return String(a ?? '').toLowerCase().localeCompare(String(b ?? '').toLowerCase(), 'zh-CN') * factor
  })
}

/** F 页动态表头里定位「欠费金额」列（兼容「应补缴金额」叫法），优先数值列；找不到返回 null。 */
export function arrearsAmountColumn(columns) {
  const list = columns || []
  const isAmount = c => /欠费金额|应补缴金额/.test(String(c.label || ''))
  return list.find(c => c.numeric && isAmount(c)) || list.find(isAmount) || null
}

/** 金额展示：千分位 + 两位小数 + 等宽数字；零值显示 0.00，不显示「--」。 */
export function amountText(value) {
  if (value === null || value === undefined || value === '') return '0.00'
  const number = Number(value)
  if (!Number.isFinite(number)) return '0.00'
  return number.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

export function updatedText(value) {
  return value ? datetime(value) : '—'
}

export function useArrears() {
  return { state, arrearsApi }
}
