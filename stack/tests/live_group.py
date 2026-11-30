#!/usr/bin/env python3
"""Live group simulation against the WHOLE stack on the VM: synthetic members write in a synthetic Telegram group
through the same Chatwoot endpoint tg-userbot uses (`group_messages`, label salesbot-watch), and the run reads what
really happens: group-watcher's need detection and private offer, its answer in the group (faq.py), opt-out, and
the seller's reply when the member answers the offer in private.

    python3 -I tests/live_group.py [name ...]     # inside the VM, from the stack dir; live-group-scenarios.json

Group and members have `sim:` identifiers, so tg-userbot finds no Telegram chat for them and sends nothing. The
conversations and contacts are deleted at the end with what group-watcher kept (`forget`).

Step fields:
  as             member alias ("A", "B", ...): one synthetic contact per alias
  say            the message
  dm             true: the member writes in the private chat of their offer (after an `offer` step)
  wait           seconds to watch (default 75: group-watcher batches every BATCH_SECONDS)
  offer          true: a private offer to the member must come; false: must not
  offer_has      substrings of the offer (e.g. the service name)
  group_reply_has substrings of a public answer in the group under this message; [] = no answer in the group
  reply_has / reply_not  the seller's reply in private (dm steps)
  optout         true: the member's contact carries salesbot_optout afterwards
"""
import json, pathlib, sys, time, urllib.request, uuid

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1]), str(pathlib.Path(__file__).resolve().parent)]
import bootstrap as b  # noqa: E402
from live_dm import public_in, wait_replies  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent


def inbox_id():
    v = b.stack_env("CW_TGU_INBOX_ID")
    return int(v) if v else b.die("no CW_TGU_INBOX_ID: run bootstrap.py tg-userbot")


def group_post(group, member, text):
    st, m = b.cw_api("POST", f"/inboxes/{inbox_id()}/group_messages", {
        "group": group, "sender": member, "content": text, "source_id": f"sim:{uuid.uuid4().hex}",
        "labels": ["salesbot-watch"]})
    if st >= 300 or not isinstance(m, dict):
        b.die(f"group_messages HTTP {st}: {str(m)[:200]}")
    return m


def contact_of(identifier):
    st, r = b.cw_api("GET", f"/contacts/search?q={urllib.request.quote(identifier)}")
    rows = (r or {}).get("payload") or [] if isinstance(r, dict) else []
    return next((c for c in rows if c.get("identifier") == identifier), None)


def dm_conversations(contact_id):
    st, r = b.cw_api("GET", f"/contacts/{contact_id}/conversations")
    rows = (r or {}).get("payload") or [] if isinstance(r, dict) else []
    return [c for c in rows if c.get("inbox_id") == inbox_id() and c.get("meta", {}).get("sender", {}).get("id")
            == contact_id and not c.get("group_type") == "group"]


def source_of(contact_id):
    """The member's contact inbox source_id in the Telegram inbox (the public API writes as them with it)."""
    st, r = b.cw_api("GET", f"/contacts/{contact_id}/contactable_inboxes")
    rows = (r or {}).get("payload") or [] if isinstance(r, dict) else []
    return next((e.get("source_id") for e in rows if (e.get("inbox") or {}).get("id") == inbox_id()), None)


def first_message(conv_id):
    st, m = b.cw_api("GET", f"/conversations/{conv_id}/messages")
    rows = m.get("payload") or [] if isinstance(m, dict) else []
    return next((x for x in rows if x.get("message_type") == 1 and not x.get("private")), None)


