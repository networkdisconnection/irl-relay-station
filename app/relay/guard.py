"""從容器裡面確認隔離規則有沒有生效。跟 scripts/guard.sh 做同一件事。

有載入時，主機的 9 號埠會馬上回「不准」（guard.nft 特地寫的），而且連不到主機的 SSH。
"""
import asyncio
import errno
import logging
import socket
import struct
import time

log = logging.getLogger('guard')


def gateway():
    with open('/proc/net/route') as f:
        for line in f.readlines()[1:]:
            col = line.split()
            if col[1] == '00000000' and col[2] != '00000000':
                return socket.inet_ntoa(struct.pack('<L', int(col[2], 16)))
    return None


def _knock(host, port):
    with socket.socket() as s:
        s.settimeout(3)
        try:
            return s.connect_ex((host, port))
        except TimeoutError:
            return errno.ETIMEDOUT


def isolated():
    host = gateway()
    return bool(host) and _knock(host, 9) == errno.EHOSTUNREACH and _knock(host, 22) != 0


def require():
    """啟動前檢查。過不了就結束，Docker 會再啟動一次、再檢查一次。"""
    if isolated() or (time.sleep(1) or isolated()):
        return
    log.critical('隔離規則沒有生效，不啟動。請在主機上執行 ./ctl up')
    time.sleep(5)
    raise SystemExit(1)


async def watch():
    """執行中每分鐘再確認一次。規則不見了就讓整個程式結束。"""
    while True:
        await asyncio.sleep(60)
        if not await asyncio.to_thread(isolated) and not await asyncio.to_thread(isolated):
            log.critical('隔離規則不見了，結束')
            raise SystemExit(1)
