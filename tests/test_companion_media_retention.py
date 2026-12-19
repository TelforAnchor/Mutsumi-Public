import json
from types import SimpleNamespace

from app import shared_media
from app.media_originals import KEEP_SECONDS, MediaOriginals
from app.qq.models import IncomingMessage, Segment


def test_one_copy_per_version_and_deadline(db,tmp_path):
    store = MediaOriginals(db)
    source = tmp_path / "user-owned.wav"
    source.write_bytes(b"version one")
    key = store.store(source, "audio", now=0)
    assert store.store(source, "audio", now=1) == key
    source.write_bytes(b"version two")
    other = store.store(source, "audio", now=300)
    assert key != other and len(list(store.root.iterdir())) == 2
    assert store.get(key, now=KEEP_SECONDS)
    assert store.prune(now=KEEP_SECONDS+1) == 1
    assert not store.get(key, now=KEEP_SECONDS+1)
    assert store.get(other, now=KEEP_SECONDS+1) and source.read_bytes() == b"version two"


async def test_review_at_day_14_then_forget_without_refetch(db,tmp_path,monkeypatch):
    service = shared_media.SharedMedia(SimpleNamespace(omni_note_reuse_seconds=1,omni_reply_focus=""),db,None,"test")
    source = tmp_path/"piece.wav"
    source.write_bytes(b"first performance")
    calls = []
    async def acquire(share,*a,**kwargs):
        calls.append("fetch")
        return source, "audio","附件",0,share.title
    async def perceive(*a,focus,**kwargs):
        calls.append("listen")
        detail = "余音很长" if "秒" in focus else "开头很轻"
        return dict(kind="音频",duration=100,start=0,end=100,notes=[dict(second=80 if "秒" in focus else 1, detail=detail)],calls=[])
    monkeypatch.setattr(shared_media,"acquire",acquire)
    monkeypatch.setattr(shared_media,"perceive",perceive)
    def message(mid,text,*,reply=None,file=None):
        seg = Segment("file",{"name":file}) if file else Segment("text",{"text":text})
        return IncomingMessage(mid,1,2,"private",text,[seg],[],"",0,reply_to=reply)
    await service.compose(message(1,"",file="月光（现场版）.wav"),None)
    original = db.query_one("SELECT digest,expires FROM media_originals")
    clock = original["expires"] - 86400
    monkeypatch.setattr(shared_media.time,"time",lambda:clock)
    for _i in range(2):
        answer = await service.compose(message(2,"第80秒呢？",reply=1),None)
        assert "余音很长" in answer
    assert calls == ["fetch","listen","listen"]
    assert db.scalar("SELECT expires FROM media_originals") == original["expires"]
    source.write_bytes(b"second performance")
    linked = await service.compose(message(3,"",file="月光（录音版）.wav"),None)
    assert "版本关系待确认" in linked and "月光（现场版）" in linked
    calls.clear()
    clock = original["expires"]
    service.originals.prune()
    answer = await service.compose(message(4,"第37秒是什么？",reply=1),None)
    assert "原件已经无法回看" in answer and not calls
    note=json.loads(db.scalar("SELECT content FROM shared_media_notes WHERE message_id=1"))
    assert [entry["detail"] for entry in note["notes"]]==["开头很轻","余音很长"]
    assert source.is_file() and db.scalar("SELECT count(*) FROM media_originals")==1
