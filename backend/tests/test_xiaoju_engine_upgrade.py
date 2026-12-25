"""小聚核心运行时与沙箱升级测试（U1 / U2 / U3 / U4 / U9 / U23 + 扩展钩子）。"""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import threading
import time

import pytest
from sqlalchemy import select

from app.core.config import BASE_DIR, settings
from app.core.deps import build_principal
from app.core.response import BizError
from app.models import SysUser, SysUserPermission
from app.services import (
    xiaoju_access,
    xiaoju_business as business,
    xiaoju_business_catalog as catalog,
    xiaoju_fastpaths as fastpaths,
    xiaoju_service as service,
    xiaoju_tools,
    xiaoju_workspace as workspace,
)


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    catalog.invalidate_catalog_cache()
    workspace.clear_image_cache()
    service.clear_hooks()
    yield
    catalog.invalidate_catalog_cache()
    workspace.clear_image_cache()
    service.clear_hooks()


def _uid(db, userid="admin"):
    return db.scalar(select(SysUser.id).where(SysUser.wecom_userid == userid))


# ===========================================================================
# 辅助：支持多 tool_calls 及错误状态码的本地确定性 SSE Provider（供 U1 / U3 测试）
# ===========================================================================
@pytest.fixture
def multi_provider():
    requests, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            reply = replies.pop(0) if replies else {"text": "upgrade-fixture-done"}
            if "http_error" in reply:
                code = int(reply["http_error"])
                body = json.dumps({"error": {"message": reply.get("error_message", f"HTTP {code} upstream failure")}}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if reply.get("delay_ms"):
                time.sleep(reply["delay_ms"] / 1000.0)
            delta = {"role": "assistant", "content": reply.get("text", "")}
            tool_calls = reply.get("tool_calls")
            if tool_calls:
                delta["tool_calls"] = [
                    {
                        "index": i,
                        "id": f"call-{len(requests)}-{i}",
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": json.dumps(tc.get("args", {}), ensure_ascii=False)},
                    }
                    for i, tc in enumerate(tool_calls)
                ]
            body = "data: " + json.dumps({
                "id": "fixture", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-flash",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }) + "\n\n"
            body += "data: " + json.dumps({
                "id": "fixture", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-flash",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if tool_calls else "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 25, "total_tokens": 145},
            }) + "\n\ndata: [DONE]\n\n"
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", requests, replies
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _run_pi_concurrent_host(tmp_path, provider, handler, *, expect_error=False, **options):
    if not (BASE_DIR / "agent_runtime/node_modules/@earendil-works/pi-coding-agent/package.json").exists():
        pytest.skip("Run npm ci in backend/agent_runtime first")
    payload = {
        "sessionDir": str(tmp_path),
        "model": "deepseek-flash",
        "baseUrl": provider[0],
        "apiKey": "sk-secret-fixture-key-99999",
        "system": "Complete the test fixture.",
        "message": "执行测试",
        "tools": [],
        "workspaceEnabled": False,
        "thinking": "off",
        "maxOutputTokens": 1024,
        **options,
    }
    process = subprocess.Popen(
        ["node", str(BASE_DIR / "agent_runtime/run.mjs")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PI_OFFLINE": "1", "XIAOJU_RUNTIME_DEBUG": "1"},
    )
    stdin_lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=6)
    frames, calls, futures = [], [], []
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)

    def send_result(call_id, result):
        line = json.dumps({"type": "tool_result", "id": call_id, "result": result}, ensure_ascii=False) + "\n"
        with stdin_lock:
            if not process.stdin.closed:
                process.stdin.write(line)
                process.stdin.flush()

    process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    process.stdin.flush()
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            if not selector.select(0.2):
                if process.poll() is not None:
                    break
                continue
            line = process.stdout.readline()
            if not line:
                break
            frame = json.loads(line)
            frames.append(frame)
            if frame["type"] == "tool_call":
                calls.append(frame)
                if frame["name"] == "check_session_scope":
                    send_result(frame["id"], {"ok": True})
                else:
                    def worker(f=frame):
                        res = handler(f)
                        send_result(f["id"], res)
                    futures.append(pool.submit(worker))
            elif frame["type"] in {"done", "error"}:
                break
        for fut in futures:
            fut.result(timeout=5)
        process.wait(timeout=5)
        if expect_error:
            assert frames and frames[-1]["type"] == "error", frames
        else:
            assert process.returncode == 0, process.stderr.read()
            assert frames and frames[-1]["type"] == "done", frames
        return frames, calls
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()


# ===========================================================================
# U1：只读查询并发调度 + 写入/确认严格串行
# ===========================================================================
def test_u1_readonly_tools_execute_concurrently_in_pi_runtime(tmp_path, multi_provider):
    tools_spec = [
        {"name": "list_business_capabilities", "description": "查找业务能力。", "parameters": {"type": "object", "properties": {}}},
        {"name": "find_page", "description": "查找页面入口。", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}},
        {"name": "execute_business_operation", "description": "执行业务操作。", "parameters": {"type": "object", "properties": {"operation_id": {"type": "string"}}}},
    ]
    multi_provider[2].extend([
        {"tool_calls": [
            {"name": "list_business_capabilities", "args": {}},
            {"name": "find_page", "args": {"query": "车辆"}},
            {"name": "execute_business_operation", "args": {"operation_id": "vehicles.dashboard"}},
        ]},
        {"text": "三个只读工具并发完成"},
    ])
    lock = threading.Lock()
    state = {"active": 0, "max_active": 0}

    def handler(frame):
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        time.sleep(0.18)
        with lock:
            state["active"] -= 1
        return {"ok": True, "tool": frame["name"]}

    frames, calls = _run_pi_concurrent_host(
        tmp_path, multi_provider, handler,
        tools=tools_spec,
        readOnlyOperations=["vehicles.dashboard"],
        supportsEffectProbe=True,
    )
    assert state["max_active"] >= 2, f"期望只读工具并发重叠，实际最大并发度={state['max_active']}"
    done = frames[-1]
    assert done["toolMetrics"]["parallelCalls"] == 3
    assert done["toolMetrics"]["maxConcurrentReads"] >= 2
    timings = [f for f in frames if f["type"] == "tool_timing"]
    assert len(timings) == 3 and all(t["mode"] == "parallel" for t in timings)
    assert sum(1 for c in calls if c["name"] != "check_session_scope") == 3


