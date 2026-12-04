"""本地「一键报警」演示项目种子：让欠款维护标签页开箱可用。

用法（在 backend 目录）：

    .venv/Scripts/python.exe -m scripts.seed_alarm_demo

做三件事，全部幂等：

1. 补齐欠费台账演示数据（复用 ``scripts.seed_arrears.seed``，已有则跳过）。
2. 创建名为「一键报警」的运营项目，并写入告警类功能预设（含 ``arrears``），
   同时把全部在职账号加入项目，保证任意演示账号登录都能看到该项目。
3. 若催收任务绑定的共享表格没有子表，则写入两份演示子表（电信 / 移动），
   让「催收进度 → 表格」链路可点开查看。

不改动任何既有业务代码与表结构。
"""
from __future__ import annotations

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.timeutil import now
from app.models import (ArrearsTask, ContractWorkbook, OpsMember, OpsProject,
                        OpsProjectFeatures, SysUser)
from app.services import operations_scope
from scripts import seed_arrears

PROJECT_NAME = "一键报警"
ENABLED = [
    "tasks", "team", "competitors", "progress", "reports", "outreach", "products",
    "warehouse", "device_maintenance", "arrears", "collection_maintenance",
    "customers", "scrap", "user_list", "settings",
]


def _demo_sheets() -> list[dict]:
    """两份企微子表快照，字段刻意与页面表头一一对应，便于直接观察列/数值渲染。"""
    telecom_header = ["县区", "学校", "账期", "欠费金额(元)", "欠费天数", "催收状态", "负责人"]
    telecom_rows = [
        ["广州", "广州第一中学", "2025-03", 128600, 540, "催收中", "张振华"],
        ["深圳", "深圳实验中学", "2025-06", 96500, 450, "已承诺", "李明远"],
        ["东莞", "东莞职业技术学院", "2025-09", 74320, 360, "逾期", "王婷"],
        ["佛山", "佛山附属小学", "2025-11", 51800, 300, "催收中", "陈静"],
        ["惠州", "惠州外国语学校", "2026-01", 43200, 240, "已补缴", "赵丽"],
        ["中山", "中山第二中学", "2026-03", 31600, 180, "催收中", "孙燕"],
        ["广州", "广州示范性高中", "2026-05", 27800, 120, "逾期", "周敏"],
        ["深圳", "深圳南山实验学校", "2026-07", 18900, 60, "已承诺", "吴骏"],
    ]
    mobile_header = ["县区", "学校", "账期", "欠费金额(元)", "欠费天数", "追回情况", "负责人"]
    mobile_rows = [
        ["广州", "广州天河中学", "2025-04", 85600, 510, "已跟进", "郑宇"],
        ["深圳", "深圳宝安中学", "2025-08", 62300, 390, "待上访", "何洋"],
        ["东莞", "东莞松山湖学校", "2025-12", 47900, 270, "已承诺", "罗倩"],
        ["佛山", "佛山南海中学", "2026-02", 36500, 210, "已跟进", "梁伟"],
        ["惠州", "惠州实验学校", "2026-04", 25400, 150, "待上访", "宋佳"],
        ["中山", "中山纪念中学", "2026-06", 16700, 90, "已补缴", "谢凯"],
    ]

    def cells(values: list) -> list[dict]:
        return [{"value": value} for value in values]

    telecom = [{"row": 1, "cells": cells(telecom_header)}]
    telecom += [{"row": i + 2, "cells": cells(row)} for i, row in enumerate(telecom_rows)]
    mobile = [{"row": 1, "cells": cells(mobile_header)}]
    mobile += [{"row": i + 2, "cells": cells(row)} for i, row in enumerate(mobile_rows)]
    return [
        {"id": "demo-tel-1", "name": "电信一次电话沟通情况总汇", "range": "A1:G9", "merges": [], "rows": telecom},
        {"id": "demo-mob-1", "name": "移动催收明细", "range": "A1:G7", "merges": [], "rows": mobile},
    ]


def _ensure_project(db) -> OpsProject:
    project = db.scalar(select(OpsProject).where(OpsProject.name == PROJECT_NAME,
                                                OpsProject.status != "deleted"))
    if project is None:
        admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
        project = OpsProject(
            name=PROJECT_NAME, category="综合智慧安防", owner_id=admin.id,
            objective="演示项目：验证一键报警项目的欠款维护标签页功能。",
            status="active", is_key=True,
        )
        db.add(project)
        db.flush()
    return project


def _ensure_features(db, project: OpsProject) -> None:
    row = db.get(OpsProjectFeatures, project.id)
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    sections = [key for key in operations_scope.SECTIONS if key in set(ENABLED)]
    if row is None:
        db.add(OpsProjectFeatures(project_id=project.id, sections=sections, revision=1,
                                  updated_by=admin.id, legacy_campus_income=False))
        db.flush()
    elif "arrears" not in row.sections:
        row.sections = sections
        row.revision += 1
        row.updated_by = admin.id


def _ensure_members(db, project: OpsProject) -> None:
    """全部在职账号加入项目，任意演示账号登录都能看到「一键报警」。"""
    existing = {m.user_id for m in db.scalars(select(OpsMember).where(OpsMember.project_id == project.id))}
    users = db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.is_deleted.is_(False))).all()
    for user in users:
        if user.id == project.owner_id or user.id in existing:
            continue
        db.add(OpsMember(project_id=project.id, user_id=user.id, role="member"))
    db.flush()


def _ensure_sheets(db) -> None:
    task = db.scalar(select(ArrearsTask).where(ArrearsTask.is_deleted.is_(False)).order_by(ArrearsTask.id))
    if task is None:
        return
    wb = db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == task.source_key))
    if wb is None:
        return
    if wb.sheets:
        return
    wb.sheets = _demo_sheets()
    wb.revision = "demo-alarm-20261203"
    wb.config = {**(wb.config or {}), "enabled": True}
    wb.checked_at = wb.synced_at = now()
    wb.last_error = None


def main() -> None:
    db = SessionLocal()
    try:
        seed_arrears.seed(db)
        project = _ensure_project(db)
        _ensure_features(db, project)
        _ensure_members(db, project)
        _ensure_sheets(db)
        db.commit()
        print(f"一键报警演示数据就绪：project_id={project.id}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
