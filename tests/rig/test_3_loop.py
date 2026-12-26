"""反覆斷線、換聲道、暫離、回來，看送到 Twitch 的連線會不會換。參數是輪數，每輪 4 次切換，約 20 秒。"""
import random
import sys
import time

from rig import User, check, done, flaws, lost, running, wait

running()
rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 6
f = User()
phone = f.phone()
wait(f.on_twitch)
line, changed = f.on_twitch(), 0


def same(what):
    global line, changed
    if f.on_twitch() != line:
        changed += 1
        print('   換了連線：', what, time.strftime('%H:%M:%S'), flush=True)
        time.sleep(8)
        wait(f.on_twitch)
        line = f.on_twitch()


for _ in range(rounds):
    lost(phone)
    wait(lambda: not f.online('out'))
    same('斷訊')
    time.sleep(random.uniform(.5, 4))
    phone = f.phone(random.choice(['stereo.ts', 'mono.ts']))
    wait(lambda: f.online('out'))
    same('重連')
    f.do('away')
    wait(lambda: not f.online('out'))
    same('暫離')
    time.sleep(random.uniform(.5, 4))
    f.do('back')
    wait(lambda: f.online('out'))
    time.sleep(.6)
    same('回來')
lost(phone)
f.leave()
tapes, bad = flaws(f)
print(f'   觀眾收到的，解不開的地方 {len(bad)} 個（{tapes} 個檔案）', *bad[:5], sep='\n      ')
check(f'{rounds * 4} 次切換，Twitch 的連線沒換過', changed == 0, f'換了 {changed} 次')
done()
