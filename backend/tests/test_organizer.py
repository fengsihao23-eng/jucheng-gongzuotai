"""End-to-end historical projection and review. Uses only isolated synthetic records."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select, func

from app import models as m
from app.core.deps import build_principal
from app.core.permissions import MENUS
from app.services.organizer import engine
from app.services.organizer.base import Edge, Target
from app.services.organizer import workplace
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401

ROOT = "/api/v1/organizer"


def who(db, name):
    return build_principal(db.scalar(select(m.SysUser).where(m.SysUser.wecom_userid == name)))


def test_registry_complete_and_api_permissions(db, client, login):
    from app.services import xiaoju_business_catalog as catalog
    assert set().union(*(a.MODULES for a in engine.adapters())) == set(MENUS) | set(engine.EXTRA)
    ops = catalog.operations()
    assert {k for k in ops if k.startswith("organizer.")} == {"organizer.summary"}
    for method,path in (("get",""),("post","/run"),("post","/decisions"),("get","/summary")):
        assert getattr(client,method)(ROOT + path).status_code == 401
    h = login("songjia")
    assert client.get(ROOT, headers=h, params={"module":"admin"}).status_code == 403
    assert client.post(ROOT+"/run",headers=h,json={"module":"admin"}).status_code == 403
    assert client.post(ROOT+"/run",headers=h,json={"module":"portal","actor":1}).status_code in (400,422)


@pytest.fixture
def manual(monkeypatch):
    state = {"version":1, "auto":False, "visible":True}
    def edges(db, p, modules):
        if not state["visible"]:
            return
        choices = [Target("p1","备选甲","/account"),Target("p2","备选乙","//invalid.example")]
        yield Edge("portal","pending:1","本人的任务","/","需要确认关联",choices[:1] if state["auto"] else choices,
                   state["version"],state["auto"],bool(p and p.user.wecom_userid in ("songjia","admin")))
    monkeypatch.setattr(engine,"adapters",lambda:(SimpleNamespace(MODULES={"portal"},collect=edges),))
    return state


def test_review_and_reopen_revalidate_actor_version_and_target(manual,client,login,isolated_db):
    me, alternate, foreign = login("songjia"),login("admin"),login("chenjing")
    def get(h=me):
        resp=client.get(ROOT, headers=h, params={"module":"portal","state":"all"})
        assert "no-store" in resp.headers["cache-control"]
        return data(resp)
    assert get(foreign)["total"]==0
    row=get()["items"][0]
    assert row["targets"][1]["path"]==""
    choice={"id":row["id"],"version":row["version"],"module":"portal","action":"link","target_id":row["targets"][0]["id"]}
    def send(h=me,**kw):
        return client.post(ROOT+"/decisions",headers=h,json={**choice,**kw})
    assert send(foreign).status_code==404
    assert send(alternate).status_code==409
    assert send(target_id="a"*64).status_code==400
    assert data(send())=={"state":"linked"}
    assert send().status_code==409
    assert get()["items"][0]["selected"]==choice["target_id"]
    choice.update(version=get()["items"][0]["version"],action="reopen",target_id=None)
    assert data(send())=={"state":"pending"}
    choice.update(version=get()["items"][0]["version"],action="ignore")
    assert data(send())=={"state":"ignored"}
    manual["auto"]=True
    assert not engine.organize(isolated_db,module="portal")["linked"]
    assert get()["counts"]["ignored"]==1
    manual["version"]=2
    assert get()["counts"]["pending"]==1
    manual["visible"]=False
    assert get()["total"]==0 and send().status_code==404


def test_auto_history_is_idempotent_and_has_no_plaintext(manual,isolated_db,login,client):
    manual["auto"]=True
    db=isolated_db
    preview=engine.organize(db,module="portal",dry_run=True)
    assert preview["linked"]==1
    assert not db.scalar(select(m.OrganizedLink.id).where(m.OrganizedLink.module=="portal"))
    assert engine.organize(db,module="portal")["linked"]==1
    assert engine.organize(db,module="portal")["linked"]==0
    row=db.scalar(select(m.OrganizedLink).where(m.OrganizedLink.module=="portal"))
    assert "备选" not in str(row.__dict__) and row.state=="auto"
    assert data(client.get(ROOT,headers=login("songjia"),params={"module":"portal","state":"linked","q":"备选"}))["total"]==1
    manual["visible"]=False
    assert data(client.get(ROOT,headers=login("songjia"),params={"state":"linked"}))["total"]==0


def test_all_adapters_and_current_accounts(db,client,login,isolated_db):
    from app.services.organizer import projects
    db=isolated_db
    requested=workplace.MODULES | projects.MODULES
    for name in [None,"admin","songjia","chenjing"]:
        p=who(db,name) if name else None
        selected=requested if not p else requested.intersection(engine.modules_for(db,p))
        found=engine._collect(db,p,selected)
        assert all(item[0].module in selected for item in found.values())
    assert data(client.get(ROOT,headers=login("songjia"),params={"module":"account"}))["total"]>=0


def test_vehicle_and_personnel_cards_never_cross_scope(isolated_db,client,login):
    db=isolated_db
    h=login("songjia")
    person=who(db,"songjia")
    grant=m.SysUserPermission(user_id=person.id,menus=["hr"],sections={"hr":["attendance"]},buttons=[],data_scope="self")
    db.add(grant)
    db.commit()
    db.expire_all()
    val=data(client.get(ROOT,headers=h,params={"module":"hr","state":"all"}))
    assert all(it["kind"]=="考勤归档" and person.user.name in it["title"] for it in val["items"])
    assert not data(client.post(ROOT+"/run",headers=h,json={"module":"hr"}))["linked"]
    grant.menus=[]
    db.commit()
    assert client.get(ROOT,headers=h,params={"module":"hr"}).status_code==403


def test_real_native_approvals_are_not_confirmable_from_generic_api(isolated_db,client,login):
    db=isolated_db
    admin=who(db,"admin")
    from app.models import HrVehicle
    car=HrVehicle(plate="粤QN3847", intake_data={"automatic":True},keeper_id=None, odometer=None)
    db.add(car)
    db.commit()
    h=login("admin")
    results=data(client.get(ROOT,headers=h,params={"module":"hr","q":"粤QN3847"}))
    row=next(item for item in results["items"] if item["kind"]=="车辆核对")
    assert row["native"] and row["reviewer"]
    assert client.post(ROOT+"/decisions",headers=h,json={**{k:row[k] for k in ("id","module","version")},
                       "action":"ignore"}).status_code==403
    assert client.get(ROOT,headers=login("chenjing"),params={"module":"hr"}).status_code==403



def test_live_collectors_and_whole_system_replay(client,isolated_db,login):
    db=isolated_db
    first=engine.organize(db)
    assert set(first["by_module"])==set(engine.LABELS)
    assert first["linked"]>0 and engine.organize(db)["linked"]==0
    h=login("admin")
    summary=data(client.get(ROOT+"/summary",headers=h))
    assert summary["linked"]>0
    assert summary==data(client.get(ROOT,headers=h,params={"state":"linked"}))["counts"]
    for account in ("admin","songjia","chenjing","dengxin","zhuyi"):
        user=login(account)
        p=who(db,account)
        resp=data(client.get(ROOT,headers=user,params={"state":"all","size":50}))
        permitted=set(engine.modules_for(db,p))
        assert {r["key"] for r in resp["modules"]}==permitted
        assert all(item["module"] in permitted and (item["state"]!="pending" or item["reviewer"]) for item in resp["items"])
        assert resp["total"]==sum(resp["counts"].values())


def test_organizer_no_background_write_from_simple_chat():
    from app.services.organizer.chat import answer
    for text in ("先别整理历史数据","如何整理历史数据？","帮我查一下历史数据","你能整理历史数据吗？","整理历史数据并发给所有人"):
        assert answer(None,None,text) is None


def test_stale_sync_scope_prompts_only_current_reader(db, client, login, monkeypatch, isolated_db):
    from app.services import wecom_sync as sync
    from app.core.response import forbidden
    db = isolated_db
    owner = who(db,"admin")
    src=m.WecomSyncSource(module="portal", resource_key="scope-fixture", sheet_id="source",
                          title="核对来源", location={"url":"never-expose-this"}, reader_id=owner.id,
                          binding_id="a"*32, scope="0"*64, mapping={}, audience=[], revision=2,
                          interval_minutes=120, automatic=True)
    db.add(src)
    db.commit()
    monkeypatch.setattr(sync.catalog,"can_manage",lambda p:p.id == owner.id)
    def stale(*args):
        raise forbidden("原授权已变化")
    monkeypatch.setattr(sync,"_principal",stale)
    owner_list=data(client.get(ROOT,headers=login("admin"),params={"module":"wecom_sync"}))
    item=next(x for x in owner_list["items"] if x["title"]==src.title)
    assert item["native"] and item["path"]==f"/wecom-sync/portal?source={src.id}"
    assert "never-expose-this" not in str(owner_list)
    assert "核对来源" not in str(data(client.get(ROOT,headers=login("songjia"),params={"module":"wecom_sync"})))
