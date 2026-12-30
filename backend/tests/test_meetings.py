"""共享会议库端到端后端测试：覆盖录音分片、异步转写、AI整理、方案白板双向联动、人工审核、四模块归档与Anarlog同步。"""
from datetime import date
import json

from sqlalchemy import select

from app.models import (
    BizProject,
    BizProjectFeedback,
    BizProjectMilestone,
    KbChunk,
    KbDocument,
    MeetingRecord,
    OpsProject,
    OpsProjectProgress,
    OpsSchool,
    OpsTask,
    SysUser,
)
from app.services import anarlog_local, meeting_service


def test_shared_meeting_create_list_detail_and_visibility(client, login, db):
    created = client.post('/api/v1/meetings', headers=login('admin'), json={
        'title': '全员周会',
        'visibility': 'company',
        'summary': '统一录音、转写和行动项。',
        'action_items': [{'title': '整理共享权限', 'owner': '行政部'}],
    })
    assert created.status_code == 200
    row = created.json()['data']
    assert row['title'] == '全员周会' and row['visibility'] == 'company'
    assert row['review_status'] == 'pending_review'
    assert row['whiteboard']['nodes']

    listing = client.get('/api/v1/meetings', headers=login('admin'))
    assert listing.status_code == 200
    assert any(item['id'] == row['id'] for item in listing.json()['data']['items'])
    assert listing.json()['data']['stats']['total'] >= 1

    detail = client.get(f"/api/v1/meetings/{row['id']}", headers=login('admin'))
    assert detail.json()['data']['summary'] == '统一录音、转写和行动项。'

    secret = client.post('/api/v1/meetings', headers=login('admin'), json={
        'title': '指定成员机密会议', 'visibility': 'selected', 'member_ids': [999999],
    })
    assert secret.status_code == 200
    sec_id = secret.json()['data']['id']
    other = client.get(f'/api/v1/meetings/{sec_id}', headers=login('caofang'))
    assert other.status_code in {403, 404}


def test_chunked_cloud_recording_transcribe_and_audio_acl(client, login, db, monkeypatch):
    def fake_transcribe(audio_file_path, *, total_seconds_hint=0, on_progress=None):
        if on_progress:
            on_progress(50, 15.0, 30, 1)
        segs = [
            {'id': 'seg-1', 'start': 0.0, 'end': 14.5, 'speaker': '', 'text': '今天重点推进聚成数智智慧校园一期方案落地。'},
            {'id': 'seg-2', 'start': 14.5, 'end': 30.0, 'speaker': '', 'text': '本周五前完成硬件清单和验收排期确认。'},
        ]
        return meeting_service.format_segments_transcript(segs), segs, 30, ''

    monkeypatch.setattr(meeting_service, '_transcribe_audio_file', fake_transcribe)

    created = client.post('/api/v1/meetings', headers=login('admin'), json={
        'title': '智慧校园方案现场录音',
        'visibility': 'selected',
        'member_ids': [999999],
    })
    assert created.status_code == 200
    mid = created.json()['data']['id']

    # 1. 录音中分片自动保存云端
    c1 = client.post(
        f'/api/v1/meetings/{mid}/audio/chunk',
        headers=login('admin'),
        data={'session_id': 'rec_test_001', 'seq': '0', 'duration_seconds': '15'},
        files={'file': ('chunk0.webm', b'RIFF-chunk-zero-audio-data', 'audio/webm')},
    )
    assert c1.status_code == 200
    assert c1.json()['data']['chunks_count'] == 1

    c2 = client.post(
        f'/api/v1/meetings/{mid}/audio/chunk',
        headers=login('admin'),
        data={'session_id': 'rec_test_001', 'seq': '1', 'duration_seconds': '30'},
        files={'file': ('chunk1.webm', b'RIFF-chunk-one-audio-data', 'audio/webm')},
    )
    assert c2.status_code == 200
    assert c2.json()['data']['chunks_count'] == 2

    # 2. 停止录音合并云端分片并自动转写
    fin = client.post(
        f'/api/v1/meetings/{mid}/audio/finalize',
        headers=login('admin'),
        data={
            'session_id': 'rec_test_001',
            'filename': 'campus-plan.webm',
            'duration_seconds': '30',
            'auto_analyze': 'false',
            'bookmarks': json.dumps([{'time_seconds': 12, 'time_label': '00:12', 'note': '明确周五交付'}]),
        },
    )
    assert fin.status_code == 200
    data = fin.json()['data']
    assert data['audio'] is not None
    assert data['duration_seconds'] == 30
    assert data['transcription']['status'] == 'ready'
    assert len(data['transcript_segments']) == 2
    assert '智慧校园一期方案落地' in data['transcript']
    assert data['whiteboard']['nodes']

    # 3. 音频流访问权限严格隔离：有权限账号可读，无权限账号不可读
    stream_ok = client.get(f'/api/v1/meetings/{mid}/audio/stream', headers=login('admin'))
    assert stream_ok.status_code == 200
    assert b'RIFF-chunk-zero' in stream_ok.content

    stream_denied = client.get(f'/api/v1/meetings/{mid}/audio/stream', headers=login('caofang'))
    assert stream_denied.status_code in {403, 404}

    # 通过通用 /files 下载签名链接也必须校验会议权限
    dl_url = data['audio']['url']
    dl_denied = client.get(dl_url, headers=login('caofang'))
    assert dl_denied.status_code in {401, 403, 404}

    # 4. 支持一键重新转写
    re_tr = client.post(f'/api/v1/meetings/{mid}/retranscribe', headers=login('admin'))
    assert re_tr.status_code == 200
    assert re_tr.json()['data']['transcription']['status'] == 'ready'


