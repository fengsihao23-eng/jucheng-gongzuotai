"""按当前筛选与数据授权导出车辆月报，字符串不作为公式。"""
from io import BytesIO
from datetime import date
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from app.services.vehicle_service import KINDS

COLUMNS = [("expense_total","总费用（元）"), ("approved_amount","已批费用"), ("manual_amount","实录计费"),
           ("fuel_count","加油次数"), ("fuel_liters","实加升数"), ("fuel_amount","燃油费用"),
           ("repair_amount","维修费用"), ("service_amount","保养费用"), ("other_amount","其他车辆费用"),
           ("pending_amount","待批费用"), ("use_count","用车申请"), ("approved_uses","已批用车"),
           ("requested_km","申请里程"), ("approved_km","已批申请里程"), ("fuel_requests","加油申请"),
           ("unmatched","待关联审批")]


def workbook(data, vehicle_id=None):
    book = Workbook()
    book.remove(book.active)

    def sheet(title, fields, items):
        ws = book.create_sheet(title)
        ws.freeze_panes = "B2"
        ws.append([label for _,label in fields])
        for cell in ws[1]:
            cell.font = Font(bold=True,color="FFFFFF")
            cell.fill = PatternFill("solid",fgColor="203973")
            cell.alignment = Alignment(vertical="center")
        ws.row_dimensions[1].height = 26
        for i, row in enumerate(items, 2):
            for j, (key, _) in enumerate(fields, 1):
                value = row.get(key)
                cell = ws.cell(i, j, ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value)
                if isinstance(value,str):
                    cell.data_type = "s"
                elif isinstance(value,date):
                    cell.number_format = "yyyy-mm-dd"
                elif isinstance(value,Decimal):
                    cell.number_format = "#,##0.00#"
        for col,(key,label) in enumerate(fields,1):
            ws.column_dimensions[get_column_letter(col)].width = 44 if key in {"note","message"} else max(17,len(label)*2+4)
        ws.auto_filter.ref = ws.dimensions

    sheet("统计汇总",[("start","起始日期"),("end","截止日期"),*COLUMNS],
          [dict(start=data["start"], end=data["end"], **data["totals"])])
    sheet("分月统计",[("month","月份"),*COLUMNS],data["monthly"])
    sheet("分车统计",[("plate","车牌"),*COLUMNS],data["by_vehicle"])
    sheet("车辆档案",[("plate","车牌"),("model","车型"),("keeper_name","责任人"),("dept_name","部门"),
          ("odometer","仪表读数（公里）"),("insurance_due","保险到期"),("inspection_due","下次年检"),
          ("service_due","下次保养"),("next_service_km","下次保养里程"),("state","状态"),("note","备注")],
          [dict(v,state="使用中" if v["active"] else "已停用") for v in data["vehicles"] if not vehicle_id or v["id"]==vehicle_id])
    sheet("当前提醒",[("plate","车牌"),("label","项目"),("message","提示")],data["alerts"])
    sheet("加油与费用明细",[("occurred_on","日期"),("plate","车牌"),("type","类型"),("category","类别"),
          ("odometer","仪表读数"),("liters","加油量（升）"),("fuel_type","油品"),("station","加油站"),
          ("amount","实录金额"),("count","计费方式"),("source_sp_no","对应审批单号"),("operator","登记人"),("note","备注")],
          [dict(e,type=KINDS[e["kind"]],count="实录" if e["counted"] else "审批计费或失效") for e in data["events"]])
    sheet("车辆审批",[("sp_no","审批单号"),("template","审批流程"),("category","类别"),("status_name","审批状态"),
          ("vehicle_plate","关联车辆"),("plate","原始车牌标识"),("occurred_on","统计日期"),("amount","申请金额"),
          ("applicant_name","申请人"),("operator","使用人"),("start_on","用车开始"),("end_on","用车结束"),
          ("destination","目的地"),("distance_km","申请里程"),("note","事由")],data["approvals"])
    buf=BytesIO()
    book.save(buf)
    return buf.getvalue()