def test_u1_write_and_confirmation_strictly_serial_and_block_next(tmp_path, multi_provider):
    tools_spec = [
        {"name": "execute_business_operation", "description": "执行业务操作。", "parameters": {"type": "object", "properties": {"operation_id": {"type": "string"}}}},
    ]
    multi_provider[2].extend([
        {"tool_calls": [
            {"name": "execute_business_operation", "args": {"operation_id": "contracts.create"}},
            {"name": "execute_business_operation", "args": {"operation_id": "receivables.record_receipt"}},
        ]},
    ])
    executed_ops = []

    def handler(frame):
        op_id = frame["args"].get("operation_id")
        executed_ops.append(op_id)
        return {"ok": True, "requires_confirmation": True, "action": {"id": "act-1"}}

    frames, _ = _run_pi_concurrent_host(
        tmp_path, multi_provider, handler,
        tools=tools_spec,
        readOnlyOperations=["vehicles.dashboard"],
    )
    # 确认单触发后，第二个写入绝不能到达宿主，且绝不发起第二次模型调用。
    assert executed_ops == ["contracts.create"]
    assert len(multi_provider[1]) == 1
    assert frames[-1]["toolMetrics"]["blockedCalls"] >= 1
    assert not frames[-1]["budgetExceeded"]


def test_u1_mixed_read_write_read_preserves_barrier_and_confirmation_stop(tmp_path, multi_provider):
    tools_spec = [
        {"name": "find_page", "description": "查找页面入口。", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}},
        {"name": "execute_business_operation", "description": "执行业务操作。", "parameters": {"type": "object", "properties": {"operation_id": {"type": "string"}}}},
    ]
    multi_provider[2].extend([
        {"tool_calls": [
            {"name": "find_page", "args": {"query": "项目"}},
            {"name": "execute_business_operation", "args": {"operation_id": "vehicles.dashboard"}},
            {"name": "execute_business_operation", "args": {"operation_id": "vehicles.add_event"}},
            {"name": "find_page", "args": {"query": "不应被执行"}},
        ]},
    ])
    timeline = []
    lock = threading.Lock()
    state = {"reads_active": 0, "write_saw_active_reads": -1}

    def handler(frame):
        name = frame["name"]
        op_id = frame["args"].get("operation_id")
        is_write = name == "execute_business_operation" and op_id == "vehicles.add_event"
        if not is_write:
            with lock:
                state["reads_active"] += 1
                timeline.append(("read_start", op_id or frame["args"].get("query")))
            time.sleep(0.12)
            with lock:
                state["reads_active"] -= 1
                timeline.append(("read_end", op_id or frame["args"].get("query")))
            return {"ok": True}
        with lock:
            state["write_saw_active_reads"] = state["reads_active"]
            timeline.append(("write", op_id))
        return {"ok": True, "requires_confirmation": True}

    frames, _ = _run_pi_concurrent_host(
        tmp_path, multi_provider, handler,
        tools=tools_spec,
        readOnlyOperations=["vehicles.dashboard"],
    )
    # 写入开始时前面所有只读必须已全部结束（active_reads == 0），且写入触发确认后第 4 个只读被立即阻断。
    assert state["write_saw_active_reads"] == 0
    assert not any(tag == "read_start" and val == "不应被执行" for tag, val in timeline)
    assert len(multi_provider[1]) == 1
    assert frames[-1]["toolMetrics"]["blockedCalls"] >= 1


