from app.models import MeetingRecord


def test_shared_meeting_create_list_and_detail(client, login, db):
    created = client.post('/api/v1/meetings', headers=login('admin'), json={
        'title': '全员周会', 'visibility': 'company', 'summary': '统一录音、转写和行动项。',
        'action_items': [{'title': '整理共享权限', 'owner': '行政部'}],
    })
    assert created.status_code == 200
    row = created.json()['data']
    assert row['title'] == '全员周会' and row['visibility'] == 'company'
    listing = client.get('/api/v1/meetings', headers=login('admin'))
    assert listing.status_code == 200
    assert any(item['id'] == row['id'] for item in listing.json()['data']['items'])
    detail = client.get(f"/api/v1/meetings/{row['id']}", headers=login('admin'))
    assert detail.json()['data']['summary'] == '统一录音、转写和行动项。'


def test_meeting_visibility_is_enforced(client, login, db):
    created = client.post('/api/v1/meetings', headers=login('admin'), json={
        'title': '指定成员会议', 'visibility': 'selected', 'member_ids': [999999],
    })
    assert created.status_code == 200
    row = created.json()['data']
    other = client.get(f"/api/v1/meetings/{row['id']}", headers=login('caofang'))
    assert other.status_code in {403, 404}
