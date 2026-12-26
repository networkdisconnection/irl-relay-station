"""定時重複做一件事。做壞了只記錄，下一輪照常；同一個錯誤只記一次。"""
import asyncio
import inspect
import logging
import time
import traceback

log = logging.getLogger('loop')


def where(e):
    """錯誤的種類和程式的位置。不寫內容，因為內容可能有秘密。"""
    at = traceback.extract_tb(e.__traceback__)[-3:]
    return f"{type(e).__name__}（{' ← '.join(f'{f.name}:{f.lineno}' for f in reversed(at))}）"


async def every(seconds, work):
    last = None
    while True:
        t = time.monotonic()
        try:
            r = work()
            if inspect.isawaitable(r):
                await r
            if last:
                log.warning('%s 恢復正常', work.__name__)
            last = None
        except Exception as e:
            if where(e) != last:
                last = where(e)
                log.error('%s 失敗：%s', work.__name__, last)
        await asyncio.sleep(max(.05, seconds - (time.monotonic() - t)))