def test_u1_host_concurrent_readonly_dispatch_thread_safety(db, monkeypatch):
    """验证 Python 宿主侧并发处理多个只读 tool_call 时步骤按 call_id 精确落盘、无帧交错。"""
    uid = _uid(db, "admin")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)
    task = service.create("帮我核对多个入口与环境", [], uid)

    program = r"""
import sys, json
init = json.loads(sys.stdin.readline())
assert init.get("toolExecution") == "parallel"
assert "find_page" in init.get("readOnlyTools", [])
assert "vehicles.dashboard" in init.get("readOnlyOperations", [])
# 同时发出 3 个只读工具调用（不等待上一个返回即连续发）
for idx, (name, args) in enumerate([
    ("find_page", {"query": "运营项目"}),
    ("inspect_environment", {}),
    ("find_page", {"query": "合同"}),
], 1):
    print(json.dumps({"type": "tool_call", "id": f"ro-{idx}", "name": name, "args": args}), flush=True)
received = {}
while len(received) < 3:
    frame = json.loads(sys.stdin.readline())
    if frame.get("type") == "tool_result":
        received[frame["id"]] = frame["result"]
assert set(received) == {"ro-1", "ro-2", "ro-3"}
print(json.dumps({"type": "done", "message": "宿主只读并发完成", "turns": 1, "usage": {"inputTokens": 50, "outputTokens": 12}}), flush=True)
"""
    original = subprocess.Popen
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **kw: original([sys.executable, "-c", program], **kw))
    service._run(service.task_root(), task["id"], "帮我核对多个入口与环境", [], uid)
    actual = service.read(task["id"], uid)
    assert actual["state"] == "succeeded" and actual["message"] == "宿主只读并发完成"
    assert len(actual["steps"]) == 3
    assert {s["call_id"] for s in actual["steps"]} == {"ro-1", "ro-2", "ro-3"}
    assert all(s["state"] == "succeeded" and s["mode"] == "parallel" for s in actual["steps"])


# ===========================================================================
# U2：任务并发池扩容 + 优先级队列 + 每用户并发软限
# ===========================================================================
def test_u2_config_defaults_and_runtime_info():
    assert settings.assistant_max_workers == 6
    assert settings.assistant_user_max_concurrent == 2
    assert settings.assistant_fallback_model == "deepseek-v4.1-flash-1214"
    assert settings.assistant_sandbox_image == "jucheng-xiaoju-workspace:2.0.0"
    info = service.runtime_info()
    assert info["max_workers"] == 6
    assert info["user_max_concurrent"] == 2
    assert info["fallback_model"] == "deepseek-v4.1-flash-1214"
    assert {"read_parallel_write_serial", "priority_queue", "model_fallback", "fastpaths_v2", "catalog_cache", "sandbox_v2"} <= set(info["features"])


