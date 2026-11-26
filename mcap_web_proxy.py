#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mcap-web 反向代理 (IPv4 入口)
--------------------------------
问题: vinext dev (Cloudflare worker) 在 Windows 上只监听 IPv6 [::1]:3000，
      导致 http://127.0.0.1:3000 与局域网 IP 访问返回 502。
解决: 本代理监听 0.0.0.0:8080 (IPv4 全网卡)，将请求转发到 http://[::1]:3000。
      这样 http://localhost:8080 / http://127.0.0.1:8080 / http://<本机IP>:8080
      都能打开前端页面 (URL 模式与原 192.168.50.122:8080 一致)。
前端 JS 仍直连本机 127.0.0.1:8765 后端 (浏览器在本机时正常)。
注意: 仅转发 HTTP；vinext 的 HMR WebSocket 不代理 (不影响页面使用，仅无热更新)。
"""
import http.server
import urllib.request
import urllib.error
import socketserver

UPSTREAM = "http://[::1]:3000"
LISTEN_HOST = "0.0.0.0"
LISTEN_PORT = 8080

# 需要透传给后端的请求头 (保留), 其余代理相关头剔除
HOP_BY_HOP = {"host", "proxy-connection", "connection", "proxy-authenticate",
              "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade"}


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _proxy(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length else None
        fwd_headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP
        }
        url = UPSTREAM + self.path
        req = urllib.request.Request(url, data=body, method=self.command, headers=fwd_headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            self.send_response_only(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() in HOP_BY_HOP:
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            if data:
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            data = e.read()
            self.send_response_only(e.code, e.reason)
            for k, v in e.headers.items():
                if k.lower() in HOP_BY_HOP:
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            if data:
                self.wfile.write(data)
        except Exception as e:  # noqa: BLE001
            self.send_response_only(502, "Bad Gateway")
            msg = f"Proxy error: {e}".encode("utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(msg)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _proxy

    def log_message(self, *args):  # 静默日志
        pass


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    httpd = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), ProxyHandler)
    print(f"[mcap-web-proxy] listening on 0.0.0.0:{LISTEN_PORT} -> {UPSTREAM}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[mcap-web-proxy] stopped")
        httpd.shutdown()
