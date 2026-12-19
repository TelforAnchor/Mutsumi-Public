import io
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.companion import screenshot_study as study
from app.companion.learning import notes
from app.qq.models import ImageRef, IncomingMessage


@pytest.mark.parametrize(
    "text,expected",
    [
        ("发给你看看", ""),
        ("我不希望你精读截图", ""),
        ("我在精读这本书", ""),
        ("今天上精读课", ""),
        ("这张图希望你能仔细读一下", "read"),
        ("请精读刚才那张图", "read"),
        ("上次精读那张图还有哪里没懂？", "recall"),
        ("希望你深入了解刚才的截图", "read"),
    ],
)
def test_explicit_intent(text, expected):
    assert study.intent(text) == expected


def message(mid, text, *refs, reply=None):
    return IncomingMessage(mid, 123, 10, "private", text, [], list(refs), "测试", 0, reply_to=reply)


async def test_separate_notes_and_recovery(db, monkeypatch):
    stack = SimpleNamespace(db=db, world_id="default", clock=SimpleNamespace(now=datetime.now))
    images = []
    for color in ("red", "blue"):
        out = io.BytesIO()
        Image.new("RGB", (2, 2), color).save(out, format="PNG")
        images.append(out.getvalue())
    vision = SimpleNamespace(fetch_original=AsyncMock(return_value=images[1]), live_enabled=True)
    service = study.ScreenshotStudy(stack, vision, SimpleNamespace(usage=None))
    seen = []

    async def inspect(original, instruction, inputs):
        seen.append(original["data"])
        if len(seen) % 2:
            return {"title": "蓝图", "observed": ["蓝色"], "term": "色温：示例"}, {}
        return {"understood": ["蓝色常给人冷感"], "unclear": ["缺少拍摄参数"]}, {}

    monkeypatch.setattr(service, "inspect", inspect)
    lookup = AsyncMock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr(study, "research", lookup)
    a, b = ImageRef(file="a", source_message_id=31, item=0), ImageRef(file="b", source_message_id=31, item=1)
    assert await service.compose(message(31, "给你看", a, b)) == ""
    assert "2 张图" in await service.compose(message(31, "希望你精读", a, b))
    service.remember("private:123", 31, 0, images[0])
    text = await service.compose(message(31, "精读第二张", a, b))
    assert "此次未取得网页正文" in text
    assert lookup.await_args.args[1] == "色温"
    assert seen == [images[1], images[1]]
    assert await service.compose(message(31, "精读第二张", a, b)) == text
    assert await service.compose(message(32, "上次精读那张图哪里还没懂？", reply=31)) == text
    assert len(seen) == 2 and lookup.await_count == 1
    for mid in range(34, 44):
        service.remember("private:123", mid, 0, images[0])
    assert db.scalar("SELECT count(*) FROM screenshot_originals") == 7
    found = notes(stack, "蓝图", conversation="private:123")["screenshot_readings"]
    assert found[0]["observed"] == ["蓝色"] and not found[0]["web_sources"]
    assert not notes(stack, "蓝图", conversation="private:999")["screenshot_readings"]
    assert "未取得原图" in await service.compose(message(49, "请精读这张图", reply=29))
    assert vision.fetch_original.await_count == 1
