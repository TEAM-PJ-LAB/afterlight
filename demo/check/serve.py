"""demo/dist를 아티팩트 페이지와 같은 보안 규칙(CSP)으로 띄운다: 스크립트는 Pyodide CDN에서 되지만 fetch는 자기 파일만.
    python demo/check/serve.py                      # http://127.0.0.1:8765/index.html
    python demo/check/serve.py --cdn-dir DIR        # 인터넷 없이: DIR(Pyodide 배포판)을 http://127.0.0.1:8766/ 에서 CDN처럼
"""
import argparse, functools, http.server, os, threading
DIST = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'dist')
ap = argparse.ArgumentParser(); ap.add_argument('--cdn-dir'); a = ap.parse_args()
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' https://cdn.jsdelivr.net/pyodide/ "
       "https://cdn.jsdelivr.net/npm/ http://127.0.0.1:8766/; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net/npm/; "
       "font-src https://cdn.jsdelivr.net/npm/ data:; img-src data: blob:; connect-src 'self' blob:; frame-src 'self'")


class Page(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Content-Security-Policy', CSP); super().end_headers()
    def log_message(self, *x): pass


class Cdn(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*'); super().end_headers()   # jsDelivr처럼
    def log_message(self, *x): pass


if a.cdn_dir:
    threading.Thread(target=http.server.ThreadingHTTPServer(('127.0.0.1', 8766), functools.partial(Cdn, directory=a.cdn_dir)).serve_forever, daemon=True).start()
print('http://127.0.0.1:8765/index.html', flush=True)
http.server.ThreadingHTTPServer(('127.0.0.1', 8765), functools.partial(Page, directory=DIST)).serve_forever()
