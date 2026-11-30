#!/usr/bin/env python3
"""Live private-chat simulation against the WHOLE stack on the VM: a synthetic contact writes to the seller through
the Telegram (userbot) API inbox, exactly as tg-userbot posts a person's message, and the run reads what really
happens in Chatwoot: the seller's replies (agents, its prompt, tools and knowledge), the conversation status and
labels (handoff), the contact attribute group-watcher writes (level 1), the hand-back of a chat nobody answers.

    python3 -I tests/live_dm.py [name ...]     # inside the VM, from the stack dir; live-dm-scenarios.json

The contact's identifier is `sim:<random>`, so tg-userbot finds no Telegram user for it and sends nothing anywhere.
It is a tester (salesbot_tester), and it is deleted at the end with what group-watcher kept about it (`forget`).
group-watcher sends no events for `sim:` contacts, so the CRM gets no card.

Step fields (each step is one message of the person, then the run waits for the seller):
  say            the person's message (may be empty with `attach`)
  attach         a file in tests/media sent with it, as tg-userbot posts a photo or a voice note
  silence        true: the seller must NOT answer within `wait` seconds (default 15)
  wait           seconds to wait for the first reply (default 60)
  reply_has      list; each item a substring, or a list of alternatives, the step's replies must contain
  reply_not      list of substrings the step's replies must not contain (case-insensitive)
  status         the conversation status after the step: pending (the seller holds it) or open (a manager)
  labels         labels the conversation must carry after the step
  profile_has    substrings of the contact attribute salesbot_profile after the step ("" = must be empty)
  max_seconds    the first reply must come within this (default 30): the person's wait
Every step also fails on a «⚠️ Проверка ответа» note: group-watcher's level 4 check of the seller's reply.
"""
import json, pathlib, sys, time, urllib.request, uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bootstrap as b  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
QUIET = 6  # the seller may split an answer into several messages: a reply is complete after this many quiet seconds