def test_ai_analyze_whiteboard_bidir_review_and_four_module_archive(client, login, db, monkeypatch):
    from app.integration import llm

    admin_user = db.scalar(select(SysUser).where(SysUser.wecom_userid == 'admin'))
    ops_proj = db.scalar(select(OpsProject).limit(1))
    if not ops_proj:
        ops_proj = OpsProject(name='智慧校园试点运营', category='智慧校园', owner_id=admin_user.id, objective='推进试点学校运营')
        db.add(ops_proj)
        db.flush()
    school = db.scalar(select(OpsSchool).where(OpsSchool.project_id == ops_proj.id).limit(1))
    if not school:
        school = OpsSchool(project_id=ops_proj.id, name='实验中学', stage='pilot')
        db.add(school)
        db.flush()
    biz_proj = db.scalar(select(BizProject).where(BizProject.is_deleted.is_(False)).limit(1))
    db.commit()

    ai_payload = {
        'executive_conclusion': '确定实验中学智慧校园二期扩容方案，本周内锁定设备清单并启动实施。',
        'summary': '【会议背景与议题】评审实验中学二期方案。\n【关键讨论】确认网关升级与巡检流程。\n【最终结论】批准按分期交付方案推进。',
        'input_highlights': [
            {'title': '校方核心诉求', 'quote': '要求下月开学前完成全部教学楼巡检接入', 'evidence_ref': 'seg-1'},
        ],
        'insights': [
            {'title': '分期实施降本增效', 'detail': '优先部署主教学楼与宿舍区，二阶段补充操场点位', 'evidence_ref': 'seg-1'},
        ],
        'decisions': [
            {'title': '批准实验中学二期分期部署方案', 'detail': '预算控制在既有合同框架内', 'owner': admin_user.name, 'status': 'proposed', 'evidence_ref': 'seg-1'},
        ],
        'risks': [
            {'title': '海康设备供货周期存在波动', 'severity': 'high', 'mitigation': '提前锁定区域代理现货库存', 'evidence_ref': 'seg-2'},
        ],
        'action_items': [
            {
                'title': '输出实验中学二期设备采购清单',
                'detail': '核对单价、数量和交付排期',
                'owner': admin_user.name,
                'due_date': '2026-10-28',
                'priority': 'high',
                'archive_target': 'tasks',
                'evidence_ref': 'seg-2',
            },
            {
                'title': '沉淀二期标准化实施SOP',
                'detail': '整理进公司知识库供后续学校复用',
                'owner': admin_user.name,
                'due_date': '2026-10-30',
                'priority': 'medium',
                'archive_target': 'kb',
                'evidence_ref': 'seg-2',
            },
        ],
        'keywords': ['智慧校园', '二期扩容', '实验中学'],
    }
    monkeypatch.setattr(llm, 'enabled', lambda: True)
    monkeypatch.setattr(llm, 'complete', lambda *args, **kwargs: json.dumps(ai_payload, ensure_ascii=False))

    # 1. 创建会议并执行 AI 深度整理
    created = client.post('/api/v1/meetings', headers=login('admin'), json={
        'title': '实验中学智慧校园二期评审会',
        'visibility': 'company',
        'transcript_segments': [
            {'id': 'seg-1', 'start': 0, 'end': 45, 'text': '要求下月开学前完成全部教学楼巡检接入，按分期方案实施。'},
            {'id': 'seg-2', 'start': 45, 'end': 90, 'text': '注意海康供货周期，尽快输出设备采购清单和标准 SOP。'},
        ],
    })
    assert created.status_code == 200
    mid = created.json()['data']['id']

    analyzed = client.post(f'/api/v1/meetings/{mid}/analyze', headers=login('admin'))
    assert analyzed.status_code == 200
    m = analyzed.json()['data']
    assert m['review_status'] == 'pending_review'
    assert m['executive_conclusion'].startswith('确定实验中学')
    assert len(m['decisions']) == 1
    assert len(m['risks']) == 1
    assert len(m['action_items']) == 2
    assert m['action_items'][0]['owner_id'] == admin_user.id
    assert any(n['type'] == 'decision' for n in m['whiteboard']['nodes'])
    assert any(n['type'] == 'action' for n in m['whiteboard']['nodes'])

    # 2. 白板双向联动：在白板里新增一条决策、修改一条行动项并保存 -> 自动回写会议结构化字段
    wb = m['whiteboard']
    wb['nodes'].append({
        'id': 'wb-dec-extra',
        'type': 'decision',
        'title': '补充决策：同步建立每周二联合复盘机制',
        'content': '由项目经理主持并同步风险台账',
        'x': 688,
        'y': 380,
        'owner': admin_user.name,
        'status': 'proposed',
        'pinned': True,
    })
    for node in wb['nodes']:
        if node['type'] == 'action' and '设备采购清单' in node['title']:
            node['title'] = '输出实验中学二期最终设备采购清单（含备用机）'
    saved_wb = client.put(
        f'/api/v1/meetings/{mid}/whiteboard',
        headers=login('admin'),
        json={'whiteboard': wb, 'expected_revision': m['revision']},
    )
    assert saved_wb.status_code == 200
    m = saved_wb.json()['data']
    assert len(m['decisions']) == 2
    assert any('联合复盘机制' in d['title'] for d in m['decisions'])
    assert any('含备用机' in a['title'] for a in m['action_items'])

    # 3. 人工审核闭环：未审核通过前禁止归档
    blocked_archive = client.post(
        f'/api/v1/meetings/{mid}/archive',
        headers=login('admin'),
        json={'targets': ['kb']},
    )
    assert blocked_archive.status_code == 400

    # 驳回必须写明原因
    bad_reject = client.post(
        f'/api/v1/meetings/{mid}/review',
        headers=login('admin'),
        json={'action': 'reject', 'note': ''},
    )
    assert bad_reject.status_code == 400

    # 正式驳回 -> 修改 -> 审核通过
    rejected = client.post(
        f'/api/v1/meetings/{mid}/review',
        headers=login('admin'),
        json={'action': 'reject', 'note': '请补充备用机比例并核对截止日'},
    )
    assert rejected.status_code == 200
    assert rejected.json()['data']['review_status'] == 'rejected'

    edited = client.patch(
        f'/api/v1/meetings/{mid}',
        headers=login('admin'),
        json={'summary': m['summary'] + '\n【补充核对】备用机按 5% 配置。'},
    )
    assert edited.status_code == 200
    assert edited.json()['data']['review_status'] == 'pending_review'

    approved = client.post(
        f'/api/v1/meetings/{mid}/review',
        headers=login('admin'),
        json={'action': 'approve', 'note': '核对无误，同意按方案归档执行'},
    )
    assert approved.status_code == 200
    m = approved.json()['data']
    assert m['review_status'] == 'approved'
    assert len(m['review_logs']) == 2
    assert all(d['status'] == 'confirmed' for d in m['decisions'])

    # 4. 审核通过后，一键归档到任务、项目、知识库、运营四大真实模块
    opts = client.get('/api/v1/meetings/archive-options', headers=login('admin'))
    assert opts.status_code == 200
    assert opts.json()['data']['kb_categories']

    archive_body = {
        'targets': ['tasks', 'project', 'kb', 'operations'],
        'ops_project_id': ops_proj.id,
        'ops_school_id': school.id,
        'project_mode': 'existing' if biz_proj else 'create',
        'biz_project_id': biz_proj.id if biz_proj else None,
        'create_milestones': True,
        'new_project_name': '实验中学智慧校园二期项目',
        'new_project_customer': '实验中学',
        'kb_visibility': 'all',
    }
    archived = client.post(f'/api/v1/meetings/{mid}/archive', headers=login('admin'), json=archive_body)
    assert archived.status_code == 200, archived.text
    res_data = archived.json()['data']
    meeting_after = res_data['meeting']
    assert meeting_after['review_status'] == 'archived'
    created_modules = {r['module'] for r in res_data['created']}
    assert created_modules == {'tasks', 'project', 'kb', 'operations'}
    assert any(n['type'] == 'archive' for n in meeting_after['whiteboard']['nodes'])

    # 验证四个真实业务表落库成功
    db.expire_all()
    task_ids = [r['target_id'] for r in res_data['created'] if r['module'] == 'tasks']
    assert len(task_ids) == 2
    assert db.get(OpsTask, task_ids[0]) is not None

    kb_id = next(r['target_id'] for r in res_data['created'] if r['module'] == 'kb')
    kb_doc = db.get(KbDocument, kb_id)
    assert kb_doc is not None and kb_doc.status == 'published'
    assert db.scalar(select(KbChunk.id).where(KbChunk.doc_id == kb_id).limit(1)) is not None

    proj_fb_id = next(r['target_id'] for r in res_data['created'] if r['module'] == 'project' and r.get('kind') == 'feedback')
    assert db.get(BizProjectFeedback, proj_fb_id) is not None
    ms_ids = [r['target_id'] for r in res_data['created'] if r['module'] == 'project' and r.get('kind') == 'milestone']
    assert len(ms_ids) == 2 and db.get(BizProjectMilestone, ms_ids[0]) is not None

    ops_prog_id = next(r['target_id'] for r in res_data['created'] if r['module'] == 'operations' and '运营进展' in r['target_label'])
    assert db.get(OpsProjectProgress, ops_prog_id) is not None
    refreshed_school = db.get(OpsSchool, school.id)
    assert '会议归档' in (refreshed_school.next_action or '')

    # 幂等保护：再次归档任务与知识库不会重复创建垃圾任务
    archived_again = client.post(
        f'/api/v1/meetings/{mid}/archive',
        headers=login('admin'),
        json={'targets': ['tasks', 'kb'], 'ops_project_id': ops_proj.id},
    )
    assert archived_again.status_code == 200
    assert not [r for r in archived_again.json()['data']['created'] if r['module'] == 'tasks']
    assert next(r['target_id'] for r in archived_again.json()['data']['created'] if r['module'] == 'kb') == kb_id


