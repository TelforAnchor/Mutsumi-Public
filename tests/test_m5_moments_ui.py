"""Moments contracts for the Companion web page and native Android client."""

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "clients/android"
WEB = ROOT / "app/admin/companion.html"
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


class InlineScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and "src" not in dict(attrs):
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.scripts.append("".join(self.current))
            self.current = None


def test_web_moments_tab_and_feed_contract():
    html = WEB.read_text(encoding="utf-8")
    for marker in (
        'id="momentsTab"', '>空间<span id="momentsUnread"', 'aria-controls="momentsPane"',
        'id="momentsPane" aria-labelledby="momentsTitle" hidden', 'activeView === "moments"',
        'latestMomentSeq > lastSeenMomentSeq', 'localStorage.setItem(momentSeqKey',
        'updateMomentsNotice(s.moments_notice?.seq)', 'markMomentsSeen();',
        '"/api/moments/posts"', 'api(momentsPosts + "?limit=30")', 'api(momentsPosts, "POST"',
        'images_data, location, request_id:id', 'api(path, "DELETE")',
        'api(path + "/like", "POST"', 'api(path + "/comments", "POST"',
        'reply:target?.id ?? null', 'reply_to_id:task.reply', 'api(momentsComments + "/" + comment.id, "DELETE")',
        'post.reading_title || post.reading_url', 'openReading(post.reading_id)',
        'new URL(post.reading_url).protocol !== "https:"', 'zoomPicture(key, true)',
        'pictureUrl(key)', 'feed.insertBefore(card',
    ):
        assert marker in html


def test_web_companion_inline_scripts_parse():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to parse the companion JavaScript")
    page = InlineScripts()
    page.feed(WEB.read_text(encoding="utf-8"))
    assert page.scripts
    for script in page.scripts:
        result = subprocess.run(
            [node, "--check", "-"], input=script.encode("utf-8"), capture_output=True, timeout=10, check=False,
        )
        assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


def test_android_moments_transport_and_shared_notice():
    peer = (ANDROID / "Peer.java").read_text(encoding="utf-8")
    for marker in (
        'fetchMoments(int limit, long beforeId)', '"/moments?limit="', '"&before_id="',
        'createMoment(String text, JSONArray imageKeys, String location, String requestId)',
        'json("/moments", obj("text", text, "images", imageKeys, "location", location, "request_id", requestId))',
        'json("/moments/" + postId + "/like", new JSONObject())',
        'json("/moments/" + postId + "/comments"', '"reply_to_id", replyToId',
        'requestAt(activeEndpoint(), "/moments/" + postId, "DELETE", null)',
        'requestAt(activeEndpoint(), "/moments/comments/" + commentId, "DELETE", null)',
        'MOMENTS_NOTICE = "moments_notice"', 'saveMomentsNotice(status.optJSONObject(MOMENTS_NOTICE))',
        'putString(MOMENTS_NOTICE, notice.toString())',
    ):
        assert marker in peer


def test_android_moments_notification_routes_into_the_tab():
    activity = (ANDROID / "CompanionActivity.java").read_text(encoding="utf-8")
    service = (ANDROID / "LinkSessionService.java").read_text(encoding="utf-8")
    for marker in (
        'makePillButton("空间"', 'latestMomentSeq > seenMomentSeq', 'peer.latestMomentSeq()',
        'putLong(Peer.SEEN_MOMENT_SEQ, latestMomentSeq)', 'notifications.cancel(3)',
        'peer.fetchMoments(30, 0)', 'peer.uploadPicture(', 'peer.createMoment(value, keys, data.getString("place"), id)',
        'peer.toggleMomentLike(postId)', 'peer.addMomentComment(postId, value, replyToId, id)',
        'peer.deleteMomentPost(postId)', 'peer.deleteMomentComment(comment.optLong("id"))',
        'Intent.ACTION_OPEN_DOCUMENT', 'Intent.EXTRA_ALLOW_MULTIPLE',
        'viewPicture(key, moment)', 'openReadingShelf(readingId)',
    ):
        assert marker in activity
    on_create = activity.split("void onCreate(", 1)[1].split("void onNewIntent(", 1)[0]
    on_new_intent = activity.split("void onNewIntent(", 1)[1].split("void buildMomentsView(", 1)[0]
    assert '"moments".equals(getIntent().getStringExtra("open_tab"))' in on_create
    assert "setMomentsVisible(true)" in on_create
    assert 'setIntent(intent);' in on_new_intent
    assert '"moments".equals(intent.getStringExtra("open_tab"))' in on_new_intent
    assert "setMomentsVisible(true)" in on_new_intent
    assert not any(prefix in activity for prefix in (
        "给你发张图", "给你看这张合照", "一起看看这张图", "前几天你看的", "刚看了你那篇",
    ))

    for marker in (
        '"mutsumi-updates"', 'NotificationManager.IMPORTANCE_LOW', 'peer.momentsNotice()',
        'postUpdate(3,', '.setContentIntent(id == 3 ? openMoments : openApp)',
    ):
        assert marker in service
    assert re.search(
        r"Intent moments = new Intent\(this, CompanionActivity\.class\)\s*"
        r'\.addFlags\(Intent\.FLAG_ACTIVITY_SINGLE_TOP \| Intent\.FLAG_ACTIVITY_CLEAR_TOP\)\s*'
        r'\.putExtra\("open_tab", "moments"\);\s*'
        r'openMoments = PendingIntent\.getActivity\(this, 3, moments,',
        service,
    )


def test_android_director_release_version():
    manifest = ElementTree.parse(ANDROID / "AndroidManifest.xml").getroot()
    code = int(manifest.attrib[ANDROID_NS + "versionCode"])
    assert code >= 23
    assert manifest.attrib[ANDROID_NS + "versionName"] == f"0.1.{code}"
