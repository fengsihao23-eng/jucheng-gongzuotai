"""Production-only collector interface, invoked inside the workbench API container."""
import argparse
import json
import sys

from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.models import HikvisionFeed, HikvisionIncident
from app.services import hikvision_monitor as monitor, notify_service

ARCHIVE_LABELS = {"监控点": "camera", "编码设备": "encoder", "在线未录制": "unrecorded"}


def load_archive(db, payload):
    monitor._lock(db)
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
    db.add_all(feeds.values())
    for row in sorted(payload["incidents"], key=lambda item: item["id"]):
        db.add(HikvisionIncident(
            kind=ARCHIVE_LABELS[row["kind"]], asset_code=row["asset_code"], name=row["name"], region=row["region"],
            ip=row["ip"], initial=bool(row["initial"]), found_at=monitor.clean_time(row["found_at"]),
            last_offline_at=monitor.clean_time(row["last_offline_at"]), platform_at=monitor.clean_time(row["collected_at"]),
            recovered_at=monitor.clean_time(row["recovered_at"]),
        ))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("collect", "import-archive", "status"))
    args = parser.parse_args()
    with SessionLocal() as db:
        if args.command == "status":
            for feed in monitor.feed_map(db).values():
                info = monitor.read_status(feed, monitor.utcnow())
                print(feed.kind, info["state"], info["total"], info["offline"], info["last_success"])
            return
        data = json.load(sys.stdin)
        if args.command == "import-archive":
            load_archive(db, data)
            db.commit()
            print(f"Imported {len(data['incidents'])} incidents and {len(data['unrecorded'])} current recording results.")
        else:
            notices = monitor.apply_poll(db, data)
            db.commit()
            notify_service.deliver_committed(notices)
            result = " ".join(f"{kind}={len(feed['records']) if 'records' in feed else 'failed'}" for kind, feed in data.items())
            print(f"Patrol {result}")


if __name__ == "__main__":
    main()
