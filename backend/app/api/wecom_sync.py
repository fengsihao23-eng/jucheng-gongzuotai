"""Authenticated module APIs for WeCom readers, previews and published data."""
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.db import get_db
from app.core.deps import get_principal, require_section
from app.core.response import bad_request, ok, page_data
from app.core.timeutil import utcnow
from app.models import SysDepartment, WecomSyncRun, WecomSyncSource
from app.services.finance_ledger_fields import LEDGERS, can_import
from app.services import wecom_cli_service as cli, wecom_sync as sync
from app.services import wecom_sync_agent as agent, wecom_sync_catalog as catalog
from app.services import wecom_sync_mapping as mapping, wecom_sync_reader as reader

router = APIRouter(prefix="/wecom-sync", tags=["企业微信资料同步"],
                   dependencies=[Depends(require_section("workspace", "wecom_sync"))])
RelationKey = Literal["project", "operations_project", "contract", "opportunity", "expense", "employee", "vehicle"]
ColumnID = Annotated[str, Field(min_length=1, max_length=200)]
PositiveID = Annotated[int, Field(ge=1)]
Page = Annotated[int, Query(ge=1, le=20_000)]
Size = Annotated[int, Query(ge=1, le=50)]
Interval = Literal[60, 120, 240, 1440]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Resource(Input):
    url: str = Field(default="", max_length=1000)
    file_id: str = Field(default="", max_length=256)
    sheet_id: str = Field(default="", max_length=200)
    header_row: int = Field(default=1, ge=1, le=200)


class Inspect(Resource):
    use_ai: bool = False
    source_id: PositiveID | None = None


class Mapping(Input):
    structure: str = Field(pattern=r"^[0-9a-f]{64}$")
    columns: list[ColumnID] = Field(default_factory=list, max_length=200)
    keys: list[ColumnID] = Field(default_factory=list, max_length=6)
    links: dict[RelationKey, ColumnID] = Field(default_factory=dict)
    fixed: dict[RelationKey, ColumnID] = Field(default_factory=dict)


class Analysis(Resource):
    source_id: PositiveID | None = None
    title: str = Field(default="", max_length=200)
    instruction: str = Field(default="", max_length=600)
    fixed: dict[RelationKey, ColumnID] = Field(default_factory=dict)


class Create(Resource):
    mapping: Mapping
    title: str = Field(default="", max_length=200)
    interval_minutes: Interval = 120


class Reconfigure(Input):
    revision: PositiveID
    header_row: int = Field(default=1, ge=1, le=200)
    mapping: Mapping


class Settings(Input):
    revision: PositiveID
    automatic: bool
    interval_minutes: Interval
    audience: list[PositiveID] = Field(default_factory=list, max_length=100)


class Run(Input):
    preview_id: PositiveID | None = None


class FinanceDraft(Input):
    kind: Literal["invoice", "collection_receipt", "bank_receipt", "bank_expense", "cash_journal"]


def _module(key, spec):
    return {"key": key, "label": spec.label, "path": spec.path, "group": spec.group, "keyword": spec.keyword}


@router.get("/modules")
def modules(p=Depends(get_principal)):
    return ok([_module(key, spec) for key, spec in catalog.MODULES.items() if any(p.has_menu(menu) for menu in spec.menus)])


@router.get("/modules/{module}")
def detail(module: str, p=Depends(get_principal), db=Depends(get_db)):
    spec = catalog.module_for(p, module)
    can_manage = catalog.can_manage(p)
    sources = db.scalars(select(WecomSyncSource).where(WecomSyncSource.module == module)
                         .order_by(WecomSyncSource.id))
    departments = []
    if can_manage:
        departments = [{"id": dept.id, "name": dept.name} for dept in db.scalars(select(SysDepartment).order_by(SysDepartment.name))]
    return ok({
        **_module(module, spec), "can_manage": can_manage, "connection": cli.status(p.id) if can_manage else None,
        "sources": [sync.source_view(db, p, source) for source in sources if sync.may_read(db, p, source)],
        "departments": departments, "existing_workbook": sync.existing_workbook(db, p, spec),
        "relations": {key: field.label for key, field in mapping.RELATIONS.items()},
        "finance_kinds": {key: LEDGERS[key].label for key in spec.finance_kinds if can_manage and can_import(p, key)},
    })


@router.get("/modules/{module}/search")
def search(module: str, keyword: Annotated[str, Query(min_length=1, max_length=120)],
           kind: Literal["doc", "disk"] = "doc", cursor: Annotated[str, Query(max_length=500)] = "",
           p=Depends(get_principal), db=Depends(get_db)):
    spec = catalog.module_for(p, module)
    catalog.require_manager(p)
    existing = sync.existing_workbook(db, p, spec)
    configured = existing.get("original_url") if existing else ""
    response = reader.search(p, kind, keyword, cursor)
    for item in response["items"]:
        item["existing"] = bool(configured and configured == item["url"])
    return ok({**response, "searched_at": utcnow(), "kind": kind})