def test_u2_priority_queue_ordering_and_queue_position():
    assert service.classify_task_priority("继续", after_action="act-1")[0] == 0
    assert service.classify_task_priority("查看本月车辆概况")[0] == 1
    assert service.classify_task_priority("帮我分析三份合同并生成Word报告", attachment_ids=["a", "b"])[0] == 3

    pool = service.PriorityTaskPool(max_workers=1)
    started = threading.Event()
    release = threading.Event()
    order = []

    def blocker(_r, _tid, *_):
        started.set()
        release.wait(timeout=5)
        order.append("blocker")

    def recorder(_r, tid, *_):
        order.append(tid)

    try:
        pool.set_hint("t-block", user_id=1, priority=2, bypass_limit=True)
        f0 = pool.submit(blocker, None, "t-block", "", [], 1)
        assert started.wait(timeout=3)

        # 按 低 -> 中 -> 高 优先级依次入队，验证高优先级排在队列最前且先被执行。
        pool.set_hint("t-heavy", user_id=2, priority=3, bypass_limit=True)
        f_heavy = pool.submit(recorder, None, "t-heavy", "", [], 2)
        pool.set_hint("t-short", user_id=3, priority=1, bypass_limit=True)
        f_short = pool.submit(recorder, None, "t-short", "", [], 3)
        pool.set_hint("t-confirm", user_id=4, priority=0, bypass_limit=True)
        f_confirm = pool.submit(recorder, None, "t-confirm", "", [], 4)

        assert pool.queue_position("t-confirm") == (1, 3)
        assert pool.queue_position("t-short") == (2, 3)
        assert pool.queue_position("t-heavy") == (3, 3)
        assert pool.queue_position("t-block")[0] == 0

        release.set()
        for fut in (f0, f_heavy, f_short, f_confirm):
            fut.result(timeout=5)
        assert order == ["blocker", "t-confirm", "t-short", "t-heavy"]
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_u2_per_user_concurrency_soft_limit_and_cancel_release(monkeypatch):
    monkeypatch.setattr(settings, "assistant_user_max_concurrent", 2)
    pool = service.PriorityTaskPool(max_workers=1)
    started = threading.Event()
    release = threading.Event()

    def hold(_r, _tid, *_):
        started.set()
        release.wait(timeout=5)

    try:
        pool.set_hint("u1-a", user_id=101, priority=2)
        f1 = pool.submit(hold, None, "u1-a", "", [], 101)
        assert started.wait(timeout=3)

        pool.set_hint("u1-b", user_id=101, priority=2)
        pool.submit(lambda *_: None, None, "u1-b", "", [], 101)
        assert pool.user_active_count(101) == 2

        # 同一账号第 3 个任务触发软限 429 并返回清晰中文提示。
        with pytest.raises(BizError, match="单人并发上限") as exc_info:
            pool.check_user_limit(101)
        assert exc_info.value.http_status == 429

        # 其他账号不受影响，可以正常排队。
        pool.set_hint("u2-a", user_id=202, priority=1)
        f_other = pool.submit(lambda *_: "ok", None, "u2-a", "", [], 202)
        assert pool.user_active_count(202) == 1

        # 取消排队中的 u1-b 立刻释放名额。
        assert pool.cancel("u1-b") is True
        assert pool.user_active_count(101) == 1
        pool.check_user_limit(101)  # 不再抛错

        release.set()
        f1.result(timeout=5)
        assert f_other.result(timeout=5) == "ok"
        assert pool.user_active_count(101) == 0
    finally:
        release.set()
        pool.shutdown(wait=True)


# ===========================================================================
# U3：Pi Runtime 错误码分类、密钥脱敏、usage 与心跳
# ===========================================================================
def test_u3_runtime_error_classification_and_redaction(tmp_path, multi_provider):
    # 覆盖 streamSimple(maxRetries=1) 与 session auto_retry(maxRetries=1) 的全部重试，触发最终 error 帧。
    for _ in range(8):
        multi_provider[2].append({
            "http_error": 503,
            "error_message": "Service Unavailable for key sk-secret-fixture-key-99999",
        })
    frames, _ = _run_pi_concurrent_host(tmp_path, multi_provider, lambda f: {"ok": True}, expect_error=True)
    err = frames[-1]
    assert err["type"] == "error"
    assert err["errorCode"] in {"upstream_5xx", "model_error"}
    assert err["retryable"] is True
    assert "sk-secret-fixture-key-99999" not in json.dumps(err)


