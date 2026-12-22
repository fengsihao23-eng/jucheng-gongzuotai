export const rosterFields = [
  ['name', '姓名'], ['userid', '企微 ID'], ['employee_no', '工号'], ['hire_date', '入职日期'],
  ['probation_end_date', '试用期截止日期'], ['contract_start_date', '合同开始日期'], ['contract_end_date', '合同结束日期'],
  ['gender', '性别'], ['education', '学历'], ['employ_type', '用工类型'], ['annual_leave_days', '年假天数'],
  ['leave_date', '离职日期'], ['leave_reason', '离职原因'],
]

// 只接受档案中的业务字段，账号、部门、状态和权限不在可提交字段中。
export function rosterInput(item = {}) {
  return Object.fromEntries(rosterFields.map(([key]) => [key, String(item[key] ?? '')]))
}
export const canRoster = auth => auth.hasSection('hr', 'employees') && auth.can('hr:write')
export const rosterPrompt = '请把我提供的员工登记资料整理为人事档案，先列出新增、更新和需补充的内容，等我确认后再写入。'
