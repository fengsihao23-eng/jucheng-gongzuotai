// 展示和编辑权限来自本次服务端回执。缺少授权标志时不能据清洗结果推断写权限。
export const smartPlan = item => Boolean(item?.agent_plan?.auto_import || item?.suggestion?.auto_import)
export const personalSource = item => item?.channel === 'wecom' && smartPlan(item)
export const isOwner = (item, owner) => !!owner && item?.uploader_id === owner
export const correctionStep = item => item?.agent_plan?.steps?.find(step =>
  step.kind === 'ledger' && step.can_import === true && step.state !== 'executed' && step.editable_fields?.length)
export const canRevise = (item, owner) => !!(
  isOwner(item, owner) && !item.sensitive && item.status === 'pending' &&
  ['draft', 'attention'].includes(item.agent_plan?.state) && item.agent_plan?.auto_import?.can_revise === true &&
  item.actions?.includes('revise_agent') && correctionStep(item))
export function needsAction(item, owner) {
  if (!item || item.sensitive || !['draft', 'attention'].includes(item.agent_plan?.state)) return false
  if (smartPlan(item) && (!isOwner(item, owner) || item.status !== 'pending')) return false
  return canRevise(item, owner) || (item.actions?.includes('confirm_agent') && item.agent_plan.auto_import?.can_confirm !== false)
}
export const actionLabel = item => item?.agent_plan?.auto_import?.can_revise && !item.agent_plan.auto_import.can_confirm
  ? '补充资料' : '核对清单'
export function importResult(item) {
  if (!item || item.sensitive || !smartPlan(item)) return ''
  const plan = item.agent_plan, auto = plan?.auto_import
  if (item.status === 'processing') return '正在清洗和校验，请稍候。'
  if (plan?.state === 'completed' || auto?.state === 'completed') {
    if (auto?.destination === 'knowledge') return auto.will_publish ? '已保存到个人知识库' : '已提交分类审核'
    if (Number.isInteger(auto?.imported)) {
      return (auto.automatic ? '已自动写入 ' : '已写入 ') + auto.imported + ' 条' +
        (plan.steps?.[0]?.title ? ' · ' + plan.steps[0].title : '')
    }
  }
  return auto?.reason || item.note || item.next_step || plan?.summary || ''
}