def test_u3_usage_and_heartbeat_and_node_syntax(tmp_path, multi_provider):
    # 校验 run.mjs / workspace.mjs 语法无错误。
    for script in ("run.mjs", "workspace.mjs"):
        check = subprocess.run(["node", "--check", str(BASE_DIR / "agent_runtime" / script)], capture_output=True, text=True)
        assert check.returncode == 0, check.stderr

    multi_provider[2].append({"text": "心跳与用量测试完成", "delay_ms": 1300})
    frames, _ = _run_pi_concurrent_host(tmp_path, multi_provider, lambda f: {"ok": True}, heartbeatMs=1000)
    assert any(f["type"] == "heartbeat" for f in frames)
    usage = frames[-1]["usage"]
    assert usage["inputTokens"] >= 120 and usage["outputTokens"] >= 25 and usage["totalTokens"] >= 145


# ===========================================================================
# U4：4 类高频零幻觉确定性快路径 + 账号级目录 LRU/TTL 缓存
# ===========================================================================
def _make_tools(db, userid="admin"):
    uid = _uid(db, userid)
    p = build_principal(db.get(SysUser, uid))
    account = xiaoju_access.summary(db, p)
    tools = xiaoju_tools.XiaoJuTools(uid, allow_writes=False)
    return p, account, tools


def test_u4_fastpaths_all_four_categories_and_permissions(db, hikvision_test_scope):
    # (a) 我的待办与待审批聚合
    p_staff, acc_staff, tools_staff = _make_tools(db, "zengli")
    ans_todo = fastpaths.answer("查看我的待办和审批", [], p_staff, acc_staff, tools_staff)
    assert ans_todo and "我的待办与待审批汇总" in ans_todo
    assert any(r["operation_id"] == "notify.my_approvals" for r in tools_staff.business.results)

    # (b) 车辆管理本月概况与费用：管理员有权限获取真实回执，普通员工无权明确拒答且不泄密
    p_admin, acc_admin, tools_admin = _make_tools(db, "admin")
    ans_car = fastpaths.answer("查看本月车辆概况和费用", [], p_admin, acc_admin, tools_admin)
    assert ans_car and "车辆管理本月概况与费用" in ans_car and "expense_total" in ans_car
    assert any(r["operation_id"] == "vehicles.dashboard" for r in tools_admin.business.results)

    p_zeng, acc_zeng, tools_zeng = _make_tools(db, "zengli")
    ans_car_denied = fastpaths.answer("本月车辆费用概况", [], p_zeng, acc_zeng, tools_zeng)
    assert ans_car_denied and "未开通" in ans_car_denied
    assert not (tools_zeng._business and tools_zeng.business.results)

    # 含写动词或特定车牌应返回 None 交由 Pi 处理
    assert fastpaths.answer("登记粤A12345本月加油费用", [], p_admin, acc_admin, tools_admin) is None
    assert fastpaths.answer("查一下粤A12345本月车辆费用", [], p_admin, acc_admin, tools_admin) is None

    # (c) 运营重点项目进度/逾期排行
    p_admin2, acc_admin2, tools_admin2 = _make_tools(db, "admin")
    ans_ops = fastpaths.answer("查看运营重点项目逾期排行", [], p_admin2, acc_admin2, tools_admin2)
    assert ans_ops and ("运营项目进度与逾期排行" in ans_ops or "没有可见的运营项目" in ans_ops)
    assert any(r["operation_id"] == "operations.list_operations" for r in tools_admin2.business.results)

    # (d1) 本月 / 今日考勤异常快查（未导入时不误报零异常）
    p_admin3, acc_admin3, tools_admin3 = _make_tools(db, "admin")
    ans_att = fastpaths.answer("查一下本月考勤异常", [], p_admin3, acc_admin3, tools_admin3)
    assert ans_att and "考勤异常概览" in ans_att
    ans_att_denied = fastpaths.answer("查一下本月考勤异常", [], p_zeng, acc_zeng, tools_zeng)
    assert ans_att_denied and "未开通" in ans_att_denied

    # (d2) 海康视频巡检告警概览（有权查回执，无权明确拒绝）
    p_admin4, acc_admin4, tools_admin4 = _make_tools(db, "admin")
    ans_patrol = fastpaths.answer("查看海康巡检告警概览", [], p_admin4, acc_admin4, tools_admin4)
    assert ans_patrol and "海康视频巡检告警概览" in ans_patrol
    assert any(r["operation_id"] == "hikvision_monitor.dashboard" for r in tools_admin4.business.results)

    ans_patrol_denied = fastpaths.answer("查看海康巡检告警概览", [], p_zeng, acc_zeng, tools_zeng)
    assert ans_patrol_denied and ("未开通" in ans_patrol_denied or "无权" in ans_patrol_denied)


