"""Server cầu nối giữa extension Chrome và Python.

    python bridge.py serve                       # WebSocket 127.0.0.1:8765 (extension) + điều khiển HTTP 127.0.0.1:8766
    python bridge.py call page_info              # gọi 1 lệnh qua cổng điều khiển
    python bridge.py call click '{"selector": "#signup-button"}'

Giao thức với extension: hello{token,tab_id,origin,window} -> ready; request{id,operation,args,expires_at_ms} <-> response{id,ok,result|error}.
Token lấy từ file .token (hoặc biến môi trường BRIDGE_TOKEN). Mỗi cửa sổ Chrome là một client; chọn bằng trường "client" (xem op status).
"""
import asyncio
import base64
import hmac
import json
import os
import secrets
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from websockets.asyncio.server import serve

HERE = os.path.dirname(os.path.abspath(__file__))
WS_PORT = int(os.environ.get("BRIDGE_PORT", "8765"))
CTL_PORT = int(os.environ.get("BRIDGE_CTL_PORT", "8766"))
DEADLINE = 15
MAX_CLIENTS = 16  # số cửa sổ Chrome tối đa nối cùng lúc
OPS = {"page_info", "get_dom", "query_elements", "fill_form", "click", "select_option", "navigate", "screenshot"}


def load_token():
    token = os.environ.get("BRIDGE_TOKEN")
    if not token:
        token = open(os.path.join(HERE, ".token"), encoding="utf-8").read().strip()
    if len(token) < 32:
        raise RuntimeError("Token phải dài ít nhất 32 ký tự")
    return token


class Bridge:
    """Server WebSocket chờ extension, chạy trong một thread nền; các hàm gọi là đồng bộ."""

    def __init__(self, token=None, port=WS_PORT):
        self.token = token or load_token()
        self.port = port
        self.clients = {}  # id -> {"ws", "tab", "window"}: mỗi cửa sổ Chrome có extension riêng nối vào
        self.pending = {}  # rid -> (future, client id)
        self.loop = None
        self._thread = None
        self._started = threading.Event()
        self._stop = None

    @property
    def tab(self):
        return next((c["tab"] for c in self.clients.values()), None)

    def client_list(self):
        return [{"id": cid, "tab": c["tab"], "window": c["window"]} for cid, c in self.clients.items()]

    def _pick(self, client):
        """client: id của client; None thì chỉ được phép khi đang có đúng một client."""
        if client is None:
            if len(self.clients) == 1:
                return next(iter(self.clients))
            raise RuntimeError("Có %d cửa sổ đang kết nối, phải chỉ rõ client (xem status)" % len(self.clients)
                               if self.clients else "Chưa có extension kết nối")
        if client not in self.clients:
            raise RuntimeError("Không có client %s" % client)
        return client

    # ---------- vòng đời ----------
    def _run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

        async def main():
            self._stop = asyncio.get_running_loop().create_future()
            async with serve(self._handler, "127.0.0.1", self.port, max_size=6_000_000):
                self._started.set()
                await self._stop

        self.loop.run_until_complete(main())

    # ---------- nhận kết nối từ extension ----------
    async def _handler(self, ws):
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 10))
            ok = (isinstance(hello, dict) and hello.get("type") == "hello"
                  and isinstance(hello.get("token"), str)
                  and hmac.compare_digest(hello["token"], self.token)
                  and isinstance(hello.get("origin"), str)
                  and isinstance(hello.get("tab_id"), int) and not isinstance(hello.get("tab_id"), bool))
            if not ok:
                await ws.close(1008, "Unauthorized")
                return
            if len(self.clients) >= MAX_CLIENTS:
                await ws.close(1008, "Too many clients")
                return
            win = hello.get("window") if isinstance(hello.get("window"), dict) else None
            cid = secrets.token_hex(4)
            self.clients[cid] = {"ws": ws, "tab": hello["tab_id"], "window": win}
            await ws.send(json.dumps({"type": "ready"}))
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "ping":
                    await ws.send('{"type":"pong"}')
                elif msg.get("type") == "response" and isinstance(msg.get("id"), str):
                    entry = self.pending.get(msg["id"])
                    fut = entry[0] if entry else None
                    if fut and not fut.done():
                        if msg.get("ok") is True:
                            fut.set_result(msg.get("result"))
                        else:
                            fut.set_exception(RuntimeError(str(msg.get("error", "Extension error"))[:500]))
        except Exception as exc:
            print("[bridge] kết nối đóng:", type(exc).__name__, file=sys.stderr)
        finally:
            gone = [cid for cid, c in self.clients.items() if c["ws"] is ws]
            for cid in gone:
                del self.clients[cid]
                for fut, owner in list(self.pending.values()):
                    if owner == cid and not fut.done():
                        fut.set_exception(RuntimeError("Extension disconnected"))

    # ---------- gọi lệnh ----------
    async def _request(self, op, args, client=None):
        cid = self._pick(client)
        ws = self.clients[cid]["ws"]
        if len(self.pending) >= 8:
            raise RuntimeError("Quá nhiều request đang chờ")
        rid = secrets.token_hex(16)
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = (fut, cid)
        try:
            await ws.send(json.dumps({"type": "request", "id": rid, "operation": op, "args": args,
                                      "expires_at_ms": int(time.time() * 1000) + DEADLINE * 1000}))
            return await asyncio.wait_for(fut, DEADLINE)
        finally:
            self.pending.pop(rid, None)

    def call(self, op, **args):
        client = args.pop("client", None)  # id client (xem status); bỏ trống khi chỉ có một cửa sổ
        if op not in OPS:
            raise ValueError("Thao tác không được hỗ trợ: %s" % op)
        if op == "navigate":
            url = args.get("url", "")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                raise ValueError("navigate chỉ hỗ trợ http(s)")
        if op == "screenshot":
            args.setdefault("format", "jpeg")
            args.setdefault("quality", 80)
        path = args.pop("path", None) if op == "screenshot" else None
        fut = asyncio.run_coroutine_threadsafe(self._request(op, args, client), self.loop)
        result = fut.result(DEADLINE + 5)
        if op == "screenshot":
            data = base64.b64decode(result["data_url"].split(",", 1)[1], validate=True)
            if path:
                open(path, "wb").write(data)
                return {"saved": path, "bytes": len(data)}
            return {"bytes": len(data)}
        return result


