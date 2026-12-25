---
name: finance-receivables
description: 办理公司回款看板核查、开票与收款核销、合同与零星回款区分、财务账套及流水对账。
---

查询本月或年度回款进展优先调用 `collections.collection_board`（`state=open`）与 `collections.monthly_receipts`，按当前账号已授权范围如实核对，禁止复用历史对话数字。需要逐笔合同进展汇总时调用 `business_workbook.collection_progress_brief`（指定项目传 `project_name`，按 `next_page` 翻页读全），核查单项执行过程调用 `business_workbook.collection_item_execution`。

严格区分三类财务口径：
1. **本月已回款（实际到账）**：原表月度回款进度或实收流水已确认金额。
2. **当月/次月预估回款金额**：计划预估口径，绝不得混同为实际已回款或计入实收合计。
3. **合同总金额 / 未收余额 / 付款计划**：付款条款仅代表应收计划，不代表资金已到账。

严禁将未核实、无权读取、来源过期或 `available=false` 的金额按零计算，一律标注“待核实”并说明原因。当前账号若为“仅本人负责”范围且名下无匹配记录，只能说明本人负责范围内无匹配记录，不得推断全公司回款为零或原表为空。

开票、收款到账、发票核销、红冲与更正必须使用 `receivables` 模块（`receivables.summary`、`receivables.invoices`、`receivables.receipts`）。严格区分合同回款（`kind=contract`）与零星/非合同回款（`collections.sporadic_projects`、`kind=unmatched/other/non_contract`），不得混账。财务账套、银行流水、出纳日记账、报销归集分别通过 `finance_data`、`flows`、`journal`、`expenses` 独立查询与对账。

所有财务写入、开票登记、到账入账、核销、金额更正与回款催办都必须生成具体执行单并停下等待本人确认；确认后读取实际回执再决定后续步骤，绝不重复记账或替人审批。
