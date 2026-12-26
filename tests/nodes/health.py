"""一台機器的健康檢查：它的 MediaMTX 有回應才回 200。參數是那台的位址。"""
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ADDRESS = sys.argv[1]


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            urllib.request.urlopen(f'http://{ADDRESS}:9997/v3/paths/list', timeout=2).close()
            code, body = 200, b'{"name":"irl"}'
        except OSError:
            code, body = 503, b''
        self.send_response(code)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


ThreadingHTTPServer((ADDRESS, 9100), Health).serve_forever()