@router.post("/modules/{module}/analysis")
def start_analysis(module: str, body: Analysis, background: BackgroundTasks, p=Depends(get_principal), db=Depends(get_db)):
    catalog.module_for(p, module)
    catalog.require_manager(p)
    request = body.model_dump()
    keys = None
    if body.source_id:
        source = sync.get_source(db, p, module, body.source_id, manage=True)
        target = source.location
        request.update(url=target.get("url", ""), file_id=target.get("file_id", ""), sheet_id=source.sheet_id, title=source.title)
        if source.published_at:
            keys = source.mapping["keys"]
    else:
        target = reader.location(body.url, body.file_id)
        request.update(url=target.get("url", ""), file_id=target.get("file_id", ""))
    result = agent.begin(p, module, request, target, keys=keys)
    if result["status"] == "queued":
        background.add_task(agent.execute, p.id, module, result["id"])
    return ok(result)


@router.get("/modules/{module}/analysis")
def analysis_status(module: str, p=Depends(get_principal)):
    return ok(agent.latest(p, module))


@router.post("/modules/{module}/inspect")
def inspect(module: str, body: Inspect, p=Depends(get_principal), db=Depends(get_db)):
    catalog.module_for(p, module)
    if body.source_id is not None:
        source = sync.get_source(db, p, module, body.source_id, manage=True)
        # Use the stored resource. A changed authorization masks the old URL
        # in the client until the original reader revalidates it.
        return ok(sync.inspect_source(p, module, source.location, source.sheet_id, body.header_row, body.use_ai))
    return ok(sync.inspect_source(p, module, reader.location(body.url, body.file_id), body.sheet_id,
                                  body.header_row, body.use_ai))


@router.post("/modules/{module}/sources")
def create(module: str, body: Create, p=Depends(get_principal), db=Depends(get_db)):
    spec = catalog.module_for(p, module)
    source = sync.create_source(db, p, module, spec, reader.location(body.url, body.file_id), body.sheet_id,
                                body.header_row, body.mapping.model_dump(), body.title)
    return ok(sync.source_view(db, p, source))


@router.patch("/modules/{module}/sources/{source_id}/mapping")
def edit_mapping(module: str, source_id: int, body: Reconfigure, p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id, manage=True, lock=True)
    sync.reconfigure(db, p, source, body.revision, body.header_row, body.mapping.model_dump())
    return ok(sync.source_view(db, p, source))


@router.patch("/modules/{module}/sources/{source_id}/settings")
def settings(module: str, source_id: int, body: Settings, p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id, manage=True, lock=True)
    sync.configure(db, p, source, body.revision, body.automatic, body.audience)
    return ok(sync.source_view(db, p, source))


@router.post("/modules/{module}/sources/{source_id}/runs")
def start(module: str, source_id: int, body: Run, background: BackgroundTasks, p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id, manage=True, lock=True)
    run = sync.enqueue(db, p, source, body.preview_id)
    if run.status == "queued":
        background.add_task(sync.execute, run.id)
    return ok(sync.run_view(run))


@router.get("/modules/{module}/sources/{source_id}/runs")
def runs(module: str, source_id: int, before: int | None = None, size: Size = 10,
         p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id, manage=True)
    sync._check_binding(p, source)
    stmt = select(WecomSyncRun).where(WecomSyncRun.source_id == source.id,
                                      WecomSyncRun.config_revision == source.revision)
    if before:
        stmt = stmt.where(WecomSyncRun.id < before)
    entries = list(db.scalars(stmt.order_by(WecomSyncRun.id.desc()).limit(size + 1)))
    return ok({"items": [sync.run_view(run) for run in entries[:size]],
               "next": entries[size - 1].id if len(entries) > size else None})


@router.get("/modules/{module}/sources/{source_id}/runs/{run_id}")
def run(module: str, source_id: int, run_id: int, page: Page = 1, size: Size = 20, review: bool = False,
        p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id, manage=True)
    sync._check_binding(p, source)
    row = sync.get_run(db, source, run_id, current_config=True)
    rows = [item for item in row.rows if not review or item["status"] == "review"]
    selected = rows[(page - 1) * size:page * size]
    return ok({**sync.run_view(row), **page_data(
        [{**{key: item[key] for key in ("position", "values", "status", "issues")},
          "links": {role: value for role, value in item["links"].items()
                    if mapping.visible_link(db, p, role, value)}} for item in selected],
        len(rows), page, size)})


@router.get("/modules/{module}/sources/{source_id}/records")
def records(module: str, source_id: int, page: Page = 1, size: Size = 20, retained: bool = False,
            p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id)
    return ok(sync.records_page(db, p, source, page, size, retained))


@router.get("/modules/{module}/sources/{source_id}/original")
def original(module: str, source_id: int, p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id, manage=True)
    sync._check_binding(p, source)
    filename, content = reader.download_original(p, source.location, source.binding_id)
    if not filename:
        raise bad_request("企业微信未返回原件文件名")
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@router.post("/modules/{module}/sources/{source_id}/finance-draft")
def finance_draft(module: str, source_id: int, body: FinanceDraft, p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id, manage=True, lock=True)
    return ok(sync.finance_draft(db, p, source, body.kind))


@router.get("/modules/{module}/sources/{source_id}/records/{record_id}/related")
def related(module: str, source_id: int, record_id: int, role: RelationKey, page: Page = 1, size: Size = 20,
            p=Depends(get_principal), db=Depends(get_db)):
    source = sync.get_source(db, p, module, source_id)
    return ok(sync.related_page(db, p, source, record_id, role, page, size))
