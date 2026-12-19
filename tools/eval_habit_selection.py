"""用实际配置的模型验证筛选效果。只发送本文件的虚构场景，不读取用户记忆、不发 QQ 消息。"""
import asyncio
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from app.config import Settings
from app.config_store import ConfigStore
from app.llm.client import LLMClient
from app.llm.registry import ModelRegistry
from app.memory.habit_selection import SELECT


async def main():
    settings = Settings()
    with sqlite3.connect(settings.db_path.resolve().as_uri()+'?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        class Reader:
            query = db.execute
        ConfigStore(Reader()).apply_to(settings)
    options = [{'id':1, 'when':'他问起吉他练习中遇到的困难', 'tendency':'可以说说最难的那一段'},
               {'id':2, 'when':'他明确说睡前想听晚安', 'tendency':'如果愿意，用语音轻声说晚安'},
               {'id':3, 'when':'他主动分享做饭的小进展', 'tendency':'可以问一道具体的工序'}]
    cases = [('回复','那几小节的指法还会绊住你吗？',[1]), ('回复','明天几点下雨？',[]),
             ('回复','今天别发语音晚安，我还要写东西。',[]), ('主动联系','想接着告诉他上次问的那段吉他难点练得怎样了',[1]),
             ('回复','这回蒸蛋终于没塌！',[3]), ('回复','我在楼下听别人弹琴呢',[])]
    client = LLMClient()
    try:
        with TemporaryDirectory() as tmp:
            models = ModelRegistry(settings.model_copy(update={'data_dir':Path(tmp)}),client)
            slot = next(n for n in ('summarize','chat') if models.is_available(n))
            async def check(n,mode,text,want):
                ctx={'mode':mode,'topic':text,'prior':'','role':{'activity':'练琴','as_of':'2026-11-19T21:00:00+08:00'},'options':options}
                try:
                    r=await models.chat(slot,[{'role':'system','content':SELECT},{'role':'user','content':json.dumps(ctx,ensure_ascii=False)}],json_mode=True, temperature=0,max_tokens=400,retries=0,timeout=18)
                    actual=json.loads(r.text)['ids']
                    print(n, 'expected',want,'actual',actual,flush=True)
                    return actual==want
                except Exception as exc:
                    print(n, type(exc).__name__,getattr(exc,'status',None),flush=True)
                    return False
            results=await asyncio.gather(*(check(n,*case) for n,case in enumerate(cases,1)))
            print('matches:',sum(results),'/',len(cases))
            return all(results)
    finally:
        await client.close()


if __name__ == '__main__':
    raise SystemExit(0 if asyncio.run(main()) else 1)
