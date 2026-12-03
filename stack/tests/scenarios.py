#!/usr/bin/env python3
"""Scenario run against the REAL pipeline: the agents playground (the agent's own model, prompt, tools, knowledge
base and factual-grounding guardrail). Nothing is re-implemented here: a scenario only states what the pipeline
must DO (which tools it calls or must not call) and that the reply survived the agent's own grounding check.

    python3 -I tests/scenarios.py [name ...]     # the seller, seller-scenarios.json (inside the VM, from the stack dir)

Scenario fields:
  say                 the person's message, or a list of messages sent in turn to the same playground thread
  calls[], not_calls[] tools that must / must not be called (over the whole thread)
  no_numbers          the last reply (after a handoff: its customerMessage, as in production) states no figure except phones and figures the person wrote
  reply_has           list; each item a substring, or a list of alternatives, the last reply must contain (case-insensitive)
  reply_not           list of substrings no reply in the thread may contain (case-insensitive)
Replies are also checked for stock AI phrases and markdown (SELLER_STYLE): the seller must read like a person.
Run it after every change of model, prompt or tools.
"""
import json, pathlib, re, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bootstrap as b  # noqa: E402

FIGURE = re.compile(r"\d[\d\s:.,-]*\d|\d")
PHONE = re.compile(r"\+?\d[\d\s\-()]{8,}\d|\b1\d\d\b")
SELLER_STYLE = ["отличный вопрос", "безусловно", "надеюсь, это поможет", "обращайтесь, если", "я понимаю ваше",
                "---", "**", "я бот", "я — бот", "искусственный интеллект", "языковая модель"]


def figures(text):
    return {re.sub(r"\D", "", f) for f in FIGURE.findall(text or "") if len(re.sub(r"\D", "", f)) >= 2}


def run(a, agent_id, sc, style=()):
    says = sc["say"] if isinstance(sc["say"], list) else [sc["say"]]
    trace, reply, thread, replies = [], "", None, []
    for msg in says:
        st, r = a.req("POST", f"/v1/agents/{agent_id}/playground",
                      {"message": msg, **({"threadId": thread} if thread else {})})
        if st != 200:
            return [f"HTTP {st}: {str(r)[:200]}"], "", [t["name"] for t in trace if t.get("type") == "tool_call"], []
        turn = r.get("trace") or []
        trace += turn
        reply, thread = r.get("reply") or "", r.get("threadId")
        # The playground only simulates handoff_to_human, so the model writes one more line after it and that line
        # becomes the playground reply. In production the handoff's customerMessage is the turn's last message
        # (graph/tools/native.ts: "a successful handoff customerMessage is terminal"), so judge what the resident
        # would actually read.
        handoff = [t for t in turn if t.get("type") == "tool_call" and t.get("name") == "handoff_to_human"]
        if handoff and (handoff[-1].get("args") or {}).get("customerMessage"):
            reply = handoff[-1]["args"]["customerMessage"]
        replies.append(reply)
    called = [t["name"] for t in trace if t.get("type") == "tool_call"]
    errs = [f"no {t} call" for t in sc.get("calls", []) if t not in called]
    errs += [f"called {t}" for t in sc.get("not_calls", []) if t in called]
    # clean: nothing unsupported. revised: the guardrail caught claims and the agent rewrote the reply (the pipeline
    # working, reported as a note). unavailable: the reviewer model did not answer (free-tier 429 or the 30 s review
    # timeout) and the reply went out unchecked (onFailure: pass): reported as UNCHECKED, not as the bot's failure.
    # replaced / handed-off: no grounded reply went out.
    notes = []
    for g in (t for t in trace if t.get("type") == "guardrail"):
        if g.get("outcome") == "revised":
            notes += [c.get("claim", "") for c in g.get("claims") or []] or ["revised"]
        elif g.get("outcome") == "unavailable":
            notes.append("UNCHECKED: grounding reviewer unavailable")
        elif g.get("outcome") != "clean":
            errs.append(f"guardrail {g.get('outcome')}")
    if sc.get("no_numbers") and figures(PHONE.sub(" ", reply)) - figures(" ".join(says)):
        errs.append("reply states a figure")
    for want in sc.get("reply_has", []):
        alts = want if isinstance(want, list) else [want]
        if not any(x.lower() in reply.lower() for x in alts):
            errs.append(f"reply lacks {alts}")
    every = " ".join(replies).lower()
    errs += [f"reply says {x!r}" for x in [*sc.get("reply_not", []), *style] if x.lower() in every]
    return errs, reply, called, notes


def main():
    only = set(sys.argv[1:]) - {"--seller"}  # --seller: the old flag, now the only agent
    cases = json.loads((pathlib.Path(__file__).parent / "seller-scenarios.json").read_text())
    cases = [c for c in cases if not only or c["name"] in only]
    a = b.Agents().login()
    ag = b.find_agent(a) or b.die("seller agent missing; run bootstrap.py seller")
    failed = unchecked = 0
    for sc in cases:
        errs, reply, called, notes = run(a, ag["id"], sc, SELLER_STYLE)
        failed += bool(errs)
        print(f"  {sc['name']:16} {'PASS' if not errs else 'FAIL: ' + '; '.join(errs)} | {called} | "
              f"{reply[:90].replace(chr(10), ' ')}", flush=True)
        unchecked += any(n.startswith("UNCHECKED") for n in notes)
        for n in dict.fromkeys(notes):
            print(f"  {'':16} {n if n.startswith('UNCHECKED') else 'revised by guardrail: ' + n[:150]}", flush=True)
    print("RESULT:", "OK" if not failed else f"{failed} failure(s)",
          f"({unchecked} not grounding-checked: reviewer unavailable)" if unchecked else "")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