def test_anarlog_local_and_cloud_sync_idempotency(client, login, db, monkeypatch):
    # 通道 A：本机直连同步（Mock anarlog_local）
    monkeypatch.setattr(anarlog_local, 'status', lambda: {
        'ok': True, 'available': True, 'host_access': True, 'binary': '/usr/local/bin/anarlog', 'message': '已就绪'
    })
    monkeypatch.setattr(anarlog_local, 'list_meetings', lambda **kw: {
        'ok': True,
        'available': True,
        'data': {
            'data': [
                {'id': 'al-1001', 'title': '客户交付对齐会', 'started_at': '2026-10-19T10:00:00+08:00', 'duration_seconds': 1800, 'summary': '对齐交付里程碑'},
            ]
        },
    })
    monkeypatch.setattr(anarlog_local, 'get_meeting', lambda mid: {
        'ok': True,
        'available': True,
        'data': {
            'id': mid,
            'title': '客户交付对齐会',
            'started_at': '2026-10-19T10:00:00+08:00',
            'duration_seconds': 1800,
            'summary': '确认一期验收清单与驻场安排',
            'action_items': [{'title': '提交验收清单给校方', 'owner': '项目经理'}],
        },
    })
    monkeypatch.setattr(anarlog_local, 'transcript', lambda mid, offset=0, limit=200: {
        'ok': True,
        'available': True,
        'data': {
            'data': [
                {'start': 0, 'end': 35, 'speaker': '张总', 'text': '大家先核对一期验收清单。'},
                {'start': 35, 'end': 78, 'speaker': '李工', 'text': '明天上午前完成所有点位联调。'},
            ],
            'pagination': {'next_offset': None},
        },
    })

    st = client.get('/api/v1/meetings/anarlog/status', headers=login('admin'))
    assert st.status_code == 200 and st.json()['data']['local_available'] is True

    loc = client.get('/api/v1/meetings/anarlog/local', headers=login('admin'))
    assert loc.status_code == 200
    assert loc.json()['data']['items'][0]['synced'] is False

    synced = client.post('/api/v1/meetings/anarlog/sync-local', headers=login('admin'), json={
        'meeting_ids': ['al-1001'], 'visibility': 'company',
    })
    assert synced.status_code == 200
    assert synced.json()['data']['created'] == 1
    assert '明天上午前完成所有点位联调' in synced.json()['data']['items'][0]['transcript']

    # 再次同步应幂等更新而非重复新建
    synced2 = client.post('/api/v1/meetings/anarlog/sync-local', headers=login('admin'), json={
        'meeting_ids': ['al-1001'], 'visibility': 'company',
    })
    assert synced2.status_code == 200
    assert synced2.json()['data']['created'] == 0 and synced2.json()['data']['updated'] == 1

    # 通道 B：云端通用导入推送 + 文件上传导入 + 同步脚本下载
    cloud_imp = client.post('/api/v1/meetings/anarlog/import', headers=login('admin'), json={
        'meetings': [
            {
                'id': 'al-cloud-9',
                'title': '异地远程同步会议',
                'summary': '通过客户端同步脚本推送上云',
                'transcript_segments': [{'start': 5, 'end': 25, 'speaker': '王经理', 'text': '云端同步链路已跑通'}],
            }
        ],
        'visibility': 'company',
    })
    assert cloud_imp.status_code == 200
    assert cloud_imp.json()['data']['created'] == 1

    md_bytes = '# 销售周会导出\n\n核心目标：冲刺四季度回款。\n\n## Transcript\n\n重点推进高意向学校签约。\n'.encode('utf-8')
    file_imp = client.post(
        '/api/v1/meetings/anarlog/import-file',
        headers=login('admin'),
        data={'visibility': 'company', 'auto_analyze': 'false'},
        files={'file': ('sales-weekly.md', md_bytes, 'text/markdown')},
    )
    assert file_imp.status_code == 200
    assert file_imp.json()['data']['created'] == 1

    script = client.get('/api/v1/meetings/anarlog/sync-script', headers=login('admin'))
    assert script.status_code == 200
    assert 'sync_anarlog_to_cloud' in script.text


