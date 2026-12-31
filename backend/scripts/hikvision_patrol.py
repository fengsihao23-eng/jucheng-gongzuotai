"""Production-only collector interface, invoked inside the workbench API container."""
import argparse
import json
import sys
from datetime import timedelta

from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.core.timeutil import utcnow
from app.models import HikvisionFeed, HikvisionIncident
from app.services import hikvision_monitor as monitor, hikvision_school_scope as school_scope, notify_service

ARCHIVE_LABELS = {"监控点": "camera", "编码设备": "encoder", "在线未录制": "unrecorded", "未录制": "unrecorded"}


def load_archive(db, payload):
    monitor._lock(db)
    scope = school_scope.current(db)
    if scope is None:
        raise ValueError("Load the school workbook before importing patrol history")
    if db.scalar(select(func.count()).select_from(HikvisionFeed)):
        raise ValueError("The workbench already contains patrol data")
    feeds = {}
    for row in payload["feeds"]:
        kind = ARCHIVE_LABELS[row["kind"]]
        feeds[kind] = HikvisionFeed(
            kind=kind, attempted_at=monitor.clean_time(row["attempted_at"]),
            succeeded_at=monitor.clean_time(row["succeeded_at"]), total=row["asset_count"],
            offline=row["offline_count"], unknown=row["unknown_count"], error=row["error"],
            source="archive", records=[],
        )
    feeds["unrecorded"].records = [{
        "asset_code": row["asset_code"], "name": row["name"], "region": row["region"], "ip": row["ip"],
        "platform_at": stamp.isoformat() if (stamp := monitor.clean_time(row["collected_at"])) else None,
    } for row in payload["unrecorded"]]
    if len(feeds["unrecorded"].records) != feeds["unrecorded"].total:
        raise ValueError("Archived recording count does not match its data")
    feeds["unrecorded"].records = [row for row in feeds["unrecorded"].records if school_scope.allows(
        scope.identities, "unrecorded", row["asset_code"], row["name"], row["region"], row["ip"],
    )]
    db.add_all(feeds.values())
    retained = 0
    for row in sorted(payload["incidents"], key=lambda item: item["id"]):
        kind = ARCHIVE_LABELS[row["kind"]]
        if not school_scope.allows(scope.identities, kind, row["asset_code"], row["name"], row["region"], row["ip"]):
            continue
        db.add(HikvisionIncident(
            kind=kind, asset_code=row["asset_code"], name=row["name"], region=row["region"], in_scope=True,
            ip=row["ip"], initial=bool(row["initial"]), found_at=monitor.clean_time(row["found_at"]),
            last_offline_at=monitor.clean_time(row["last_offline_at"]), platform_at=monitor.clean_time(row["collected_at"]),
            recovered_at=monitor.clean_time(row["recovered_at"]),
        ))
        retained += 1
    db.flush()
    monitor.reconcile_school_scope(db, scope.identities)
    return retained, feeds["unrecorded"].total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("collect", "import-archive", "status", "import-school-scope", "refresh-school-scope", "supplement"))
    args = parser.parse_args()
    with SessionLocal() as db:
        if args.command == "supplement":
            data = json.load(sys.stdin)
            stamp = monitor.clean_time(data["captured_at"])
            if not stamp or stamp > utcnow() + timedelta(minutes=5):
                raise ValueError("Invalid platform snapshot time")
            updated = monitor.supplement_platform_readings(db, data["feeds"], stamp)
            db.commit()
            print(json.dumps(updated))
            return
        if args.command == "status":
            for feed in monitor.feed_map(db).values():
                info = monitor.read_status(feed, monitor.utcnow())
                print(feed.kind, info["state"], info["total"], info["offline"], info["last_success"])
            return
        if args.command == "import-school-scope":
            scope, changed = school_scope.bootstrap(db, sys.stdin.buffer.read())
            db.commit()
            print(f"{scope.file_name}: {scope.installed} installed school rows ({'updated' if changed else 'already active'}).")
            return
        if args.command == "refresh-school-scope":
            result = school_scope.refresh(db)
            db.commit()
            print(json.dumps(result, ensure_ascii=False))
            return
        data = json.load(sys.stdin)
        if args.command == "import-archive":
            incidents, unrecorded = load_archive(db, data)
            db.commit()
            print(f"Imported {incidents} incidents and {unrecorded} current recording results.")
        else:
            notices = monitor.apply_poll(db, data)
            db.commit()
            notify_service.deliver_committed(notices)
            result = " ".join(f"{kind}={len(feed['records']) if 'records' in feed else 'failed'}" for kind, feed in data.items())
            print(f"Patrol {result}")


if __name__ == "__main__":
    main()
