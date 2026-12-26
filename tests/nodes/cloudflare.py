"""假的 Cloudflare：權威 DNS（UDP 5300）和 API（9000）。hk1、hk2 是 A 記錄，<頻道>.in 是 CNAME。每次改記錄印一行。"""
import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TTL, ZONE = 60, 'irl.test'
RECORDS = {f'hk1.{ZONE}': ('A', '127.0.0.2'), f'hk2.{ZONE}': ('A', '127.0.0.3'),
           f'aaa111.in.{ZONE}': ('CNAME', f'hk1.{ZONE}'), f'bbb222.in.{ZONE}': ('CNAME', f'hk2.{ZONE}')}


def encode(host):
    return b''.join(bytes([len(x)]) + x.encode() for x in host.split('.')) + b'\0'


def answer(query):
    """回答一個查詢。CNAME 會連指到的 A 記錄一起給。"""
    i, labels = 12, []
    while query[i]:
        labels.append(query[i + 1:i + 1 + query[i]].decode())
        i += query[i] + 1
    kind, host, out = struct.unpack('>H', query[i + 1:i + 3])[0], '.'.join(labels).lower(), []
    while host in RECORDS:
        what, value = RECORDS[host]
        if what == 'A' and kind != 1:          # 問 AAAA：沒有
            break
        data = encode(value) if what == 'CNAME' else socket.inet_aton(value)
        out.append(encode(host) + struct.pack('>HHIH', 5 if what == 'CNAME' else 1, 1, TTL, len(data)) + data)
        host = value
    return query[:2] + b'\x84\0' + query[4:6] + struct.pack('>H', len(out)) + b'\0\0\0\0' + query[12:i + 5] + b''.join(out)


def dns():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(('127.0.0.1', 5300))
    while True:
        query, who = s.recvfrom(512)
        s.sendto(answer(query), who)


class Api(BaseHTTPRequestHandler):
    def reply(self, result):
        body = json.dumps({'success': True, 'result': result}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def record(self, host):
        return {'id': host, 'name': host, 'type': RECORDS[host][0], 'content': RECORDS[host][1], 'ttl': TTL, 'proxied': False}

    def do_GET(self):
        self.reply([self.record(self.path.split('name=')[1])] if 'name=' in self.path else self.record(self.path.rsplit('/', 1)[1]))

    def do_PATCH(self):
        host, body = self.path.rsplit('/', 1)[1], json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        RECORDS[host] = RECORDS[host][0], body['content']
        print(time.time(), host, body['content'], flush=True)
        self.reply(self.record(host))

    def log_message(self, *args):
        pass


threading.Thread(target=dns, daemon=True).start()
ThreadingHTTPServer(('127.0.0.1', 9000), Api).serve_forever()
