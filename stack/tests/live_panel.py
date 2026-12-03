#!/usr/bin/env python3
"""The operator panel (stack/panel) against the WHOLE stack on the VM: what the browser does, checked from the VM.

    python3 -I tests/live_panel.py     # inside the VM, from the stack dir

1. The page and its files come from https://<domain>/panel/ (a missing asset is a 404, not the page).
2. Every Chatwoot API call the panel makes answers with the fields the panel reads (src/types.ts), so a Chatwoot
   update that changes them fails here and not in the operator's browser.
3. The macros give the panel its buttons: the hand-back, the roles, the call reasons.
4. Live events: the panel's socket (wss://<domain>/cable, RoomChannel) is subscribed, a synthetic contact writes,
   the panel's own note comes back with its echo_id, and a button (`/role resident`) gets group-watcher's answer
   note, all as events on the socket. The contact (`sim:<random>`, Telegram userbot inbox, not a tester) gets no
   bot reply; it is deleted at the end with what group-watcher kept about it.
"""
import base64, json, os, pathlib, re, socket, ssl, struct, sys, time, urllib.error, urllib.request, uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import live_dm as d  # noqa: E402

b = d.b
failed = []


def check(name, ok, detail=""):
    print(f"  {name:58} {'PASS' if ok else 'FAIL'}{(' | ' + detail) if detail else ''}", flush=True)
    if not ok:
        failed.append(name)


def fetch(url):
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, b""


def missing(obj, keys):
    out = []
    for k in keys:
        cur = obj
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is None and not (isinstance(obj, dict) and k in obj):
            out.append(k)
    return out