def test_u4_business_catalog_cache_hit_ttl_and_permission_invalidation(db, monkeypatch):
    uid = _uid(db, "zengli")
    user = db.get(SysUser, uid)
    p1 = build_principal(user)
    catalog.invalidate_catalog_cache()
    before = catalog.catalog_cache_stats()

    ops_first = catalog.available(p1, db)
    mid = catalog.catalog_cache_stats()
    assert mid["misses"] == before["misses"] + 1

    ops_second = catalog.available(p1, db)
    after_hit = catalog.catalog_cache_stats()
    assert after_hit["hits"] == mid["hits"] + 1
    assert set(ops_first) == set(ops_second)

    # 权限变化后 permission_revision 立即变化，缓存即刻失效并反映新权限。
    old_override = db.get(SysUserPermission, uid)
    try:
        if old_override:
            old_menus = list(old_override.menus)
            old_override.menus = sorted(set(old_menus) | {"flows"})
        else:
            db.add(SysUserPermission(
                user_id=uid,
                menus=sorted(p1.menus | {"flows"}),
                buttons=sorted(p1.buttons),
                data_scope=p1.data_scope,
            ))
        db.commit()
        db.expire(user, ["permission_override"])
        p2 = build_principal(user)
        ops_changed = catalog.available(p2, db)
        after_perm = catalog.catalog_cache_stats()
        assert after_perm["misses"] == after_hit["misses"] + 1
        assert "flows.workbench" in ops_changed and "flows.workbench" not in ops_first
    finally:
        if old_override:
            old_override.menus = old_menus
        else:
            added = db.get(SysUserPermission, uid)
            if added:
                db.delete(added)
        db.commit()
        db.expire(user, ["permission_override"])

    # TTL 过期后重新加载。
    monkeypatch.setattr(catalog, "CATALOG_CACHE_TTL_SECONDS", 0.01)
    time.sleep(0.02)
    p3 = build_principal(db.get(SysUser, uid))
    before_ttl = catalog.catalog_cache_stats()
    catalog.available(p3, db)
    assert catalog.catalog_cache_stats()["misses"] == before_ttl["misses"] + 1


# ===========================================================================
# U9：Docker 沙箱 v2.0 镜像定义 + 能力探针与 v1.3.0 优雅降级
# ===========================================================================
def test_u9_dockerfile_and_compose_v2_spec():
    dockerfile = (BASE_DIR / "agent_runtime/Dockerfile.workspace").read_text()
    for required in (
        "fonts-noto-cjk", "python3-pandas", "python3-numpy", "python3-matplotlib",
        "python3-pypdf", "python3-openpyxl", "python3-docx", "python3-pil", "python3-chardet",
        "python-pptx", "PyMuPDF", "pdfplumber", "PIP_INDEX_URL", "Noto Sans CJK SC",
        "axes.unicode_minus: False", "USER 10001:10001",
    ):
        assert required in dockerfile, f"Dockerfile.workspace 缺少 {required}"

    compose = (BASE_DIR.parent / "deploy/docker-compose.yml").read_text()
    assert "image: jucheng-xiaoju-workspace:2.0.0" in compose
    assert "PIP_INDEX_URL:" in compose


