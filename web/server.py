"""本机静态对话页。只提供页面文件，不代理模型服务。

HTTP 默认监听 0.0.0.0。同一端口的 UDP 也回答 STUN Binding，
让局域网浏览器拿到自己的可达地址，而不是 .local 别名。
"""

from __future__ import annotations

import binascii
import json
import os
import socket
import struct
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ALLOWED = {"/index.html", "/app.js"}
STUN_MAGIC = 0x2112A442
STUN_FINGERPRINT_XOR = 0x5354554E


def stun_binding_response(data: bytes, addr: tuple[str, int]) -> bytes | None:
    """把 Binding 请求答成 XOR-MAPPED-ADDRESS。其他报文忽略。"""
    if len(data) < 20:
        return None
    msg_type, _msg_len, magic, txid = struct.unpack("!HHI12s", data[:20])
    if msg_type != 0x0001 or magic != STUN_MAGIC:
        return None
    ip, port = addr[0], addr[1]
    try:
        packed_ip = socket.inet_aton(ip)
    except OSError:
        return None
    xor_port = port ^ (STUN_MAGIC >> 16)
    xor_ip = struct.unpack("!I", packed_ip)[0] ^ STUN_MAGIC
    attribute = struct.pack("!HHBBHI", 0x0020, 8, 0, 0x01, xor_port, xor_ip)
    header = struct.pack("!HHI12s", 0x0101, len(attribute) + 8, STUN_MAGIC, txid)
    message = header + attribute
    fingerprint = binascii.crc32(message) & 0xFFFFFFFF ^ STUN_FINGERPRINT_XOR
    return message + struct.pack("!HHI", 0x8028, 4, fingerprint)


def serve_stun(host: str, port: int) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((host, port))
    except OSError as exc:
        print(f"本机 STUN 无法监听 udp {host}:{port}：{exc}", file=sys.stderr)
        return
    print(f"本机 STUN udp://{host}:{port}", flush=True)
    while True:
        try:
            data, addr = sock.recvfrom(2048)
        except OSError:
            return
        response = stun_binding_response(data, addr)
        if response:
            try:
                sock.sendto(response, addr)
            except OSError:
                continue


def route_ipv4() -> str:
    """给 STUN 用的非回环地址。Firefox 会忽略绑在 127.0.0.1 上的 STUN。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        sock.close()
    if ip.startswith("127."):
        return ""
    return ip


class DialoguePageHandler(SimpleHTTPRequestHandler):
    port = 8105

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/ice.json":
            request_host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if request_host in ("", "127.0.0.1", "localhost", "0.0.0.0"):
                stun_host = route_ipv4()
            else:
                stun_host = request_host
            payload = json.dumps(
                {"stun": f"stun:{stun_host}:{self.port}" if stun_host else ""}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if path == "/":
            path = "/index.html"
        if path not in ALLOWED:
            self.send_error(404, "Not Found")
            return
        self.path = path
        super().do_GET()

    def do_HEAD(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/":
            path = "/index.html"
        if path not in ALLOWED:
            self.send_error(404, "Not Found")
            return
        self.path = path
        super().do_HEAD()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main() -> None:
    host = os.environ.get("WEB_HOST", "0.0.0.0")
    port = int(os.environ.get("WEB_PORT", "8105"))
    DialoguePageHandler.port = port
    handler = partial(DialoguePageHandler, directory=str(ROOT))
    try:
        server = ThreadingHTTPServer((host, port), handler)
    except OSError as exc:
        print(f"对话页无法监听 {host}:{port}：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    threading.Thread(target=serve_stun, args=("0.0.0.0", port), name="stun", daemon=True).start()
    print(f"对话页 http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
