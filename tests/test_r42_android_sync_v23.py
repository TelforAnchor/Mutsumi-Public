"""Native v23 paired feedback, scene selection and photo delivery contracts."""

import re
from contextlib import closing
from pathlib import Path

import test_m4_moments as moments
from test_r41_feedback_dpo import _add_message

from app.memory.feedback import DEFECT_TAGS, FeedbackStore
from clients.sync.host import HostedChannels
from clients.sync.link import Link

context = moments.context
ANDROID = Path(__file__).resolve().parents[1] / "clients/android"


def test_paired_feedback_shares_web_keys_and_rejects_workers(context):
    root = context.settings.data_dir
    db = context.memory.db
    world = context.memory.world_id
    store = FeedbackStore(db, world)
    _add_message(db, role="user", content="花开了吗", world=world)
    mid = _add_message(db, role="assistant", content="还差一点。", world=world)
    event_id = "delivery-test"
    key = "ev:" + event_id
    body = {"event_id": event_id, "rating": "down", "defect_tags": ["sycophancy", "over_talk"],
            "ideal_rewrite": "还没。", "note": "可以再短些"}
    delete = "/feedback?event_id=" + event_id
    with closing(Link(root / "pair", root, "127.0.0.1", 0, cloud_brain_mode=True)) as link:
        channels = HostedChannels(context, link)
        channels.view = {"current": {"presence": "together"}}
        phone = moments._pair(link, "client")
        worker = moments._pair(link, "worker")

        def call(method, path="/feedback", data=None, status=200):
            return moments._tls(link, method, path, data, token=phone, status=status)

        for token in (worker, "", "unknown"):
            for method, path, payload in (("GET", "/feedback", None), ("POST", "/feedback", body),
                                          ("DELETE", delete, None)):
                moments._tls(link, method, path, payload, token=token, status=403)
        assert call("GET", "/status")["presence"] == "together"
        assert "presence" not in moments._tls(link, "GET", "/status", token=worker)
        call("PUT", status=405)
        call("POST", data=body, status=404)
        with link.control.transaction() as conn:
            link.control.append_in(conn, "user", {"role": "user", "text": "花开了吗"}, "done")
            link.control.append_in(conn, event_id, {"role": "assistant", "text": "还差一点。", "scene": "remote"}, "done")
        call("POST", data=dict(body, event_id="user"), status=404)
        for changes in ({"rating": "other"}, {"defect_tags": ["unknown"]}, {"note": "x" * 4001}):
            call("POST", data=dict(body, **changes), status=409)

        FeedbackStore(db, "other").upsert(message_key=key, rating="up")
        # A lock held by the test thread must not block the HTTPS handler thread.
        with link.lock:
            assert call("GET") == {"items": []}
            saved = call("POST", data=dict(body, message_id=1, scene="together", assistant_text="ignored"))["item"]
            assert saved == {"message_key": key, "message_id": mid, "rating": "down",
                             "defect_tags": body["defect_tags"], "ideal_rewrite": "还没。", "note": body["note"]}
            assert call("GET") == {"items": [saved]}
            item = store.get(key)
            assert item["scene"] == "remote" and item["user_text"] == "花开了吗"
            assert item["assistant_text"] == "还差一点。"
            updated = call("POST", data={"event_id": event_id, "rating": "up"})["item"]
            assert updated["rating"] == "up" and updated["defect_tags"] == [] and not updated["ideal_rewrite"]
            assert store.listing()["total"] == 1
            store.upsert(message_key=key, rating="down", note="来自网页")
            assert call("GET")["items"][0]["note"] == "来自网页"
            assert call("DELETE", delete)["ok"]
            call("DELETE", delete, status=404)
            assert call("GET") == {"items": []}
            assert FeedbackStore(db, "other").get(key)["rating"] == "up"


def test_native_v23_scene_feedback_and_photo_contracts():
    activity = (ANDROID / "CompanionActivity.java").read_text(encoding="utf-8")
    peer = (ANDROID / "Peer.java").read_text(encoding="utf-8")
    photo = (ANDROID / "PhotoActivity.java").read_text(encoding="utf-8")
    tags = activity.split("DEFECT_TAGS = {", 1)[1].split("};", 1)[0]
    assert re.findall(r'\{"(\w+)", "([^"]+)"\}', tags) == list(DEFECT_TAGS)
    assert 'String scene = "all"' in activity
    assert '"scene", sendScene()' in activity and 'body.put("scene_mode", "auto")' in activity
    assert 'boolean canRate = "assistant".equals' in activity
    assert 'json("/feedback", body)' in peer and '"/feedback?event_id="' in peer
    assert 'new InlinePicture(picKey' in activity and 'b.optString("picture_key"' in activity
    assert 'PhotoActivity.VIEW_PICTURE' in activity
    assert "ScaleGestureDetector" in photo and "onDoubleTap" in photo