class Socket:
    """A minimal WebSocket client (RFC 6455) for ActionCable over TLS: text frames, ping/pong."""

    def __init__(self, host, path):
        raw = socket.create_connection((host, 443), timeout=10)
        self.s = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nOrigin: https://{host}\r\n"
                        "Sec-WebSocket-Protocol: actioncable-v1-json\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise ConnectionError("closed during the handshake")
            buf += chunk
        head, self.buf = buf.split(b"\r\n\r\n", 1)
        self.status = head.split(b"\r\n")[0].decode()

    def send(self, text):
        data, mask = text.encode(), os.urandom(4)
        n = len(data)
        hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        self.s.sendall(hdr + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

    def _need(self, n):
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self):
        b0, b1 = self._need(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._need(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._need(8))[0]
        payload = self._need(n)
        op = b0 & 0x0F
        if op == 9:  # ping
            self.s.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
            return None
        if op == 8:
            raise ConnectionError("server closed the socket")
        return json.loads(payload) if op == 1 else None

    def until(self, pred, wait):
        end = time.time() + wait
        self.s.settimeout(1)
        while time.time() < end:
            try:
                m = self.recv()
            except (socket.timeout, TimeoutError):
                continue
            if m and pred(m):
                return m
        return None


def api(method, path, body=None):
    st, r = b.cw_api(method, path, body)
    if st >= 300:
        raise RuntimeError(f"{method} {path}: HTTP {st} {r}")
    return r


def main():
    domain = b.stack_env("PUBLIC_DOMAIN") or b.die("no PUBLIC_DOMAIN in stack/.env")
    base = f"https://{domain}/panel/"

    print("page and files:")
    st, h, body = fetch(base)
    page = body.decode(errors="replace")
    check("GET /panel/ is the panel", st == 200 and "<title>Панель оператора</title>" in page, f"HTTP {st}")
    check("the page is not cached", "no-cache" in (h.get("Cache-Control") or ""))
    check("the page carries a CSP", "default-src 'self'" in (h.get("Content-Security-Policy") or ""))
    assets = re.findall(r'(?:src|href)="(/panel/assets/[^"]+)"', page)
    check("the page names its script and style", len(assets) >= 2, ", ".join(assets))
    for a in assets:
        st, h, _ = fetch(f"https://{domain}{a}")
        check(f"asset {a[-28:]}", st == 200 and "immutable" in (h.get("Cache-Control") or ""), f"HTTP {st}")
    st, _, _ = fetch(f"https://{domain}/panel/assets/missing-{uuid.uuid4().hex[:6]}.js")
    check("a missing asset is a 404", st == 404, f"HTTP {st}")

    print("the API calls of the panel (src/api.ts):")
    cw = b.read_env("chatwoot-admin.env")
    req = urllib.request.Request("http://127.0.0.1:3000/api/v1/profile", headers={"api_access_token": cw["CW_API_TOKEN"]})
    with urllib.request.urlopen(req, timeout=15) as r:
        me = json.load(r)
    check("profile: id, account_id, pubsub_token", not missing(me, ["id", "account_id", "pubsub_token"]))
    inboxes = api("GET", "/inboxes")["payload"]
    check("inboxes: id, name, channel_type", inboxes and not any(missing(i, ["id", "name", "channel_type"]) for i in inboxes),
          ", ".join(f"{i['id']}:{i['channel_type']}" for i in inboxes))
    page1 = api("GET", "/conversations?status=all&assignee_type=all&sort_by=last_activity_at_desc&page=1")["data"]
    convs = page1["payload"]
    keys = ["id", "inbox_id", "status", "group_type", "unread_count", "last_activity_at", "labels", "meta.sender.id",
            "meta.sender.name"]
    bad = [c["id"] for c in convs if missing(c, keys)]
    check("conversations: the fields the list reads", convs and not bad, f"{len(convs)} of {page1['meta'].get('all_count')}; bad {bad[:5]}")
    times = [c["last_activity_at"] for c in convs]
    check("conversations: newest first", times == sorted(times, reverse=True))
    for kind in ("individual", "group"):
        c = next((x for x in convs if x.get("group_type") == kind), None)
        if not c:
            print(f"  (no {kind} conversation to read)")
            continue
        msgs = api("GET", f"/conversations/{c['id']}/messages")["payload"]
        bad = [m["id"] for m in msgs if missing(m, ["id", "message_type", "private", "created_at", "conversation_id"])]
        check(f"messages of a {kind} chat: the fields a bubble reads", msgs and not bad, f"{len(msgs)} messages")
        contact = api("GET", f"/contacts/{c['meta']['sender']['id']}")["payload"]
        check(f"contact of a {kind} chat: custom_attributes", isinstance(contact.get("custom_attributes"), dict))

    print("buttons from the macros (src/rules.ts):")
    macros = api("GET", "/macros")
    macros = macros.get("payload", macros) if isinstance(macros, dict) else macros
    names = [m["name"] for m in macros]
    cmds = [((m.get("actions") or [{}])[0].get("action_params") or [""])[0] for m in macros]
    check("«🤖 Вернуть боту»", "🤖 Вернуть боту" in names)
    check("roles: 5 «👤 Роль: …» with /role", sum(1 for n, c in zip(names, cmds) if n.startswith("👤 ") and str(c).startswith("/role ")) == 5)
    check("call reasons: «📞 Позвонить: …» with /call", any(n.startswith("📞 ") and str(c).startswith("/call ") for n, c in zip(names, cmds)))

    print("live events (wss /cable):")
    ws = Socket(domain, "/cable")
    check("the socket opens through Caddy", " 101 " in ws.status, ws.status)
    ident = json.dumps({"channel": "RoomChannel", "pubsub_token": me["pubsub_token"], "account_id": me["account_id"], "user_id": me["id"]})
    ws.until(lambda m: m.get("type") == "welcome", 10)
    ws.send(json.dumps({"command": "subscribe", "identifier": ident}))
    check("RoomChannel subscription confirmed", bool(ws.until(lambda m: m.get("type") == "confirm_subscription", 10)))

    c = d.public("/contacts", {"identifier": f"sim:{uuid.uuid4().hex[:12]}", "name": "SIM панель"})
    source, contact_id = c["source_id"], c["id"]
    try:
        conv = d.public(f"/contacts/{source}/conversations", {})["id"]
        d.public_in(source, conv, "здравствуйте, это проверка панели")

        def event(name, pred=lambda data: True):
            # ActionCable's pings carry a number as "message": only a dict is an event.
            return lambda m: isinstance(m.get("message"), dict) and m["message"].get("event") == name and pred(m["message"]["data"])

        got = ws.until(event("message.created", lambda x: x.get("conversation_id") == conv and x.get("message_type") == 0), 20)
        check("an incoming message arrives as message.created", bool(got))
        echo = f"panel-check-{uuid.uuid4().hex[:8]}"
        api("POST", f"/conversations/{conv}/messages", {"content": "заметка панели", "private": True,
                                                         "message_type": "outgoing", "echo_id": echo})
        got = ws.until(event("message.created", lambda x: x.get("echo_id") == echo), 15)
        check("the panel's note comes back with its echo_id", bool(got))
        api("POST", f"/conversations/{conv}/messages", {"content": "/role resident", "private": True, "message_type": "outgoing"})
        got = ws.until(event("message.created", lambda x: x.get("conversation_id") == conv and x.get("private")
                              and not str(x.get("content") or "").startswith("/") and "Роль" in str(x.get("content"))), 25)
        check("a button gets group-watcher's answer as an event", bool(got), ((got or {}).get("message", {}).get("data", {}).get("content") or "")[:80])
        attrs = api("GET", f"/contacts/{contact_id}")["payload"].get("custom_attributes") or {}
        check("the button changed the contact", "жилец" in str(attrs.get("salesbot_profile", "")).lower(), str(attrs.get("salesbot_profile"))[:60])
    finally:
        b.cw_api("DELETE", f"/contacts/{contact_id}")
        b.compose("exec", "-T", "group-watcher", "python3", "-I", "/app/watcher.py", "forget", str(contact_id))
    print("RESULT:", "OK" if not failed else f"{len(failed)} failure(s): {failed}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