def test_u9_workspace_image_probe_and_graceful_fallback(monkeypatch):
    monkeypatch.setattr(settings, "assistant_sandbox_enabled", True)
    monkeypatch.setattr(settings, "assistant_sandbox_image", "jucheng-xiaoju-workspace:2.0.0")
    monkeypatch.setattr(workspace.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)

    # 场景 1：2.0.0 已构建
    monkeypatch.setattr(workspace, "_image_exists", lambda img: img == "jucheng-xiaoju-workspace:2.0.0")
    img, info = workspace.resolve_sandbox_image(force_refresh=True)
    assert img == "jucheng-xiaoju-workspace:2.0.0"
    assert info["fallback"] is False and info["image_present"] is True and info["cjk_fonts"] is True
    assert "pandas" in info["packages"] and "fonts-noto-cjk" in info["packages"]

    # 场景 2：2.0.0 未构建但 1.3.0 存在 -> 自动降级至 1.3.0
    monkeypatch.setattr(workspace, "_image_exists", lambda img: img == "jucheng-xiaoju-workspace:1.3.0")
    img2, info2 = workspace.resolve_sandbox_image(force_refresh=True)
    assert img2 == "jucheng-xiaoju-workspace:1.3.0"
    assert info2["fallback"] is True and info2["image_present"] is True and info2["cjk_fonts"] is False


# ===========================================================================
# U23：失败自愈与智能模型降级容错 + 确认单/写入副作用绝不盲目重放 + 扩展钩子
# ===========================================================================
def test_u23_auto_fallback_retry_on_upstream_5xx_without_side_effect(db, monkeypatch):
    uid = _uid(db, "admin")
    monkeypatch.setattr(settings, "assistant_models", "deepseek-v4.1-flash-1214,qwen3.8-max")
    monkeypatch.setattr(settings, "llm_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(settings, "assistant_fallback_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)

    task = service.create("总结一下今天的工作重点", [], uid, model="qwen3.8-max")
    seen_models = []
    original = subprocess.Popen

    fail_prog = (
        'import sys,json; init=json.loads(sys.stdin.readline());'
        'print(json.dumps({"type":"error","errorCode":"upstream_5xx","httpStatus":503,"retryable":True,"message":"主模型503"}),flush=True)'
    )
    ok_prog = (
        'import sys,json; init=json.loads(sys.stdin.readline());'
        'print(json.dumps({"type":"done","message":"备用引擎回答完成:"+init["model"],"turns":1,"usage":{"inputTokens":20,"outputTokens":10}}),flush=True)'
    )

    def fake_popen(*args, **kwargs):
        # 第一轮模拟主模型 503 失败，第二轮切备用模型成功。
        idx = len(seen_models)
        seen_models.append(idx)
        return original([sys.executable, "-c", fail_prog if idx == 0 else ok_prog], **kwargs)

    monkeypatch.setattr(service.subprocess, "Popen", fake_popen)
    service._run(service.task_root(), task["id"], "总结一下今天的工作重点", [], uid)

    actual = service.read(task["id"], uid)
    assert len(seen_models) == 2
    assert actual["state"] == "succeeded"
    assert actual["model"] == "deepseek-v4.1-flash-1214"
    assert "备用引擎回答完成:deepseek-v4.1-flash-1214" in actual["message"]
    assert actual["fallback"]["triggered"] is True
    assert actual["fallback"]["from_model"] == "qwen3.8-max"
    assert actual["fallback"]["to_model"] == "deepseek-v4.1-flash-1214"
    assert "主模型波动，已自动切换至备用引擎重试" in actual["thinking"]
    assert any(s["tool"] == "model_fallback" and "主模型波动，已自动切换至备用引擎重试" in s["label"] for s in actual["steps"])
    assert actual["metrics"]["fallback_from"] == "qwen3.8-max"
    assert actual["metrics"]["fallback_reason"] == "upstream_5xx"


