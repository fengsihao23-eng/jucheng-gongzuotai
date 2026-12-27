// U15 · 岗位专家角色与 `/` 斜杠快捷指令共享状态：对接 GET /assistant/personas 及 POST/DELETE /assistant/personas/templates
import { ref } from 'vue'
import api from '@/api/client'

export const DEFAULT_PERSONAS = [
  {
    id: 'general_assistant',
    name: '综合助手',
    role: '通用办公',
    badge: '推荐',
    recommended: true,
    description: '查资料、审文件、汇总纪要与日常工作台办理。',
    thinking: 'medium',
    business_enabled: true,
    web_search: false,
    examples: ['帮我汇总今天待办与重点项目进展', '把这份会议纪要整理成行动清单'],
  },
  {
    id: 'exec_analyst',
    name: '经营分析专家',
    role: '经营决策',
    badge: '推荐',
    recommended: true,
    description: '聚焦业绩达成、回款率对比、经营趋势与高管简报。',
    thinking: 'high',
    business_enabled: true,
    web_search: false,
    examples: ['对比本月与上月签约及回款达成率并画图', '生成本周经营亮点与风险简报'],
  },
  {
    id: 'finance_advisor',
    name: '财务核算顾问',
    role: '财务合规',
    description: '专精项目利润核算、报销归集、流水核对与发票校验。',
    thinking: 'high',
    business_enabled: true,
    web_search: false,
    examples: ['核对本月各项目利润率并标注异常项', '检查这张发票金额与税率是否正确'],
  },
  {
    id: 'bid_specialist',
    name: '标书与方案专家',
    role: '招投标',
    badge: '推荐',
    recommended: true,
    description: '招标条款合规检查、评分点拆解与技术方案大纲起草。',
    thinking: 'high',
    business_enabled: true,
    web_search: false,
    examples: ['逐条检查这份招标文件的废标风险与评分项', '结合知识库起草智慧校园建设方案大纲'],
  },
  {
    id: 'project_pm',
    name: '项目交付经理',
    role: '项目交付',
    description: '里程碑跟踪、延期预警、项目周报与实施复盘。',
    thinking: 'medium',
    business_enabled: true,
    web_search: false,
    examples: ['汇总本周重点项目里程碑与延期风险', '起草项目阶段验收复盘报告'],
  },
  {
    id: 'market_consultant',
    name: '市场商机顾问',
    role: '市场开拓',
    description: '商机漏斗分析、重点客户跟进策略与竞品动态研判。',
    thinking: 'medium',
    business_enabled: true,
    web_search: true,
    examples: ['梳理本月高意向商机并给出跟进优先级', '联网调研智慧教育领域竞品近期动态'],
  },
  {
    id: 'tech_engineer',
    name: '技术工单专家',
    role: '技术支持',
    description: '现场运维排查、技术工单统计与海康设备巡检诊断。',
    thinking: 'medium',
    business_enabled: true,
    web_search: false,
    examples: ['汇总本周未闭环技术工单与高频故障类型', '分析设备离线告警原因并给排查清单'],
  },
  {
    id: 'cs_specialist',
    name: '客服质量专家',
    role: '客户服务',
    description: '校付通咨询总汇分析、客诉根因定位与话术优化。',
    thinking: 'medium',
    business_enabled: true,
    web_search: false,
    examples: ['统计本周校付通高频咨询问题与解决率', '起草一份得体的客户升级投诉回复话术'],
  },
  {
    id: 'hr_advisor',
    name: '人事制度顾问',
    role: '人力行政',
    description: '员工档案核对、考勤汇总分析与公司规章制度答疑。',
    thinking: 'medium',
    business_enabled: true,
    web_search: false,
    examples: ['核对上传的员工入职登记表并整理异常项', '根据公司制度解释年假与调休计算口径'],
  },
  {
    id: 'wiki_curator',
    name: '知识编撰专家',
    role: '知识沉淀',
    description: '提炼业务经验为结构化 Wiki 词条，梳理双向知识链接。',
    thinking: 'medium',
    business_enabled: true,
    web_search: false,
    examples: ['把这段项目经验整理成标准 Wiki 词条草稿', '检查知识库近期重复与过时内容'],
  },
]

