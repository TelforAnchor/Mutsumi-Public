"""视频：摘要文案、拼图、QQ 文件获取、对话注入。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.video import VideoProcessor, VideoSummary, _contact_sheet


class TestSummary:
    def test_prompt_contains_all_parts(self) -> None:
        summary = VideoSummary(
            ok=True,
            duration=42,
            transcript="今天去吃火锅",
            tags="钢琴；像一段音乐",
            description="一口冒热气的锅",
        )
        text = summary.to_prompt()
        assert "42" in text
        assert "火锅" in text
        assert "钢琴" in text
        assert "锅" in text

    def test_contact_sheet_is_jpeg(self) -> None:
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (32, 32), (200, 10, 10)).save(buffer, format="JPEG")
        data = buffer.getvalue()

        sheet = _contact_sheet([data, data])

        assert sheet.startswith(b"\xff\xd8")


class TestFetch:
    def test_local_path_is_used(self, tmp_path) -> None:
        video = tmp_path / "a.mp4"
        video.write_bytes(b"mp4")
        processor = VideoProcessor(SimpleNamespace(data_dir=tmp_path), data_dir=tmp_path)

        path = asyncio.run(processor.fetch_qq_video(SimpleNamespace(), {"path": str(video)}))

        assert path == video



    def test_napcat_local_url_path_is_used(self, tmp_path) -> None:
        """NapCat 的 video.url 是本地缓存路径，不是 http。"""
        video = tmp_path / "cache.mp4"
        video.write_bytes(b"mp4")
        processor = VideoProcessor(SimpleNamespace(data_dir=tmp_path), data_dir=tmp_path)

        path = asyncio.run(
            processor.fetch_qq_video(SimpleNamespace(), {"file": "x.mp4", "url": str(video)})
        )

        assert path == video

    def test_missing_ffmpeg_reports_unavailable(self, tmp_path) -> None:
        processor = VideoProcessor(
            SimpleNamespace(ffmpeg_path=str(tmp_path / "no-ffmpeg"), data_dir=tmp_path)
        )
        assert processor.available() is False
        summary = asyncio.run(processor.summarize(tmp_path / "x.mp4"))
        assert summary.ok is False


class TestPrompt:
    def test_video_segment_becomes_prompt(self, tmp_path) -> None:
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage, Segment

        class FakeVideos:
            async def fetch_qq_video(self, _client, _data):
                return tmp_path / "v.mp4"

            async def summarize(self, _path):
                return VideoSummary(
                    ok=True, duration=10, transcript="视频里在唱歌", description="舞台和灯光"
                )

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.videos = FakeVideos()
        pipeline.asr = None
        pipeline.audio_tags = None
        pipeline.sender = SimpleNamespace(client=SimpleNamespace())
        pipeline.vision = None
        pipeline.stats = {}

        message = IncomingMessage(
            message_id=1, user_id=100, self_id=200, message_type="private",
            text="[视频]", segments=[Segment("video", {"file": "v.mp4"})],
            images=[], sender_name="小林", timestamp=0,
        )
        content = asyncio.run(pipeline._compose_user_content(message))

        assert "视频" in content
        assert "唱歌" in content
        assert "舞台" in content

    def test_segments_to_text_marks_video(self) -> None:
        from app.qq.models import Segment, segments_to_text

        assert segments_to_text([Segment("video", {})]) == "[视频]"


def test_record_segment_is_normalized_to_voice() -> None:
    from app.qq.models import parse_segments, segments_to_text

    segments = parse_segments([{"type": "record", "data": {"file": "a.silk"}}])

    assert segments[0].type == "voice"
    assert segments_to_text(segments) == "[语音]"

def test_high_frame_limit_reads_silent_video_in_ordered_batches(tmp_path):
    import shutil
    from pathlib import Path
    from subprocess import run

    import pytest

    from app.config import Settings

    settings = Settings(_env_file=None, data_dir=tmp_path)
    ffmpeg = shutil.which(settings.ffmpeg_path) or shutil.which("ffmpeg")
    ffprobe = shutil.which(settings.ffprobe_path) or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("需要 ffmpeg 和 ffprobe")
    settings.ffmpeg_path, settings.ffprobe_path = ffmpeg, ffprobe
    applied, rejected = settings.apply_config({"video_max_frames": 48})
    assert applied == ["video_max_frames"] and not rejected
    assert settings.apply_config({"video_max_frames": 49})[1]
    source = tmp_path / "silent.mp4"
    run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=96x64:rate=30",
         "-t", "4", "-c:v", "mpeg4", str(source)], check=True)
    sheets = []

    class Vision:
        async def describe_bytes(self, image, *, prompt):
            assert "时间先后" in prompt
            sheets.append(image)
            return SimpleNamespace(ok=True, description="时序观察")

    processor = VideoProcessor(settings, vision=Vision())
    summary = asyncio.run(processor.summarize(source))
    assert summary.ok and summary.frames == 48 and len(sheets) == 6
    assert "抽样画面 41–48" in summary.description
    assert not list(Path(tmp_path, "video").iterdir())
