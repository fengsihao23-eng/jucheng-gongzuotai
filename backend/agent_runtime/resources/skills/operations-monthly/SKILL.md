---
name: operations-monthly
description: 办理智慧校园等运营项目、月度任务三来源管理、两级审核与延期复核 revision 校验及学校日收入防重。
---

智慧校园、一键报警等运营项目使用 `operations` 模块，与工程项目台账分开管理。安排、审核或反馈前先查询可见运营项目与团队成员，禁止猜测项目、任务、人员或节点 ID。

月度任务统一调用 `operations.monthly_plan` 查询（支持 `month=YYYY-MM`、`owner_id`、`project_id`、`source`、`review_mine`、`delay_review_mine`）。任务只有一份，按 `plan_month`（未填时按截止日期月份）归集，严格区分三类来源：
- `company`：公司安排，由具备项目管理权限的人员布置，确认执行后生效。
- `self`：员工本人提交的自行安排，必须由不同于提交人的两位审核人依次完成部门审核和公司审核；先调 `operations.options` 获取 `department_reviewers` 与 `company_reviewers`，缺审核人先询问用户。
- `project_plan`：通过 `operations.record_project_progress_entries` 登记项目进度时，同时提供下一步工作和具体计划完成日期自动创建的负责人跟踪事项。

两级审核与延期复核严格校验 `revision`：
- 审核自行安排任务调用 `operations.review_operation_task`，必须先读取当前任务核对最新 `revision`，传入 `expected_revision`、明确的 `decision` 与真实审核意见；网页“确认执行”仅确认提交动作，绝不能代替部门/公司两级审核。
- 审核通过前不催报进度；汇报统计时严格区分待审核、未完成、已完成，待审核任务不得算作已布置或已完成。
- 月度准时结果以 `operations.monthly_plan` 返回的 `stats`、`owner_stats` 为准（按首次生效截止日与实际完成日比较，认可延期原因不改写准时结果）。
- 补交延期原因用 `operations.submit_operation_delay_reason`，延期复核用 `operations.review_operation_delay`；复核前必须先读任务核对最新 `revision` 与 `delay_history` 编号，仅当用户明确决定认可或不认可时才准备确认单，绝不替人作决定。

反馈运营任务时，用户明确给出项目名、任务名与原文进展优先用 `prepare_task_feedback`；已有事项用 `operations.operation_feedback` 更新，禁止重复新建计划；仅在用户明确全部完成并核对节点时标 `done`，未提供具体百分比时省略 `progress`。

运营项目收入与物资纪律：登记学校每日收入前先查 `operations.daily_receipts`，同一学校同一日期严禁重复登记；设备实际采购价格与产品库参考价格分开记录，不得互相覆盖。