export const DEFAULT_SLASH_TEMPLATES = [
  { id: 'sys-daily', trigger: '/晨报', title: '生成今日经营晨报', category: '经营', prompt: '请结合我有权限查看的经营、回款和重点项目数据，生成一份今日经营晨报，包含核心指标、异常提醒和今日优先事项。', business_enabled: true, builtin: true },
  { id: 'sys-weekly', trigger: '/周报', title: '汇总本周重点项目周报', category: '项目', prompt: '请汇总我参与及可见的重点项目本周进展、里程碑变化、存在风险和下周计划，输出结构化周报。', business_enabled: true, builtin: true },
  { id: 'sys-compare', trigger: '/对比', title: '环比同比指标对比并画图', category: '经营', prompt: '请对比本月与上月的核心业绩、回款和费用指标，给出变化原因分析并生成交互式对比图表。', business_enabled: true, builtin: true },
  { id: 'sys-invoice', trigger: '/核图', title: '核对发票/合同/报表截图', category: '财务', prompt: '请仔细识别我上传的图片内容，逐项核对金额、税率、日期和关键条款，标出可疑或异常之处。', business_enabled: false, builtin: true },
  { id: 'sys-bid', trigger: '/审标书', title: '标书合规与评分点检查', category: '标书', prompt: '请逐项审查这份招标/投标文档的资质门槛、废标风险项、评分细则和响应清单，按风险等级排序。', business_enabled: true, builtin: true },
  { id: 'sys-collection', trigger: '/查回款', title: '查询待回款与逾期清单', category: '财务', prompt: '请查询当前待回款和超期未回款项目清单，按金额从高到低排序，并给出催收建议。', business_enabled: true, builtin: true },
  { id: 'sys-minutes', trigger: '/纪要', title: '整理会议纪要与行动项', category: '通用', prompt: '请将以下讨论内容整理成结构化会议纪要，包含：核心结论、决策事项、待办清单（负责人/截止时间）和风险点。', business_enabled: false, builtin: true },
  { id: 'sys-wiki', trigger: '/沉淀wiki', title: '编译为知识图谱 Wiki 草稿', category: '知识', prompt: '请将本轮讨论沉淀为一篇结构化知识库 Wiki 词条草稿，包含摘要、正文、标签与 [[双向链接]]，等待我确认后再入库。', business_enabled: true, builtin: true },
  { id: 'sys-brief', trigger: '/简报', title: '生成可交互 HTML 汇报简报', category: '汇报', prompt: '请将核心数据和结论整理成一份美观的交互式 HTML 汇报简报（包含核心 KPI 卡片、趋势对比与结论建议），便于我直接全屏演示或打印 PDF。', business_enabled: true, builtin: true },
  { id: 'sys-risk', trigger: '/风险巡检', title: '执行项目与资金风险巡检', category: '风控', prompt: '请在我当前账号权限范围内执行一次风险巡检，列出延期项目、高额逾期回款和待处理工单，按紧急程度分级。', business_enabled: true, builtin: true },
]

const LOCAL_TPL_KEY = 'xj_custom_slash_templates_v1'

const personas = ref([...DEFAULT_PERSONAS])
const templates = ref([...DEFAULT_SLASH_TEMPLATES])
const loaded = ref(false)
const loading = ref(false)
const remoteTemplatesSupported = ref(true)

function readLocalTemplates() {
  try {
    const raw = JSON.parse(localStorage.getItem(LOCAL_TPL_KEY) || '[]')
    return Array.isArray(raw) ? raw : []
  } catch { return [] }
}
function writeLocalTemplates(list) {
  try { localStorage.setItem(LOCAL_TPL_KEY, JSON.stringify(list)) } catch { /* ignore */ }
}

function normalizePersona(p, idx) {
  return {
    id: String(p.id || p.persona_id || p.code || `persona-${idx}`),
    name: p.name || p.title || `专家 ${idx + 1}`,
    role: p.role || p.category || p.domain || '',
    badge: p.badge || (p.recommended ? '推荐' : ''),
    recommended: Boolean(p.recommended || p.is_recommended || p.badge === '推荐'),
    description: p.description || p.summary || p.intro || '',
    thinking: p.recommended_thinking || p.default_thinking || p.thinking || 'medium',
    business_enabled: p.business_enabled ?? p.default_business ?? true,
    web_search: p.web_search ?? p.default_web_search ?? false,
    examples: Array.isArray(p.examples || p.sample_prompts) ? (p.examples || p.sample_prompts) : [],
  }
}

const CATEGORY_LABELS = {
  daily: '日常',
  finance: '财务',
  report: '汇报',
  risk: '风控',
  tender: '招投标',
  admin: '行政',
  data: '数据',
  knowledge: '知识',
  ops: '巡检',
  service: '客服',
  hr: '人事',
  custom: '我的',
}

