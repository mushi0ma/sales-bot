#!/usr/bin/env python3
"""The operator's buttons against the WHOLE stack on the VM: every macro of `bootstrap.py operator` is run on a
synthetic contact's conversation through Chatwoot's macro API, as a click in the panel does, and the run reads what
really happens: group-watcher's answer note and the contact attributes it wrote.

    python3 -I tests/live_buttons.py     # inside the VM, from the stack dir

The contact (`sim:<random>`, Telegram userbot inbox, no phone) is not a tester when it writes its one message, so the
seller does not answer it and no model is called; group-watcher sends no events for `sim:` contacts, so the CRM gets
no card. «📞 Позвонить» must refuse (no phone), so nobody is rung. The contact is deleted at the end with what
group-watcher kept about it (`forget`).
"""
import pathlib, sys, time, uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import live_dm as d  # noqa: E402

b = d.b
# macro -> (substrings of group-watcher's answer note, contact attributes after it)
EXPECT = [
    ("🧪 Допустить к тестам", ["Допущен к тестам"], {"salesbot_tester": True}),
    ("👤 Роль: председатель ОСИ", ["Роль: председатель ОСИ", "слова человека её не поменяют"],
     {"salesbot_profile": "Роль: председатель ОСИ"}),
    ("👤 Роль: жилец", ["Роль: жилец"], {"salesbot_profile": "Роль: жилец"}),
    ("☎️ Звонки: только оператор", ["звонят у оператора"], {"salesbot_call_policy": "Оператор"}),
    ("☎️ Звонки: отклонять", ["отклоняются"], {"salesbot_call_policy": "Отклонять"}),
    ("☎️ Звонки: берёт агент", ["отвечает голосовой агент"], {"salesbot_call_policy": "Агент"}),
    ("☎️ Звонки: как у номера", ["как у номера"], {"salesbot_call_policy": None}),
    ("📞 Позвонить: сбор голосов", ["Не звоню", "нет номера"], {}),
]


def note_after(conv, after_id, wait=20):
    """group-watcher's answer: the first private note after the macro's own command note."""
    end = time.time() + wait
    while time.time() < end:
        notes = [m for m in d.messages(conv) if m["id"] > after_id and m.get("private")]
        cmd = next((m for m in notes if (m.get("content") or "").startswith("/")), None)
        answer = next((m for m in notes if cmd and m["id"] > cmd["id"]), None)
        if answer:
            return answer
        time.sleep(1)
    return None


def main():
    st, macros = b.cw_api("GET", "/macros")
    macros = {m["name"]: m["id"] for m in (macros.get("payload", macros) if isinstance(macros, dict) else macros)}
    missing = [name for name, _, _ in EXPECT if name not in macros]
    if missing:
        b.die(f"macros missing: {missing}; run bootstrap.py operator")
    c = d.public("/contacts", {"identifier": f"sim:{uuid.uuid4().hex[:12]}", "name": "SIM кнопки"})
    source, contact_id = c["source_id"], c["id"]
    conv = d.public(f"/contacts/{source}/conversations", {})["id"]
    failed = 0
    try:
        last = d.public_in(source, conv, "здравствуйте")["id"]  # group-watcher learns the contact is synthetic
        time.sleep(2)
        for name, wants, attrs in EXPECT:
            st, _ = b.cw_api("POST", f"/macros/{macros[name]}/execute", {"conversation_ids": [conv]})
            answer = note_after(conv, last)
            text = (answer or {}).get("content") or ""
            errs = [] if answer else ["no answer note"]
            errs += [f"note lacks {w!r}" for w in wants if answer and w.lower() not in text.lower()]
            st, p = b.cw_api("GET", f"/contacts/{contact_id}")
            have = (((p if isinstance(p, dict) else {}).get("payload") or {}).get("custom_attributes") or {})
            for k, v in attrs.items():
                got = have.get(k)
                if (v is None and got) or (v is not None and (v not in got if isinstance(v, str) and got else got != v)):
                    errs.append(f"{k}={got!r}, expected {v!r}")
            failed += bool(errs)
            print(f"  {name:28} {'PASS' if not errs else 'FAIL: ' + '; '.join(errs)} | {text[:110]}", flush=True)
            last = max(m["id"] for m in d.messages(conv))
    finally:
        b.cw_api("DELETE", f"/contacts/{contact_id}")
        b.compose("exec", "-T", "group-watcher", "python3", "-I", "/app/watcher.py", "forget", str(contact_id))
    print("RESULT:", "OK" if not failed else f"{failed} failure(s)")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