def run(sc):
    tag = uuid.uuid4().hex[:8]
    group = {"identifier": f"sim:g{tag}", "name": f"SIM {sc['name']}"}
    members, offers, group_conv, out, ok = {}, {}, None, [], True
    try:
        for step in sc["steps"]:
            alias = step.get("as", "A")
            member = members.setdefault(alias, {"identifier": f"sim:{tag}{alias}", "name": f"SIM {alias}"})
            errs, seen = [], ""
            if step.get("dm"):
                conv, source = offers[alias]
                m = public_in(source, conv, step["say"])
                got, first = wait_replies(conv, m["id"], step.get("wait", 60), False)
                text = "\n".join(x.get("content") or "" for x in got)
                seen = f"[{first:.1f}s] {text}" if first is not None else "(no reply)"
                errs += [] if got else ["no seller reply"]
                for item in step.get("reply_has", []):
                    alts = item if isinstance(item, list) else [item]
                    errs += [] if any(a.lower() in text.lower() for a in alts) else [f"reply lacks {alts}"]
                errs += [f"reply has {s!r}" for s in step.get("reply_not", []) if s.lower() in text.lower()]
            else:
                m = group_post(group, member, step["say"])
                group_conv = m.get("conversation_id") or group_conv
                deadline, offer, answer = time.time() + step.get("wait", 75), None, None
                want_offer, want_answer = step.get("offer"), "group_reply_has" in step
                while time.time() < deadline:
                    time.sleep(3)
                    c = contact_of(member["identifier"])
                    if c and not offer:
                        for conv in dm_conversations(c["id"]):
                            fm = first_message(conv["id"])
                            if fm:
                                offer = (conv["id"], fm.get("content") or "")
                                offers[alias] = (conv["id"], source_of(c["id"]))
                    if want_answer and group_conv and not answer:
                        st, gm = b.cw_api("GET", f"/conversations/{group_conv}/messages")
                        rows = gm.get("payload") or [] if isinstance(gm, dict) else []
                        answer = next((x for x in rows if x["id"] > m["id"] and x.get("message_type") == 1
                                       and not x.get("private")), None)
                    done_offer = offer is not None or want_offer is not True
                    done_answer = answer is not None or not (want_answer and step["group_reply_has"])
                    if done_offer and done_answer and want_offer is not False and not (
                            want_answer and not step["group_reply_has"]):
                        break
                if want_offer is True and not offer:
                    errs.append("no private offer")
                if want_offer is False and offer:
                    errs.append(f"unexpected offer: {offer[1][:100]!r}")
                for s in step.get("offer_has", []):
                    errs += [] if offer and s.lower() in offer[1].lower() else [f"offer lacks {s!r}"]
                if want_answer:
                    if step["group_reply_has"] and not answer:
                        errs.append("no answer in the group")
                    if not step["group_reply_has"] and answer:
                        errs.append(f"unexpected group answer: {(answer.get('content') or '')[:100]!r}")
                    for s in step["group_reply_has"]:
                        errs += [] if answer and s.lower() in (answer.get("content") or "").lower() else \
                            [f"group answer lacks {s!r}"]
                if step.get("optout"):
                    time.sleep(2)
                    c = contact_of(member["identifier"]) or {}
                    errs += [] if (c.get("custom_attributes") or {}).get("salesbot_optout") else ["not opted out"]
                seen = (f"offer: {offer[1][:160]!r} " if offer else "") + \
                       (f"group: {(answer.get('content') or '')[:160]!r}" if answer else "")
            ok &= not errs
            out.append(f"  {alias}{' (dm)' if step.get('dm') else ''}> {step['say']}\n    < {seen.replace(chr(10), ' / ')[:400]}"
                       + "".join(f"\n    FAIL {e}" for e in errs))
    finally:
        for conv, _ in offers.values():
            b.cw_api("DELETE", f"/conversations/{conv}")
        if group_conv:
            b.cw_api("DELETE", f"/conversations/{group_conv}")
        for member in members.values():
            c = contact_of(member["identifier"])
            if c:
                b.compose("exec", "-T", "group-watcher", "python3", "-I", "/app/watcher.py", "forget", str(c["id"]))
                b.cw_api("DELETE", f"/contacts/{c['id']}")
        g = contact_of(group["identifier"])
        if g:
            b.cw_api("DELETE", f"/contacts/{g['id']}")
    return ok, out


def main():
    scenarios = json.loads((HERE / "live-group-scenarios.json").read_text(encoding="utf-8"))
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
