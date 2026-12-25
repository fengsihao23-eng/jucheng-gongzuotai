"""A single revocable collection endpoint for a Windows patrol computer."""
import hashlib
import hmac
import secrets
from datetime import timedelta

from app.core.response import bad_request, forbidden
from app.core.timeutil import utcnow
from app.models import HikvisionCollector
from app.services import hikvision_monitor as monitor

PAIRING_LIFETIME = timedelta(days=14)
COLLECTOR_ID = 1


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _matches(token: str, digest: str | None) -> bool:
    return bool(digest and hmac.compare_digest(digest, _hash(token)))


def status(db):
    row = db.get(HikvisionCollector, COLLECTOR_ID)
    now = utcnow()
    return {
        "paired": bool(row and row.collector_token_hash),
        "computer": row.computer if row else None,
        "paired_at": row.paired_at if row else None,
        "last_seen": row.last_seen_at if row else None,
        "pairing_expires_at": row.pairing_expires_at if row and row.pairing_token_hash and row.pairing_expires_at > now else None,
        "connected": bool(row and row.collector_token_hash and row.last_seen_at
                          and now - row.last_seen_at <= monitor.MAX_AGE),
    }


def issue_pairing(db):
    monitor._lock(db)
    row = db.get(HikvisionCollector, COLLECTOR_ID, populate_existing=True)
    if row is None:
        row = HikvisionCollector(id=COLLECTOR_ID, last_sequence=0)
        db.add(row)
    code = secrets.token_urlsafe(32)
    row.pairing_token_hash = _hash(code)
    row.pairing_expires_at = utcnow() + PAIRING_LIFETIME
    return {"code": code, "expires_at": row.pairing_expires_at}


def revoke(db):
    monitor._lock(db)
    row = db.get(HikvisionCollector, COLLECTOR_ID, populate_existing=True)
    if row is not None:
        row.pairing_token_hash = row.pairing_expires_at = None
        row.collector_token_hash = None
        row.installation_id = row.computer = row.paired_at = row.last_seen_at = row.last_captured_at = None
        row.last_sequence = 0


def enroll(db, pairing_code, token, installation_id, computer):
    monitor._lock(db)
    row = db.get(HikvisionCollector, COLLECTOR_ID, populate_existing=True)
    if row and row.installation_id == installation_id and _matches(token, row.collector_token_hash):
        return {"paired": True}
    if (not row or not _matches(pairing_code, row.pairing_token_hash)
            or row.pairing_expires_at is None or row.pairing_expires_at <= utcnow()):
        raise forbidden("接入码无效、已使用或过期，请在工作台重新生成")
    row.collector_token_hash = _hash(token)
    row.installation_id, row.computer = installation_id, computer
    row.paired_at = utcnow()
    row.last_seen_at = row.last_captured_at = None
    row.last_sequence = 0
    row.pairing_token_hash = row.pairing_expires_at = None
    return {"paired": True}


def authorize(db, token):
    row = db.get(HikvisionCollector, COLLECTOR_ID, populate_existing=True)
    if not row or not _matches(token, row.collector_token_hash):
        raise forbidden("巡检电脑尚未接入或已被撤销")
    return row


def accept(db, token, sequence, captured_at, feeds):
    monitor._lock(db)
    row = authorize(db, token)
    now = utcnow()
    if sequence <= row.last_sequence:
        row.last_seen_at = now
        return {"accepted": True, "duplicate": True, "last_sequence": row.last_sequence}, []
    if captured_at > now + timedelta(minutes=5):
        raise bad_request("巡检电脑时间超前，请校准 Windows 系统时间")
    captured_at = min(captured_at, now)
    row.last_seen_at, row.last_sequence = now, sequence
    if row.last_captured_at is not None and captured_at <= row.last_captured_at:
        return {"accepted": True, "duplicate": True, "last_sequence": sequence}, []
    row.last_captured_at = captured_at
    notices = monitor.apply_poll(db, feeds, seen_at=captured_at, source="edge")
    return {"accepted": True, "duplicate": False, "last_sequence": sequence}, notices
