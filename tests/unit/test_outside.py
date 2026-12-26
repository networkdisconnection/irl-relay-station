"""ctl status 說的「從外面看得到嗎」：Tunnel、Access、DNS 每一種設錯的樣子。"""
import unittest
from unittest import mock

import support  # noqa: F401  讓 relay 匯入得到
from relay import outside
from relay.conf import Conf

HOSTS = {'live_host': 'live.irl.test', 'admin_host': 'irl-admin.irl.test', 'node_host': 'hk1.irl.test', 'in_suffix': 'in.irl.test'}
GOOD = {'live.irl.test': (200, '', '{"name":"irl"}'), 'irl-admin.irl.test': (302, 'https://team.cloudflareaccess.com/cdn-cgi/access/login/x', '')}
DNS = {'live.irl.test': {'203.0.113.1'}, 'hk1.irl.test': {'198.51.100.1'}, 'check.in.irl.test': {'198.51.100.1'}}


class Outside(unittest.TestCase):
    def look(self, web=None, dns=None, twitch=True, **conf):
        web, dns = {**GOOD, **(web or {})}, {**DNS, **(dns or {})}
        with mock.patch.object(outside, 'ask', lambda host, path='/': web.get(host + path) or web[host]), mock.patch.object(outside, 'addresses', lambda host: dns.get(host, set())), \
                mock.patch.object(outside, 'speaks_rtmp', lambda url: twitch):
            return list(outside.look(Conf(**HOSTS, **conf)))

    def test_everything_is_set_up(self):
        self.assertEqual([ok for ok, _ in self.look()], [True] * 4)

    def test_each_mistake_is_named(self):
        for change, at, word in (({'web': {'live.irl.test': (0, '', 'gaierror')}}, 0, 'gaierror'), ({'web': {'live.irl.test': (502, '', '')}}, 0, '502'),
                                 ({'web': {'live.irl.test': (302, 'https://team.cloudflareaccess.com/x', '')}}, 0, 'live 不要加'),          # 不小心連使用者的網站也加了 Access
                                 ({'web': {'live.irl.test': (403, '', '')}}, 0, 'Bot Fight Mode'),
                                 ({'web': {'irl-admin.irl.test': (403, '', '')}}, 1, 'Access'), ({'dns': {'check.in.irl.test': set()}}, 2, 'CNAME'),
                                 ({'dns': {'hk1.irl.test': {'203.0.113.1'}, 'check.in.irl.test': {'203.0.113.1'}}}, 2, '灰雲'), ({'twitch': False}, 3, 'Twitch')):
            got = self.look(**change)
            self.assertEqual([ok for ok, _ in got], [i != at for i in range(4)], change)
            self.assertIn(word, got[at][1])
            self.assertNotRegex(' '.join(text for _, text in got), r'\d+\.\d+\.\d+\.\d+')

    def test_the_check_on_the_login_page(self):
        for human, ok, word in (',"human":"0x4key"', True, '登入頁有'), ('', False, './ctl turnstile'):       # 沒有的話：Secret Key 還沒貼上
            got = self.look(web={'live.irl.test/api/me': (401, '', '{"error":"login"%s}' % human)}, turnstile='0x4key')
            self.assertEqual([x for x, _ in got], [True, ok, True, True, True])
            self.assertIn(word, got[1][1])


if __name__ == '__main__':
    unittest.main()
