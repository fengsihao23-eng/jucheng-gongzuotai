"""柠檬云兼容网关读取适配器。

PATHS 是既有网关契约。柠檬云财税原生接口使用独立的用户令牌和账套编号。
配置真实数据源时须先确认账套读取授权与兼容网关响应。
"""
from __future__ import annotations

import hashlib
import threading
import time
from datetime import date
from decimal import Decimal

import httpx

from app.core.config import settings
from app.integration.lemoncloud.base import (CashJournalDto, DateRange, ProjectAuxDto, SubjectBalanceDto, VoucherDto)

PATHS = {
    "token": "/oauth/token",
    "vouchers": "/api/v1/voucher/list",
    "balances": "/api/v1/report/subject-balance",
    "cash_journal": "/api/v1/journal/list",
    "project_aux": "/api/v1/aux/project/summary",
}
PAGE_SIZE = 500
MAX_PAGES = 500


class LemonCloudApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"柠檬云接口错误 {code}: {msg}")
        self.code = code


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


class LiveLemonCloud:
    _lock = threading.Lock()
    _token: str | None = None
    _last_config: str | None = None
    _exp: float = 0

    def __init__(self, db=None, client: httpx.Client | None = None):
        if not settings.lemoncloud_app_id or not settings.lemoncloud_app_secret:
            raise LemonCloudApiError("config", "未配置 LEMONCLOUD_APP_ID / LEMONCLOUD_APP_SECRET")
        self.base = settings.lemoncloud_api_base.rstrip("/")
        self.app_id, self.app_secret = settings.lemoncloud_app_id, settings.lemoncloud_app_secret
        self._config = hashlib.sha256("\0".join((self.base, self.app_id, self.app_secret)).encode()).hexdigest()
        self.http = client or httpx.Client(timeout=30)

    @staticmethod
    def _response_object(response):
        try:
            result = response.json()
            if not isinstance(result, dict):
                raise TypeError()
        except (ValueError, TypeError):
            raise LemonCloudApiError("response", "接口未返回可识别的 JSON 对象。") from None
        return result

    # ---- 基础 ----
    def _get_token(self) -> str:
        with self._lock:
            if self._token and self._last_config == self._config and time.time() < self._exp - 60:
                return self._token
            r = self.http.post(self.base + PATHS["token"], json={
                "app_id": self.app_id, "app_secret": self.app_secret,
                "grant_type": "client_credentials"})
            if r.status_code != 200:
                raise LemonCloudApiError(r.status_code, "账套接口鉴权失败。")
            body = self._response_object(r)
            if body.get("code", 0) not in (0, "0"):
                raise LemonCloudApiError("token", "账套接口鉴权未通过。")
            data = body.get("data") or body
            token = data.get("access_token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token.strip():
                raise LemonCloudApiError("token", "接口未返回可用的访问令牌。")
            try:
                expires_in = int(data.get("expires_in", 7200))
            except (ValueError, TypeError):
                raise LemonCloudApiError("token", "接口未返回有效的授权期限。") from None
            LiveLemonCloud._last_config = self._config
            LiveLemonCloud._token = token
            LiveLemonCloud._exp = time.time() + expires_in
            return LiveLemonCloud._token

    def _call(self, path: str, params: dict) -> dict:
        for attempt in range(4):
            r = self.http.post(self.base + path, json=params, headers={"Authorization": f"Bearer {self._get_token()}"})
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 401 and attempt < 3:
                LiveLemonCloud._token = None
                continue
            if r.status_code != 200:
                raise LemonCloudApiError(r.status_code, "账套接口请求未完成，请核对接口地址与权限。")
            body = self._response_object(r)
            code = body.get("code")
            if code in (401, "401", 40001, "40001", "TOKEN_EXPIRED") and attempt < 3:
                LiveLemonCloud._token = None
                continue
            data = body.get("data")
            if code not in (0, "0") or not isinstance(data, dict):
                raise LemonCloudApiError("response", "接口未返回成功的账套数据。")
            return data
        raise LemonCloudApiError("retry", "重试次数用尽")

    def _pages(self, path: str, params: dict) -> list[dict]:
        out = []
        for page in range(1, MAX_PAGES + 1):
            data = self._call(path, {**params, "page": page, "page_size": PAGE_SIZE})
            rows = data.get("list")
            if not isinstance(rows, list) or len(rows) > PAGE_SIZE or any(not isinstance(row, dict) for row in rows):
                raise LemonCloudApiError("response", "接口未返回完整的分页记录。")
            out.extend(rows)
            total = data.get("total")
            if total is not None:
                try:
                    total = int(total)
                except (TypeError, ValueError):
                    raise LemonCloudApiError("response", "接口分页合计格式无效。") from None
                if len(out) > total or not rows and len(out) != total:
                    raise LemonCloudApiError("response", "分页记录数量与接口合计不符。")
                if len(out) == total:
                    return out
            elif data.get("has_more") in (True, 1, "1", "true"):
                if not rows:
                    raise LemonCloudApiError("response", "下一页记录缺失，已暂停同步。")
            elif len(rows) < PAGE_SIZE or data.get("has_more") in (False, 0, "0", "false"):
                return out
        raise LemonCloudApiError("page_limit", "接口返回的数据超出分页读取上限。")

    # ---- 契约 ----
    def fetch_vouchers(self, date_range: DateRange) -> list[VoucherDto]:
        out = []
        for v in self._pages(PATHS["vouchers"], {"start_date": date_range.start.isoformat(),
                                                  "end_date": date_range.end.isoformat()}):
            no = f"{v.get('word', '记')}-{int(v.get('num', v.get('voucher_num', 0))):03d}"
            vd = date.fromisoformat(str(v.get("date") or v.get("voucher_date"))[:10])
            entries = v.get("entries") or v.get("lines")
            if not isinstance(entries, list) or not entries:
                raise LemonCloudApiError("voucher", "接口返回的凭证缺少分录。")
            for i, e in enumerate(entries, start=1):
                if not isinstance(e, dict) or not e.get("subject_code"):
                    raise LemonCloudApiError("voucher", "接口返回的分录缺少科目。")
                aux = e.get("aux") or {}
                out.append(VoucherDto(no, i, vd, e.get("summary") or v.get("summary") or "",
                                      str(e.get("subject_code")), e.get("subject_name") or "",
                                      debit=_d(e.get("debit")), credit=_d(e.get("credit")),
                                      aux_project=aux.get("project_code") or aux.get("project")))
        return out

    def fetch_subject_balances(self, period: str) -> list[SubjectBalanceDto]:
        rows = self._pages(PATHS["balances"], {"period": period})
        return [SubjectBalanceDto(period, str(r["subject_code"]), r.get("subject_name", ""),
                                  opening_debit=_d(r.get("begin_debit")), opening_credit=_d(r.get("begin_credit")),
                                  debit_amount=_d(r.get("debit")), credit_amount=_d(r.get("credit")),
                                  debit_balance=_d(r.get("end_debit")), credit_balance=_d(r.get("end_credit")))
                for r in rows]

    def fetch_cash_journal(self, date_range: DateRange) -> list[CashJournalDto]:
        rows = self._pages(PATHS["cash_journal"], {"start_date": date_range.start.isoformat(),
                                                    "end_date": date_range.end.isoformat()})
        return [CashJournalDto(date.fromisoformat(str(r["date"])[:10]), r.get("account_name", ""),
                               1 if _d(r.get("income")) else 2, _d(r.get("income")) or _d(r.get("expense")),
                               r.get("summary", ""), r.get("voucher_no")) for r in rows]

    def fetch_project_aux(self, project_code: str) -> ProjectAuxDto:
        data = self._call(PATHS["project_aux"], {"aux_type": "project", "aux_code": project_code})
        return ProjectAuxDto(project_code, income=_d(data.get("income")), cost=_d(data.get("cost")),
                             subjects=data.get("subjects") or [])