def test_long_audio_streaming_transcribe_stability(tmp_path, monkeypatch):
    """长录音稳定性压测：用真实 ffmpeg 生成 150 秒音频，验证流式窗口读取、ffprobe 时长探测、进度上报与热词纠偏。"""
    import shutil
    import subprocess
    from app.services import xiaoju_voice

    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        return

    wav_path = tmp_path / 'long_meeting_150s.wav'
    proc = subprocess.run(
        ['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=150', '-ar', '16000', '-ac', '1', str(wav_path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0 and wav_path.is_file()
    assert 148 <= meeting_service.probe_audio_duration(wav_path) <= 152

    chunk_sizes = []
    progress_events = []

    monkeypatch.setattr(xiaoju_voice, 'available', lambda: True)

    def fake_speech(raw_pcm: bytes) -> str:
        chunk_sizes.append(len(raw_pcm))
        # 包含需纠偏的专有名词“聚城数智”“智慧小园”
        return f'聚城数智智慧小园第{len(chunk_sizes)}段讨论记录。'

    monkeypatch.setattr(xiaoju_voice, '_speech', fake_speech)

    text, segs, dur, err = meeting_service._transcribe_audio_file(
        wav_path,
        on_progress=lambda pct, proc_sec, total_sec, seg_cnt: progress_events.append((pct, round(proc_sec, 1), total_sec, seg_cnt)),
    )
    assert err == ''
    assert 148 <= dur <= 152
    assert len(segs) == 4  # 150s / 40s window -> 4 segments (40, 40, 40, 30)
    assert max(chunk_sizes) <= 16000 * 2 * 40 + 65536  # 严格限制单次内存窗口，不会一次性把整场录音塞进内存
    assert '聚成数智智慧校园' in text  # 业务热词纠偏生效
    assert segs[0]['start'] == 0.0 and segs[1]['start'] == 40.0 and segs[2]['start'] == 80.0
    assert progress_events and progress_events[-1][0] >= 80