def test_u23_never_replays_after_confirmation_or_write_side_effect(db, monkeypatch):
    uid = _uid(db, "admin")
    monkeypatch.setattr(settings, "assistant_models", "deepseek-v4.1-flash-1214,qwen3.8-max")
    monkeypatch.setattr(settings, "llm_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(settings, "assistant_fallback_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)

    task = service.create("帮我新建一张待确认工单并继续", [], uid, model="qwen3.8-max")
    attempts = []
    original = subprocess.Popen

    # 模拟已经执行了写入/确认工具，随后进程才报 503 错误 -> 绝不允许自动降级重放！
    prog_with_side_effect = (
        'import sys,json; sys.stdin.readline();'
        'print(json.dumps({"type":"tool_call","id":"c1","name":"execute_business_operation","args":{"operation_id":"receivables.record_receipt","request":{"body":{"reference":"XJ-U23-SIDE","received_on":"2026-10-20","amount":"100.00","payer":"测试","account":"测试","kind":"other"}}}}),flush=True);'
        'sys.stdin.readline();'
        'print(json.dumps({"type":"error","errorCode":"upstream_5xx","httpStatus":502,"retryable":True,"message":"after write"}),flush=True)'
    )

    def fake_popen(*args, **kwargs):
        attempts.append(1)
        return original([sys.executable, "-c", prog_with_side_effect], **kwargs)

    monkeypatch.setattr(service.subprocess, "Popen", fake_popen)
    service._run(service.task_root(), task["id"], "帮我新建一张待确认工单并继续", [], uid)
    actual = service.read(task["id"], uid)
    assert len(attempts) == 1, "已触发确认单或写入副作用后严禁自动重放！"
    assert not actual.get("fallback")


def test_u23_no_retry_on_scope_change_or_auth_error(db, monkeypatch):
    uid = _uid(db, "admin")
    monkeypatch.setattr(settings, "assistant_models", "deepseek-v4.1-flash-1214,qwen3.8-max")
    monkeypatch.setattr(settings, "llm_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(settings, "assistant_fallback_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)

    original = subprocess.Popen
    for code in ("scope_changed", "auth_error", "context_overflow"):
        task = service.create(f"检查不可重试错误 {code}", [], uid, model="qwen3.8-max")
        attempts = []
        prog = (
            f'import sys,json; sys.stdin.readline();'
            f'print(json.dumps({{"type":"error","errorCode":"{code}","retryable":False,"message":"non-retryable"}}),flush=True)'
        )
        monkeypatch.setattr(service.subprocess, "Popen", lambda *a, _p=prog, _att=attempts, **kw: (_att.append(1), original([sys.executable, "-c", _p], **kw))[1])
        service._run(service.task_root(), task["id"], f"检查不可重试错误 {code}", [], uid)
        actual = service.read(task["id"], uid)
        assert len(attempts) == 1 and not actual.get("fallback") and actual["state"] == "failed"


def test_extension_hooks_support_persona_memory_and_images(db, monkeypatch):
    uid = _uid(db, "admin")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)

    captured = {}

    def on_before_prompt(task, init_payload, principal, options):
        captured["persona_id"] = options.get("persona_id")
        captured["use_memory"] = options.get("use_memory")
        captured["images"] = options.get("images")
        init_payload["system"] += "\n[Hook Persona Injected]"
        return init_payload

    def on_after_complete(task, principal, options):
        captured["completed_state"] = task["state"]

    service.register_hook("before_prompt", on_before_prompt)
    service.register_hook("after_complete", on_after_complete)

    task = service.create(
        "检查当前状态", [], uid,
        persona_id="finance-analyst", use_memory=True, images=[{"id": "img-1", "mime": "image/png"}],
    )
    assert task["persona_id"] == "finance-analyst" and task["use_memory"] is True

    original = subprocess.Popen
    prog = (
        'import sys,json; init=json.loads(sys.stdin.readline());'
        'assert "[Hook Persona Injected]" in init["system"];'
        'assert init["images"][0]["id"] == "img-1";'
        'print(json.dumps({"type":"done","message":"钩子验证通过","turns":1,"usage":{"inputTokens":10,"outputTokens":5}}),flush=True)'
    )
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **kw: original([sys.executable, "-c", prog], **kw))
    service._run(service.task_root(), task["id"], "检查当前状态", [], uid)

    assert captured == {
        "persona_id": "finance-analyst",
        "use_memory": True,
        "images": [{"id": "img-1", "mime": "image/png"}],
        "completed_state": "succeeded",
    }
