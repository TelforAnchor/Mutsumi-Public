"""本程序拥有的子进程收尾；取消协程也必须等待进程被回收。"""

from __future__ import annotations

import asyncio
import contextlib


async def reap_process(process: asyncio.subprocess.Process, *, timeout: float = 5.0) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    else:
        await process.wait()
