"""Preview or activate the verified operations receipt originals."""
import argparse
import json

from app.core.db import SessionLocal
from app.core.response import BizError, bad_request, conflict
from app.services import operations_daily_income as income


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discover", action="store_true", help="locate the two verified originals")
    parser.add_argument("--activate", metavar="BANK_VERSION:QR_VERSION", help="apply the exact previewed revisions")
    args = parser.parse_args()
    with SessionLocal() as db:
        try:
            if args.activate:
                income.lock(db)
            existing = income.config(db)
            source = income.discover(db) if args.discover else existing
            if not source:
                raise bad_request("请先用 --discover 核对两份企微原表")
            if existing:
                identity = ("reader_id", "binding_id", "documents")
                if any(existing[key] != source[key] for key in identity):
                    raise conflict("已绑定原表或读取账号不同，请先核对现有配置")
                source = existing
            versions, rows, report = income.preview(db, source, force=True)
            version = ":".join(versions[key] for key in ("bank", "qr"))
            print(json.dumps({"version": version, **report}, ensure_ascii=False, indent=2))
            if args.activate:
                if args.activate != version:
                    raise conflict("原表版本已变，请以本次试读版本重新确认")
                if not existing and not rows:
                    raise conflict("两份原表没有可归属的收款记录")
                print(f"新增 {income.apply(db, source, versions, rows, report)} 笔日收入，企微原表同步已启用")
        except BizError as exc:
            parser.exit(1, f"{exc.message}\n")


if __name__ == "__main__":
    main()
