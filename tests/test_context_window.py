import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.llm.context import ContextFrame, history_window
from app.memory.store import MemoryStore


def add_message(db, world, role, text, iso, meta=None):
    mid = MemoryStore(db, world).add_message('private:1', role, text, meta=meta)
    epoch = datetime.fromisoformat(iso).replace(tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
    db.execute('UPDATE messages SET iso=?,epoch=? WHERE id=?', (iso, epoch, mid))
    return mid


def receipt(db, key, iso, text, *, world='a', mid=None, state='complete', metadata=None):
    db.execute("INSERT INTO inbox(receipt_id,world_id,conversation_id,raw_text,metadata_json,received_at,state,message_id)"
               " VALUES(?,?,'private:1',?,?,?,?,?)", (key, world, text, json.dumps(metadata or {}), iso, state, mid))


def window(db, limit=30):
    return history_window(SimpleNamespace(db=db, world_id='a'), 'private:1', limit=limit,
                          receipts=['current'], timezone='Asia/Shanghai')


def test_latest_thirty_not_first_thirty_or_another_world(db):
    for index in range(40):
        add_message(db, 'a', 'user' if index % 2 == 0 else 'assistant', f'原文{index}', f'2026-11-03T20:{index:02d}:00')
    add_message(db, 'b', 'user', '其他人的秘密', '2026-11-03T22:00:00')
    receipt(db, 'current', '2026-11-04T10:00:00', '当前问题', state='processing')
    entries = window(db)
    assert [e.content for e in entries] == [f'原文{i}' for i in range(10, 40)]


def test_merged_receipts_expand_once_and_exclude_current_and_future(db):
    mid = add_message(db, 'a', 'user', '第一条\n第二条', '2026-11-03T23:00:02')
    receipt(db, 'old1', '2026-11-03T23:00:00', '第一条', mid=mid)
    receipt(db, 'old2', '2026-11-03T23:00:01', '第二条', mid=mid)
    aid = add_message(db, 'a', 'assistant', '嗯。\n听到了。', '2026-11-03T23:00:04',
                      meta={'delivered_bubbles': ['嗯。', '听到了。']})
    receipt(db, 'current', '2026-11-04T00:01:00', '现在的问题', state='processing')
    future = add_message(db, 'a', 'user', '之后才到', '2026-11-04T00:01:20')
    receipt(db, 'future', '2026-11-04T00:01:20', '之后才到', mid=future)
    entries = window(db)
    assert [e.content for e in entries] == ['第一条', '第二条', '嗯。', '听到了。']
    assert [e.message_id for e in entries] == [mid, mid, aid, aid]
    assert '2026-11-03' in entries[0].message()['content']


def test_failed_unlinked_input_is_retained_but_ignored_is_excluded(db):
    receipt(db, 'failed', '2026-11-03T22:00:00', '此前没有得到回复的话', state='failed')
    receipt(db, 'ignored', '2026-11-03T22:01:00', '不应进入', state='ignored')
    receipt(db, 'current', '2026-11-04T00:00:00', '现在的问题', state='processing')
    entries = window(db)
    assert len(entries) == 1 and entries[0].state == 'failed'


def test_old_assistant_metadata_is_cleaned_only_in_read_view(db):
    body = '嗯。\nAffection_signal: 1\nMemory_note: 内部'
    mid = add_message(db, 'a', 'assistant', body, '2026-11-03T22:00:00')
    receipt(db, 'current', '2026-11-04T00:00:00', '现在的问题')
    entry = window(db)[0]
    assert 'Affection_signal' not in entry.message()['content']
    assert db.scalar('SELECT content FROM messages WHERE id=?', (mid,)) == body


def test_media_description_survives_group_expansion(db):
    mid = add_message(db, 'a', 'user', '看看\n[图片]\n【图片识别】黄色黄瓜玩偶', '2026-11-03T22:00:02')
    receipt(db, 'a1', '2026-11-03T22:00:00', '看看', mid=mid)
    receipt(db, 'a2', '2026-11-03T22:00:01', '[图片]', mid=mid, metadata={'segment_types': ['image']})
    receipt(db, 'current', '2026-11-04T00:00:00', '现在的问题')
    entries = window(db)
    assert len(entries) == 2 and '黄色黄瓜玩偶' in entries[1].content
    assert entries[0].content == '看看'


def test_context_time_rules_and_pronoun_query(db):
    receipt(db, 'old', '2026-11-03T22:00:00', '明天去KFC吃鸡腿堡')
    receipt(db, 'current', '2026-11-04T12:00:00', '那个后来呢')
    frame = ContextFrame(datetime(2026, 11, 4, 12, tzinfo=ZoneInfo('Asia/Shanghai')), 'private:1', 'a', 30, window(db))
    assert 'KFC' in frame.query('那个后来呢')
    assert '归档日期不等于事件发生日期' in frame.render()
    assert frame.manifest()['history_count'] == 1


def test_media_followed_by_text_retains_recognition_on_last_original_message(db):
    mid = add_message(db, 'a', 'user', '[图片]\n看看这个\n【图片识别】黄色黄瓜玩偶', '2026-11-03T22:00:02')
    receipt(db, 'a1', '2026-11-03T22:00:00', '[图片]', mid=mid, metadata={'segment_types': ['image']})
    receipt(db, 'a2', '2026-11-03T22:00:01', '看看这个', mid=mid)
    receipt(db, 'current', '2026-11-04T00:00:00', '现在的问题')
    entries = window(db)
    assert len(entries) == 2 and entries[0].content == '[图片]'
    assert entries[1].content.startswith('看看这个') and '黄色黄瓜玩偶' in entries[1].content


def test_video_fallback_keeps_only_first_action_and_real_channels(db):
    bubbles = ["车开走了。", "他的围巾还在窗台上。"]
    add_message(db, "a", "assistant", "\n".join(bubbles), "2026-11-04T00:00:12",
                {"actual_channel": "mixed", "action": "转头看你", "delivered_bubbles": bubbles})
    receipt(db, "current", "2026-11-04T00:01:20", "刚才呢", state="processing")
    entries = window(db)
    assert [e.content for e in entries] == bubbles
    assert [e.delivery for e in entries] == ["voice", "text"]
    assert [e.action for e in entries] == ["转头看你", ""]
