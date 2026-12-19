import asyncio
from datetime import datetime
from uuid import uuid4

import pytest

from app.config import Settings
from app.qq.models import IncomingMessage, text_segment
from app.services import build
from clients.sync.host import HostedChannels
from clients.sync.link import Link


@pytest.mark.asyncio
async def test_shared_engine_delivers_once_and_freezes_during_sync(tmp_path):
    settings=Settings(_env_file=None,data_dir=tmp_path,allowed_users=[812345],llm_chat_api_key="isolated",
                      debounce_seconds=0, typing_indicator_enabled=False)
    ctx=build(settings)
    link=Link(tmp_path/"client-pair",tmp_path,host="127.0.0.1",port=0)
    channels=HostedChannels(ctx,link)
    qq=[]
    async def record(user,segments):
        qq.append((user,segments))
        return len(qq)
    ctx.client.send_private_msg=record
    ctx.channels=channels
    from app.llm.client import ChatResult
    from app.qq.client import OneBotNotConnected
    async def answer(*args,**kwargs):
        return ChatResult(text='{"text":"刚看见。","emotion":"calm"}')
    ctx.models.chat=answer
    night=datetime(2026,11,29,3,10,tzinfo=ctx.clock.tz)
    ctx.clock.now=lambda:night
    channels.start()
    try:
        at=int(night.timestamp())
        first=str(uuid4())
        body={"role":"user","text":"验收文字","scene":"remote","at":at}
        job=link.begin("pc")
        link.control.enqueue(first,body)
        await asyncio.sleep(.45)
        assert not qq and not channels.acquire()
        link.control.complete(job["proof"],job["snapshot"]["id"])
        for _ in range(60):
            if ctx.memory.db.scalar("SELECT count(*) FROM sleeping_inputs"):
                break
            await asyncio.sleep(.1)
        assert not qq
        assert ctx.memory.db.scalar("SELECT count(*) FROM sleeping_inputs")==1
        ctx.clock.now=lambda:night.replace(hour=8)
        from app.companion.state import update
        update(ctx.memory, {"web_override": {"scene": "together", "location": "客厅",
               "until": night.replace(hour=9).isoformat()}}, source="web", now=ctx.clock.now())
        async def disconnected(*args):
            raise OneBotNotConnected("离线")
        ctx.client.send_private_msg = disconnected
        await ctx._job_wake_messages()
        events = link.control.tail(10)["events"]
        assert [e["body"]["scene"] for e in events if e["body"]["role"] == "assistant"] == ["together"]
        assert events[0]["body"]["scene"] == "remote" and events[0]["body"]["at"] == at
        assert not qq
        assert ctx.memory.db.scalar("SELECT count(*) FROM sleeping_inputs")==0
        with link.control.transaction() as db:
            assert db.execute("SELECT count(*) FROM deliveries WHERE channel='app' AND status='stored'").fetchone()[0]==1
            assert db.execute("SELECT count(*) FROM qq_outbox").fetchone()[0]==1
        ctx.client.send_private_msg=record
        ctx.client.transport._connected=True
        await channels.flush_qq_outbox()
        assert len(qq)==1 and qq[0][1][0]["data"]["text"]=="刚看见。"
        assert ctx.memory.db.scalar("SELECT count(*) FROM sleeping_inputs")==0
        with link.control.transaction() as db:
            assert db.execute("SELECT count(*) FROM deliveries WHERE status IN ('confirmed','stored')").fetchone()[0]==2
        ctx.settings.qq_channel_enabled=False
        daytime=int(ctx.clock.now().timestamp())
        other={**body,"text":"第二条验收文字","at":daytime}
        link.control.enqueue(str(uuid4()),other)
        for _ in range(60):
            with link.control.transaction() as db:
                if db.execute("SELECT count(*) FROM deliveries WHERE channel='app'").fetchone()[0]==2:
                    break
            await asyncio.sleep(.1)
        assert len(qq)==1
        ctx.settings.qq_channel_enabled=True
        ctx.settings.client_channel_enabled=False
        msg=IncomingMessage(876,812345,12,"private","来自测试 QQ 适配器",[text_segment("测试")],[],"",daytime)
        await channels.qq_message(msg)
        assert len(qq)==2
        with link.control.transaction() as db:
            assert db.execute("SELECT count(*) FROM deliveries WHERE channel='app'").fetchone()[0]==2
        ctx.settings.client_channel_enabled=True
        from PIL import Image
        sticker=settings.stickers_dir/"test.png"
        Image.new("RGB",(4,4),"green").save(sticker)
        import wave
        voice=settings.data_dir/"tts"/("voice-"+uuid4().hex+".wav")
        voice.parent.mkdir(exist_ok=True)
        with wave.open(str(voice),"wb") as w:
            w.setparams((1,2,8000,0,"NONE","not compressed"))
            w.writeframes(bytes(1600))
        assert await ctx.sender.companion_channels.deliver("sticker-fixture",812345,[{"type":"image","data":{"file":sticker.resolve().as_uri()}}])
        assert await channels.deliver("voice-fixture",812345,[{"type":"record","data":{"file":str(voice.resolve())}}])
        events={e["id"]:e["body"] for e in link.control.feed()}
        image=events["delivery-sticker-fixture"]["picture"]
        assert (tmp_path/"media/companion-pictures"/image).read_bytes()==sticker.read_bytes()
        assert link.voice_file(events["delivery-voice-fixture"]["voice"]).read_bytes()==voice.read_bytes()
        assert len(qq)==4

        from app.qq.client import OneBotDeliveryUncertain
        ctx.client.send_private_msg=disconnected
        marker=channels.wakeup_reply.set(False)
        try:
            payload=[{"type":"text","data":{"text":"测试补发"}}]
            assert await channels.deliver("outbox-fixture",812345,payload)<0
            assert channels.receipt("outbox-fixture")=={"app":"stored","qq":"queued"}
            async def interrupted(*args):
                raise OneBotDeliveryUncertain("发送后断开")
            ctx.client.send_private_msg=interrupted
            assert await channels.deliver("uncertain-fixture",812345,payload)<0
            assert channels.receipt("uncertain-fixture")=={"app":"stored","qq":"unknown"}
        finally:
            channels.wakeup_reply.reset(marker)
        ctx.client.send_private_msg=record
        ctx.settings.qq_channel_enabled=False
        await channels.flush_qq_outbox()
        assert len(qq)==4
        ctx.settings.qq_channel_enabled=True
        await channels.flush_qq_outbox()
        await channels.flush_qq_outbox()
        assert len(qq)==5
        assert channels.receipt("outbox-fixture")=={"app":"stored","qq":"confirmed"}
        assert len([e for e in link.control.feed() if e["id"]=="delivery-outbox-fixture"])==1

        # The Sunday sleep phase still covers 08:00. Exercise greeting once awake.
        ctx.clock.now=lambda:night.replace(hour=8, minute=45)
        ctx.settings.proactive_greet_daily=True
        assert channels.queue_open("together") == {"ok": True}
        assert channels.queue_open("remote") == {"ok": True}
        await channels.greet_open_chat()
        await channels.greet_open_chat()
        greetings = [e["body"] for e in link.control.feed() if e["body"]["text"] == "早。"]
        assert len(greetings) == 1 and greetings[0]["scene"] == "together"
        assert len(qq) == 5
    finally:
        await channels.stop()
        link.close()
        await ctx.llm_client.close()
        await ctx.memory.stop()