# ---------- chế độ serve: giữ kết nối + cổng điều khiển cục bộ ----------
def serve_forever():
    b = Bridge()
    b._thread = threading.Thread(target=b._run, daemon=True)
    b._thread.start()
    b._started.wait(10)
    token = b.token

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get("X-Bridge-Token", ""), token):
                return self._send(403, {"ok": False, "error": "token sai"})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                if req["op"] == "status":
                    return self._send(200, {"ok": True, "result": {"connected": bool(b.clients), "tab": b.tab,
                                                                    "clients": b.client_list()}})
                args = dict(req.get("args", {}))
                if req.get("client"):
                    args["client"] = req["client"]
                self._send(200, {"ok": True, "result": b.call(req["op"], **args)})
            except Exception as exc:
                self._send(200, {"ok": False, "error": str(exc)[:500]})

    srv = ThreadingHTTPServer(("127.0.0.1", CTL_PORT), H)
    print("[bridge] WebSocket 127.0.0.1:%d | điều khiển 127.0.0.1:%d | Ctrl+C để thoát" % (WS_PORT, CTL_PORT), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def ctl(op, args=None, client=None):
    req = urllib.request.Request("http://127.0.0.1:%d/" % CTL_PORT, method="POST",
                                 data=json.dumps({"op": op, "args": args or {}, "client": client}).encode("utf-8"),
                                 headers={"X-Bridge-Token": load_token(), "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=DEADLINE + 10).read())


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "serve":
        serve_forever()
    elif cmd == "call":
        out = ctl(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {})
        print(json.dumps(out, ensure_ascii=False, indent=2))
        sys.exit(0 if out.get("ok") else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
