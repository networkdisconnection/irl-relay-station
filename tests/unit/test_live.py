"""直播狀態的判斷，只看數字。"""
import unittest

import support  # noqa: F401
from support import Conn, mock
from relay import live
from relay.live import Live, decide, takes
from relay.timeline import timeline


class Line:
    """一秒一秒餵給 Live。"""

    def __init__(self):
        self.live, self.t, self.rx, self.id, self.gaps, self.filled = Live(1, 'abc', 0.0), 0.0, 0, 'c1', 0, 0
        self.rtt, self.kind, self.wait, self.did = 40.0, 'srt', None, []

    def feed(self, seconds, kbps=None):
        """kbps=None 代表連線不見了；0 代表連線還在，但沒有資料。"""
        for _ in range(seconds):
            self.t += 1
            if kbps is None:
                self.did += self.live.feed(None, self.t)
                continue
            self.rx += kbps * 125
            packets = (self.gaps, self.filled, self.rx // 1316) if self.kind == 'srt' else None
            self.did += self.live.feed(Conn(self.kind, self.id, 'publish', 'live/abc', 'p1', False, self.rx, 0, self.rtt, packets, wait=self.wait), self.t)
        return self


def channel(**k):
    return {'hold': 0, 'mode': 'relay', 'solo': 0, 'air': 'off', 'auto': 1, 'tried': 1, 'air_at': 0, 'offair_min': 10, **k}


class Feeding(unittest.TestCase):
    def test_stop_and_lost_are_told_apart(self):
        a = Line().feed(1).feed(10, 5000).feed(1)
        self.assertEqual(a.did, ['on', 'stop'])
        b = Line().feed(1).feed(10, 5000).feed(9, 0).feed(1)
        self.assertEqual((b.did[0], b.did[-1]), ('on', 'lost'))

    def test_silent_after_four_seconds(self):
        a = Line().feed(1).feed(10, 5000).feed(3, 0)
        self.assertFalse(a.live.silent(a.t))
        a.feed(1, 0)
        self.assertTrue(a.live.silent(a.t))

    def test_weak_and_back(self):
        a = Line().feed(1).feed(10, 5000)
        a.rtt = 400.0
        a.feed(10, 500)
        self.assertEqual(a.did, ['on', 'weak'])
        a.feed(4, 1500)
        self.assertTrue(a.live.weak)
        a.feed(5, 1500)
        self.assertEqual(a.did, ['on', 'weak', 'fine'])

    def test_very_late_is_weak_too(self):
        """真的發生過：速度有 1.1 Mbps，延遲卻到 10 秒，30 秒內少了 800 個封包，畫面上還寫「直播順暢」。"""
        a = Line().feed(1).feed(10, 5000)
        a.rtt = 4000.0
        a.feed(2, 1100)
        self.assertFalse(a.live.weak)             # 一下子就好的不算
        a.feed(2, 1100)
        self.assertEqual(a.did, ['on', 'weak'])
        a.rtt = 2000.0
        a.feed(10, 1100)
        self.assertTrue(a.live.weak)
        a.rtt = 300.0
        a.feed(6, 1100)
        self.assertEqual(a.did, ['on', 'weak', 'fine'])

    def test_late_depends_on_the_setting_of_the_phone(self):
        """延遲目標設得越低，缺的封包越來不及重送，所以來回時間短一點就算訊號弱。"""
        for wait, fine, late in (None, 2400, 2500), (3000, 2400, 2500), (2000, 1600, 1700), (1000, 800, 850), (120, 800, 850), (8000, 2400, 2500):      # 太低或太高的，照 1 秒和 3 秒算
            with self.subTest(wait=wait):
                a = Line()
                a.wait = wait
                a.feed(1).feed(10, 5000)
                a.rtt = float(fine)
                self.assertEqual(a.feed(8, 5000).did, ['on'])
                a.rtt = float(late)
                self.assertEqual(a.feed(5, 5000).did, ['on', 'weak'])

    def test_short_dip_is_ignored(self):
        self.assertEqual(Line().feed(1).feed(10, 5000).feed(1, 200).feed(10, 5000).did, ['on'])

    def test_frozen_needs_a_good_line(self):
        self.assertIn('frozen', Line().feed(1).feed(30, 5000).feed(12, 300).did)
        a = Line().feed(1).feed(30, 5000)
        a.rtt = 900.0                             # 延遲很高：是訊號不好，不是相機停了
        self.assertNotIn('frozen', a.feed(12, 300).did)
        b = Line().feed(1)
        b.kind = 'rtmps'                          # 沒有延遲和掉包的數據，分不出來就不要亂猜
        self.assertNotIn('frozen', b.feed(30, 5000).feed(12, 300).did)

    def test_slow_line_is_not_a_frozen_camera(self):
        a = Line().feed(1).feed(30, 5000)
        a.rtt = 900.0
        a.feed(3, 2000)
        a.rtt = 50.0                              # App 自己把速度降下來之後，延遲就正常了
        self.assertNotIn('frozen', a.feed(15, 500).did)
        a.feed(20, 5000).feed(12, 300)            # 恢復之後，相機才真的停了
        self.assertIn('frozen', a.did)

    def test_too_fast(self):
        self.assertIn('toofast', Line().feed(1).feed(70, 12000).did)
        self.assertNotIn('toofast', Line().feed(1).feed(50, 12000).feed(20, 5000).did)

    def test_a_picture_that_waits_in_line(self):
        """真的發生過：網路變慢，封包一個都沒掉，只是在排隊。畫面晚了 39 秒，連線卻一直沒有斷。"""
        a = Line().feed(1).feed(10, 5000)
        a.rtt = 9900.0
        a.feed(30, 900)
        self.assertEqual(a.did, ['on', 'weak'])   # 差一點點的不算
        a.rtt = 10000.0
        a.feed(3, 900)
        self.assertEqual(a.did, ['on', 'weak'])   # 一下子就好的也不算
        a.feed(1, 900)
        self.assertEqual(a.did, ['on', 'weak', 'late'])
        a.feed(9, 900)
        self.assertEqual(a.did.count('late'), 1)
        a.feed(1, 900)
        self.assertEqual(a.did.count('late'), 2)  # 沒有踢掉，所以再踢一次

    def test_one_slow_moment_is_not_a_line(self):
        a = Line().feed(1).feed(10, 5000)
        for _ in range(5):
            a.rtt = 15000.0
            a.feed(3, 900)
            a.rtt = 9000.0
            a.feed(1, 900)
        self.assertNotIn('late', a.did)
        b = Line().feed(1)
        b.kind, b.rtt = 'rtmps', None             # 不知道走了多久，就不要亂猜
        self.assertNotIn('late', b.feed(60, 900).did)

    def test_cut_by_us_is_not_a_stop(self):
        """中繼站自己踢掉的：時間軸不用再說一次斷線，也不能當作人按了停止，不然兩分鐘就下播。"""
        a = Line().feed(1).feed(10, 5000)
        a.rtt = 20000.0
        a.feed(4, 900)
        a.live.cut = a.id                         # engine 踢掉的時候會記
        a.feed(1)
        self.assertEqual((a.did, a.live.how), (['on', 'weak', 'late'], 'lost'))
        a.id, a.rx, a.rtt = 'c2', 0, 40.0         # 手機連回來了。這一次是人按的
        a.feed(10, 5000).feed(1)
        self.assertEqual((a.did[3:], a.live.how), (['on', 'stop'], 'stop'))

    def test_traffic_is_counted_once(self):
        a = Line().feed(1).feed(10, 5000)
        self.assertEqual(a.live.rx, 10 * 5000 * 125)
        a.feed(1)
        a.rx, a.id = 0, 'c2'
        a.feed(5, 5000)
        self.assertEqual(a.live.rx, 15 * 5000 * 125)

    def test_restart_does_not_count_again(self):
        a = Line()                                # 程式一啟動，手機已經連著、傳了 9 GB
        a.rx = 9_000_000_000
        a.feed(3, 5000)
        self.assertEqual(a.live.rx, 2 * 5000 * 125)

    def test_new_connection_replaces_old_without_event(self):
        a = Line().feed(1).feed(5, 5000)
        a.rx, a.id = 0, 'c2'
        a.feed(5, 5000)
        self.assertEqual(a.did, ['on'])

    def test_packets_that_came_later_are_not_lost(self):
        a = Line().feed(1)
        for _ in range(60):                       # 每秒缺 20 個，其中 4 個到下一秒才補上
            a.gaps += 20
            a.filled = a.gaps - 4
            a.feed(1, 5000)
            self.assertEqual(a.live.lost, 0)
        self.assertAlmostEqual(a.live.loss, 4.2, delta=.1)          # 每秒收到 475 個，其中 20 個是重送才補上的
        a.filled = a.gaps
        self.assertEqual(a.feed(10, 5000).live.lost, 0)
        self.assertEqual(a.live.loss, 0)

    def test_packets_that_never_came_are_lost(self):
        a = Line().feed(1).feed(10, 5000).feed(4, 0)
        a.gaps, a.filled = 700, 100               # 斷了 4 秒，600 個來不及補
        self.assertEqual(a.feed(2, 5000).live.lost, 0)
        self.assertEqual(a.feed(3, 5000).live.lost, 600)
        a.rx = a.gaps = a.filled = 0              # 換了一條連線，接著算
        a.id = 'c2'
        self.assertEqual(a.feed(5, 5000).feed(2, 0).live.lost, 600)
        a.gaps = 5
        self.assertEqual(a.feed(5, 5000).live.lost, 605)
        a.feed(1)                                 # 手機不見了又回來：重新算
        a.rx, a.gaps, a.id = 0, 0, 'c3'
        self.assertEqual(a.feed(5, 5000).live.lost, 0)

    def test_steady_loss_that_never_comes_back(self):
        a = Line().feed(1)
        a.rtt = 900.0
        for _ in range(30):                       # 每秒缺 20 個，只補上 15 個
            a.gaps, a.filled = a.gaps + 20, a.filled + 15
            a.feed(1, 5000)
        self.assertGreater(a.live.lost, 80)

    def test_packets_in_the_wrong_order_are_not_lost(self):
        a = Line().feed(1)
        for _ in range(60):                       # 每秒有 200 個晚一點自己就到了，另外 15 個是重送補上的
            a.gaps, a.filled = a.gaps + 215, a.filled + 15
            a.feed(1, 5000)
        self.assertEqual(a.live.lost, 0)
        self.assertAlmostEqual(a.live.loss, 3.2, delta=.1)
        a.feed(4, 0)
        a.gaps += 600                             # 之後真的斷了一下：斷線前後幾秒亂序的會一起算進去，只多不少
        self.assertTrue(600 <= a.feed(5, 5000).live.lost < 600 + 4 * 215, a.live.lost)

    def test_the_computer_keeps_dropping(self):
        """電腦那一段斷線幾次：只看最近十分鐘，前後差幾秒的算同一次。手機自己斷線的不算。"""
        a, on = Line().feed(1).feed(5, 5000), [Conn('srt', 'r1', 'read', 'live/abc', 'o1', False, 0, 0)]

        def pull(conns, seconds, phone=5000, shown=True):
            for _ in range(seconds):
                a.feed(1, phone).live.saw_readers(conns, a.t, shown)
        pull(on, 30)
        pull([], 8)                               # OBS 沒有在拉了，手機好好的
        self.assertEqual(a.live.lately(a.t), 1)
        a.live.dropped(a.t)                       # OBS 送回來的畫面也斷了：同一次
        self.assertEqual(a.live.lately(a.t), 1)
        pull(on, 30)
        pull([], 1)
        self.assertEqual(a.live.lately(a.t), 1)   # 還不確定
        pull([], 2)
        self.assertEqual(a.live.lately(a.t), 2)
        pull(on, 30)
        pull([], 1)                               # 按了暫離，OBS 關掉手機的畫面：換了場景，晚一點點才知道
        pull([], 20, shown=False)
        pull([], 20)                              # 切回來的時候，還沒接上
        pull(on, 30)
        pull(on, 6, 0)                            # 手機沒有訊號，10 秒後連線結束，OBS 跟著沒有畫面
        pull([], 20, None)
        pull(on, 30)
        pull([], 20, None)                        # 手機按了停止
        self.assertEqual(a.live.lately(a.t), 2)
        a.live.rewired = a.t                      # 有人按了「重新連接畫面」：是我們踢的，等再久才接上都不算
        pull([], 12)
        pull(on, 30)
        self.assertEqual(a.live.lately(a.t), 2)
        pull([], 3)                               # 之後真的斷線，還是要算
        self.assertEqual(a.live.lately(a.t), 3)
        self.assertEqual(a.live.lately(a.t + 600), 0)

    def test_reader_traffic(self):
        live = Live(1, 'abc', 0.0)
        read = lambda tx: [Conn('srt', 'r1', 'read', 'live/abc', 'o1', False, 0, tx)]  # noqa: E731
        live.saw_readers(read(5000), 1.0)
        live.saw_readers(read(8000), 2.0)
        live.saw_forward(('forwarding', 1000), 0)
        live.saw_forward(('forwarding', 3000), 0)
        self.assertEqual(live.tx, 5000)

    def test_trying_again_is_not_yet_forwarding(self):
        live = Live(1, 'abc', 0.0)
        for t, state, sent, says in ((1, 'forwarding', 0, 'forwarding'),          # 第一次：還不知道會不會成功
                                     (3, 'error', 0, 'error'), (8, 'forwarding', 0, 'error'), (18, 'error', 0, 'error'),
                                     (23, 'forwarding', 3500, 'forwarding')):
            live.saw_forward((state, sent), t)
            self.assertEqual(live.forward, says, t)
            if says == 'error':
                self.assertEqual(live.forward_since, 3)      # 一直連不上，從第一次失敗算起


class Deciding(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        p = mock.patch.object(live, 'now', lambda: self.now)
        p.start()
        self.addCleanup(p.stop)

    def pushing(self, seconds=6):
        a = Line().feed(1).feed(seconds, 5000)
        a.live.tracks = support.GOOD
        a.live.good_at = a.t
        return a

    def ask(self, a, **k):
        return decide(channel(**k), a.live, None, a.t, 120, 0)

    def test_starts_by_itself(self):
        self.assertEqual(self.ask(self.pushing()), ('start', 'auto'))
        self.assertEqual(self.ask(self.pushing(2))[0], None)              # 還沒滿 3 秒

    def test_never_starts_when_not_allowed(self):
        for k in {'tried': 0}, {'auto': 0}, {'hold': 1}, {'mode': 'obs'}, {'air': 'on'}:
            self.assertEqual(self.ask(self.pushing(), **k)[0], None, k)
        a = self.pushing()
        a.live.tracks = {'H265': None, 'MPEG-4 Audio': None}
        self.assertEqual(self.ask(a)[0], None)
        a.live.tracks = {'H264': None}
        self.assertEqual(self.ask(a)[0], None)

    def test_what_each_way_takes(self):
        """只用手機：直接送到 Twitch，只能是 H.264。有電腦：OBS 會重新編碼，H.265 也可以。"""
        a = self.pushing()
        for tracks, relay, obs in (['H264', 'MPEG-4 Audio'], None, None), (['H265', 'MPEG-4 Audio'], 'codec', None), (['H264'], 'mute', 'mute'), (['H265'], 'codec', 'mute'), \
                (['MPEG-4 Audio'], 'codec', 'codec'), (['AV1', 'MPEG-4 Audio'], 'codec', 'codec'), (['H264', 'Opus'], 'mute', 'mute'), ([], None, None):
            a.live.tracks = dict.fromkeys(tracks)
            self.assertEqual([a.live.wrong(takes(m)) for m in ('relay', 'obs', 'via')], [relay, obs, obs], tracks)
            self.assertEqual(a.live.format_ok(), bool(tracks) and relay is None, tracks)

    def test_off_air_after_stop(self):
        a = self.pushing().feed(1)
        self.assertEqual(self.ask(a, air='on')[0], None)
        a.t += 119
        self.assertEqual(self.ask(a, air='on')[0], None)
        a.t += 1
        self.assertEqual(self.ask(a, air='on'), ('stop', 'stop'))

    def test_off_air_after_lost(self):
        a = self.pushing().feed(9, 0).feed(1)
        for minutes in 5, 10, 30:
            t, a.t = a.t, a.t + minutes * 60 - 1
            self.assertEqual(self.ask(a, air='on', offair_min=minutes)[0], None)
            a.t += 1
            self.assertEqual(self.ask(a, air='on', offair_min=minutes), ('stop', 'lost'))
            a.t = t

    def test_hold_is_released(self):
        a = self.pushing()
        self.assertEqual(self.ask(a, hold=1)[0], None)
        self.assertEqual(self.ask(a.feed(1), hold=1)[0], 'free')          # 手機停了
        b = self.pushing().feed(9, 0).feed(1)
        self.assertEqual(self.ask(b, hold=1)[0], None)                    # 只是斷訊，等等會自己連回來
        b.t += 601
        self.assertEqual(self.ask(b, hold=1)[0], 'free')

    def test_trial_ends_by_itself(self):
        a = self.pushing()
        self.assertEqual(self.ask(a, air='trial', air_at=1000)[0], None)
        self.assertEqual(self.ask(a, air='trial', air_at=1000 - 901), ('stop', 'over'))
        a.feed(16)                                # 手機停了，等 15 秒
        self.assertEqual(self.ask(a, air='trial', air_at=1000)[0], None)
        self.assertEqual(self.ask(a.feed(1), air='trial', air_at=1000), ('stop', 'over'))


class Timeline(unittest.TestCase):
    def test_same_kind_is_merged(self):
        got = timeline([(100, 'weak', {}), (120, 'fine', {}), (200, 'weak', {}), (230, 'fine', {}), (900, 'weak', {}), (910, 'fine', {})])
        self.assertEqual([(e['at'], e['to'], e['n'], e['secs']) for e in got], [(900, 910, 1, 10), (100, 230, 2, 50)])

    def test_lost_and_back_is_one_line(self):
        got = timeline([(10, 'on', {}), (100, 'lost', {}), (130, 'on', {})])
        self.assertEqual([(e['kind'], e['secs']) for e in got], [('lost', 30), ('on', 0)])

    def test_connecting_again_is_one_line(self):
        """因為畫面太晚而重新連線：到手機連回來為止。短時間內好幾次的話，合成一行。"""
        got = timeline([(10, 'on', {}), (100, 'late', {'secs': 12}), (115, 'on', {}), (200, 'late', {'secs': 11}), (220, 'on', {})])
        self.assertEqual([(x['kind'], x['n'], x['secs']) for x in got], [('late', 2, 35), ('on', 1, 0)])

    def test_still_going_on(self):
        self.assertEqual(timeline([(100, 'weak', {})])[0]['secs'], 0)


if __name__ == '__main__':
    unittest.main()
