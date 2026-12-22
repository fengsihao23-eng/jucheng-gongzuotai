"""Read-only reconciliation, or activate a reviewed version of one original WeCom ledger."""
import argparse
import json
from pathlib import Path

from sqlalchemy import or_, select, text

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.response import BizError, bad_request, conflict, forbidden
from app.models import FinLedgerOnlineSource, SysUser
from app.services import finance_ledger_fields as fields, finance_ledger_online as online, finance_ledger_sync as sync
from app.services import wecom_cli_service as cli, wecom_sync_reader as reader


def configure(db, args):
    target = reader.location(url=args.url)
    if target["kind"] != "sheet" or target.get("disk"):
        raise bad_request("请提供原企业微信在线表格链接")
    filename = args.legacy_filename.strip()
    title = args.title.strip()
    if not filename or Path(filename).name != filename or len(filename) > 255 or not title or len(title) > 200:
        raise bad_request("请依照导入记录填写原文件名及资料名称")
    first_period = fields.parse_month(args.first_period)
    if not args.tab and args.kind not in online.TAB_PATTERNS:
        raise bad_request("请指定与原文件一致的子表名")
    owner = db.scalar(select(SysUser).where(SysUser.wecom_userid == settings.wecom_sync_reader_userid,
                                          SysUser.status == 1, SysUser.is_deleted.is_(False)))
    if not owner:
        raise forbidden("未配置可用的企微读取账号")
    binding_id = cli._owned(owner.id)["binding_id"]
    config = {"first_period": first_period, "tabs": sorted(set(args.tab))}
    docid = target["docid"]
    existing = db.scalars(select(FinLedgerOnlineSource).where(FinLedgerOnlineSource.kind == args.kind,
        or_(FinLedgerOnlineSource.docid == docid, FinLedgerOnlineSource.legacy_filename == filename))).all()
    if existing:
        if len(existing) != 1 or (existing[0].docid, existing[0].legacy_filename, existing[0].config) != (docid, filename, config):
            raise conflict("此类台账已经绑定过同名原文件或同一企微文档，请核对已有配置")
        source = existing[0]
        if source.reader_id != owner.id or source.binding_id != binding_id:
            raise conflict("同步使用的企微绑定已变化，请核对固定读取账号")
    else:
        source = FinLedgerOnlineSource(kind=args.kind, docid=docid, title=title, legacy_filename=filename, config=config,
                                      reader_id=owner.id, binding_id=binding_id, enabled=False)
    version, tabs = online.read(db, source, force=True)
    if not args.activate:
        _, summary = sync.prepare(db, source, tabs)
        return {"revision": version, "title": source.title, **summary}
    if version != args.activate:
        raise conflict("企微原表在核对后有更新，请重新试读新版本")
    if source.id is None:
        db.add(source)
        db.flush()
    else:
        db.refresh(source, with_for_update=True)
        if source.source_version == version and source.enabled:
            return {"revision": version, "title": source.title, "enabled": True, **sync.public_summary(source)}
    summary = sync.publish(db, source, version, tabs, first=source.source_version is None)
    source.enabled = True
    db.commit()
    return {"revision": version, "title": source.title, "enabled": True, **summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=fields.ACTIVE_KINDS, required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--legacy-filename", required=True)
    parser.add_argument("--first-period", required=True, help="Period YYYY-MM to start reading tabs from")
    parser.add_argument("--tab", action="append", default=[], help="Exact tab name. Repeat to limit the workbook to named tabs")
    parser.add_argument("--activate", metavar="REVISION", help="Apply the previewed WeCom version and enable automatic sync")
    args = parser.parse_args()
    try:
        with SessionLocal() as db:
            if not args.activate and db.bind.dialect.name == "postgresql":
                db.execute(text("SET TRANSACTION READ ONLY"))
            result = configure(db, args)
    except (BizError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