function normalizeTemplate(t, idx) {
  const rawTrigger = String(t.trigger || t.command || t.slash || t.shortcut || '').trim()
  const trigger = rawTrigger ? (rawTrigger.startsWith('/') ? rawTrigger : '/' + rawTrigger) : `/模板${idx + 1}`
  const isBuiltin = Boolean(t.builtin || t.is_builtin || t.is_system || t.scope === 'builtin' || String(t.id || '').startsWith('builtin:'))
  const rawCat = String(t.category_label || CATEGORY_LABELS[String(t.category || '').toLowerCase()] || t.category || '').trim()
  const category = rawCat || (isBuiltin ? '系统' : '我的')
  return {
    id: String(t.id ?? t.template_id ?? `tpl-${idx}`),
    trigger,
    title: t.title || t.name || trigger.slice(1),
    category,
    prompt: t.prompt || t.content || t.template || '',
    persona_id: t.persona_id || '',
    business_enabled: t.business_enabled !== undefined ? Boolean(t.business_enabled) : (t.category !== 'data'),
    web_search: Boolean(t.web_search),
    builtin: isBuiltin,
    deletable: t.deletable !== undefined ? Boolean(t.deletable) : !isBuiltin,
    localOnly: Boolean(t.localOnly),
  }
}

function mergeTemplates(remoteList) {
  if (Array.isArray(remoteList) && remoteList.length) {
    const map = new Map()
    for (let i = 0; i < remoteList.length; i++) {
      const norm = normalizeTemplate(remoteList[i], i)
      map.set(norm.trigger, norm)
    }
    return [...map.values()]
  }
  const map = new Map()
  for (const item of DEFAULT_SLASH_TEMPLATES) map.set(item.trigger, item)
  for (const item of readLocalTemplates()) {
    const norm = normalizeTemplate({ ...item, builtin: false, localOnly: true }, 0)
    map.set(norm.trigger, norm)
  }
  return [...map.values()]
}

export function useXiaojuPersonas() {
  async function fetchPersonas(force = false) {
    if (loading.value || (loaded.value && !force)) return
    loading.value = true
    try {
      const res = await api.get('/assistant/personas', null, { silent: true })
      const pList = Array.isArray(res) ? res : (res?.personas || res?.items || [])
      if (pList.length) {
        personas.value = pList.map(normalizePersona)
      }
      const tList = res?.slash_templates || res?.templates || res?.slash_commands || res?.prompt_templates || []
      templates.value = mergeTemplates(tList)
      remoteTemplatesSupported.value = true
      loaded.value = true
    } catch {
      personas.value = [...DEFAULT_PERSONAS]
      templates.value = mergeTemplates([])
      remoteTemplatesSupported.value = false
      loaded.value = true
    } finally {
      loading.value = false
    }
  }

  async function createTemplate(input) {
    const trigger = String(input.trigger || '').trim()
    const formattedTrigger = trigger.startsWith('/') ? trigger : '/' + trigger
    const payload = {
      command: formattedTrigger,
      title: String(input.title || formattedTrigger.slice(1)).trim(),
      category: String(input.category || '我的').trim(),
      prompt: String(input.prompt || '').trim(),
      scope: 'personal',
    }
    const created = await api.post('/assistant/personas/templates', payload, { silent: true })
    const norm = normalizeTemplate({ ...payload, ...(created || {}), business_enabled: Boolean(input.business_enabled), builtin: false }, templates.value.length)
    templates.value = [norm, ...templates.value.filter(t => t.id !== norm.id && t.trigger !== norm.trigger)]
    return { ok: true, remote: true, template: norm }
  }

  async function deleteTemplate(item) {
    if (!item || item.builtin || item.deletable === false) return false
    if (item.localOnly || String(item.id).startsWith('local-')) {
      const locals = readLocalTemplates().filter(t => t.id !== item.id && t.trigger !== item.trigger)
      writeLocalTemplates(locals)
      templates.value = templates.value.filter(t => t.id !== item.id)
      return true
    }
    await api.del(`/assistant/personas/templates/${encodeURIComponent(item.id)}`, null, { silent: true })
    templates.value = templates.value.filter(t => t.id !== item.id)
    return true
  }

  return {
    personas,
    templates,
    loaded,
    loading,
    remoteTemplatesSupported,
    fetchPersonas,
    createTemplate,
    deleteTemplate,
  }
}
