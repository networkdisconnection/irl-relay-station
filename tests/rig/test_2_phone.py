"""實驗，只放在 roam/2 分支：站長按下恢復之後，馬上連一次的手機會不會被拒絕。"""
import re
import time

from rig import WORK, User, admin, check, done, lost, relay, running, section, spawn, wait

running()
f, g = User(), User()
phone = f.phone()
wait(f.on_twitch)
rows = []


def once(before=lambda: None):
    global phone
    admin('bar', who=f.uid, reason='x')
    wait(lambda: not f.conn() and not f.on_twitch(), 15)
    lost(phone)
    time.sleep(3)
    size = (WORK / 'phones.log').stat().st_size
    before()
    t = time.time()
    admin('approve', who=f.uid)
    a = time.time()
    phone = f.phone()
    live = gone = on = None
    while time.time() - a < 10 and not on:
        if live is None and relay(f'/v3/config/paths/get/live/{f.code}'):
            live = round(time.time() - a, 2)
        if gone is None and phone.poll() is not None:
            gone = round(time.time() - a, 2)
        if f.on_twitch():
            on = round(time.time() - a, 2)
        time.sleep(.02)
    said = re.sub(r'srt://\S+', 'srt://…', (WORK / 'phones.log').read_bytes()[size:].decode(errors='replace')).strip().splitlines()
    print(f'   恢復花 {a - t:.2f} 秒；再過 {live} 秒設定換好；手機{f" {gone} 秒就放棄" if gone else "一直在送"}；上 Twitch：{on} 秒', '' if on else said[-2:], flush=True)
    rows.append((live, gone, on))
    if not on:                                # 下一次要從正常的狀態開始
        lost(phone)
        phone = f.phone()
        wait(f.on_twitch)


section('平常')
for _ in range(6):
    once()
section('剛好有別的設定在換')
for _ in range(3):
    once(lambda: [g.post('/api/me/settings', mode=m) for m in ('obs', 'relay')])
section('機器很忙')
for _ in range(12):
    spawn('python3', '-c', 'while True: pass', ns=())
for _ in range(6):
    once()
no = [r for r in rows if not r[2]]
check('沒接上的那幾次，都是手機先放棄，設定才換好', all(live and gone and gone < live + 1 for live, gone, _ in no), f'{len(rows)} 次裡有 {len(no)} 次沒接上')
done()