def public(path, body):
    ident = b.stack_env("CW_TGU_INBOX_IDENTIFIER") or b.die("no CW_TGU_INBOX_IDENTIFIER: run bootstrap.py tg-userbot")
    r = urllib.request.Request(f"http://127.0.0.1:3000/public/api/v1/inboxes/{ident}{path}",
                               json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(r, timeout=30) as resp:
        return json.load(resp)


MIME = {".ogg": "audio/ogg", ".jpg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf"}


def public_in(source, conv, text, attach=None):
    """The person's message in their conversation, as tg-userbot posts it: JSON, or multipart with a file."""
    if not attach:
        return public(f"/contacts/{source}/conversations/{conv}/messages", {"content": text})
    path = HERE / "media" / attach
    edge = uuid.uuid4().hex
    parts = [f'--{edge}\r\nContent-Disposition: form-data; name="content"\r\n\r\n{text}\r\n'.encode()] if text else []
    parts.append(f'--{edge}\r\nContent-Disposition: form-data; name="attachments[]"; filename="{path.name}"\r\n'
                 f'Content-Type: {MIME.get(path.suffix, "application/octet-stream")}\r\n\r\n'.encode()
                 + path.read_bytes() + f"\r\n--{edge}--\r\n".encode())
    ident = b.stack_env("CW_TGU_INBOX_IDENTIFIER")
    r = urllib.request.Request(f"http://127.0.0.1:3000/public/api/v1/inboxes/{ident}/contacts/{source}/conversations/"
                               f"{conv}/messages", b"".join(parts),
                               {"Content-Type": f"multipart/form-data; boundary={edge}"}, method="POST")
    with urllib.request.urlopen(r, timeout=30) as resp:
        return json.load(resp)


def messages(conv):
    st, m = b.cw_api("GET", f"/conversations/{conv}/messages")
    return m.get("payload") or [] if isinstance(m, dict) else []


def replies_after(conv, msg_id):
    return [m for m in messages(conv) if m["id"] > msg_id and m.get("message_type") == 1 and not m.get("private")]


def wait_replies(conv, msg_id, wait, silence):
    """The seller's public replies to the message: the first within `wait` s, then until QUIET s pass without more."""
    t0, first, last_n, last_t = time.time(), None, 0, time.time()
    while True:
        time.sleep(1)
        got = replies_after(conv, msg_id)
        if got and first is None:
            first = time.time() - t0
        if len(got) != last_n:
            last_n, last_t = len(got), time.time()
        if first is None and time.time() - t0 > wait:
            return got, None
        if first is not None and time.time() - last_t >= QUIET:
            return got, first
        if silence and time.time() - t0 > wait:
            return got, first


def check_step(step, conv, contact_id, got, first):
    errs = []
    text = "\n".join(m.get("content") or "" for m in got)
    low = text.lower()
    if step.get("silence"):
        if got:
            errs.append(f"answered, expected silence: {text[:120]!r}")
    else:
        if not got:
            errs.append(f"no reply within {step.get('wait', 60)} s")
        elif first > step.get("max_seconds", 30):
            errs.append(f"first reply after {first:.0f} s (max {step.get('max_seconds', 30)})")
    for item in step.get("reply_has", []):
        alts = item if isinstance(item, list) else [item]
        if not any(a.lower() in low for a in alts):
            errs.append(f"reply lacks {alts}")
    errs += [f"reply has {s!r}" for s in step.get("reply_not", []) if s.lower() in low]
    if "status" in step or "labels" in step:
        st, c = b.cw_api("GET", f"/conversations/{conv}")
        c = c if isinstance(c, dict) else {}
        if "status" in step and c.get("status") != step["status"]:
            errs.append(f"status {c.get('status')}, expected {step['status']}")
        errs += [f"no label {l}" for l in step.get("labels", []) if l not in (c.get("labels") or [])]
    time.sleep(1)  # group-watcher checks every reply in code (dialog/check.py) and leaves a note when a rule breaks
    errs += [f"reply check: {m.get('content')}" for m in messages(conv)
             if m.get("private") and (m.get("content") or "").startswith("⚠️ Проверка ответа")
             and m["id"] > (got[0]["id"] if got else 0)]
    if "profile_has" in step:
        time.sleep(1)
        st, p = b.cw_api("GET", f"/contacts/{contact_id}")
        prof = (((p if isinstance(p, dict) else {}).get("payload") or {}).get("custom_attributes") or {}).get("salesbot_profile") or ""
        for s in step["profile_has"]:
            if (s == "" and prof) or (s and s.lower() not in prof.lower()):
                errs.append(f"profile {prof!r}, expected {s!r}" if s else f"profile not empty: {prof!r}")
    return errs, text


def run(sc):
    name = f"SIM {sc['name']}"
    c = public("/contacts", {"identifier": f"sim:{uuid.uuid4().hex[:12]}", "name": name})
    source, contact_id = c["source_id"], c["id"]
    b.cw_api("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {"salesbot_tester": True}})
    conv = public(f"/contacts/{source}/conversations", {})["id"]
    out, ok = [], True
    try:
        for step in sc["steps"]:
            m = public_in(source, conv, step.get("say", ""), step.get("attach"))
            got, first = wait_replies(conv, m["id"], step.get("wait", 15 if step.get("silence") else 60),
                                      step.get("silence"))
            errs, text = check_step(step, conv, contact_id, got, first)
            ok &= not errs
            secs = f"{first:4.1f}s" if first is not None else "  —  "
            said = step.get("say", "") + (f" [{step['attach']}]" if step.get("attach") else "")
            out.append(f"  > {said}\n  < [{secs}] {text.replace(chr(10), ' / ')[:400]}"
                       + "".join(f"\n    FAIL {e}" for e in errs))
    finally:
        b.cw_api("DELETE", f"/contacts/{contact_id}")
        b.compose("exec", "-T", "group-watcher", "python3", "-I", "/app/watcher.py", "forget", str(contact_id))
    return ok, out


def main():
    scenarios = json.loads((HERE / "live-dm-scenarios.json").read_text(encoding="utf-8"))
    names = [a for a in sys.argv[1:] if not a.startswith("-")]
    scenarios = [s for s in scenarios if not names or s["name"] in names]
    passed = 0
    for sc in scenarios:
        t = time.time()
        ok, out = run(sc)
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'} {sc['name']} ({time.time() - t:.0f} s)\n" + "\n".join(out), flush=True)
    print(f"\n{passed}/{len(scenarios)} passed")
    sys.exit(0 if passed == len(scenarios) else 1)


if __name__ == "__main__":
    main()
