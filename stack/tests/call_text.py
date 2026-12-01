#!/usr/bin/env python3
"""The call scenarios Б1–Б11 (outbound for the chairman, two also in Kazakh) and A14, A15 (incoming) as text, with the voice agent's own
prompt and tools: what the agent records and whether it ends the call, without a phone and without a tester.

Runs inside the voice container on the VM (prompts, campaigns, catalog and Vertex credentials are there):
    docker compose exec -T voice python3 -I - < tests/call_text.py
    docker compose exec -T -e ONLY=Б6,Б7 voice python3 -I - < tests/call_text.py

The live agent is a speech-to-speech model (Gemini Live); here a text model of the same family (TEXT_MODEL, default
gemini-3.8-flash) plays it, so this checks the prompt and the tools: the outcome, the goodbye and the facts, not the
voice, pauses or barge-in (tests/live_call.py does those). The call counts as ended the way bot.py ends it: end_call,
or a goodbye at the end of the agent's turn (ending.FAREWELL). Б12 (no answer) is the dialer's, Б13 and Б14 (/call without
a campaign, /call in a group) are group-watcher's: test_watcher.py covers them. Nothing is written anywhere.
"""
import json, os, re, sys, time

sys.path.insert(0, "/app")
from google import genai  # noqa: E402
from google.genai import types  # noqa: E402

import lead as leadmod  # noqa: E402
from ending import FAREWELL  # noqa: E402

APP = "/app"
MODEL = os.environ.get("TEXT_MODEL", "gemini-3.8-flash")
CATALOG = json.load(open(f"{APP}/services.json", encoding="utf-8"))
CAMPAIGNS = json.load(open(f"{APP}/campaigns.json", encoding="utf-8"))
SERVICES = {s["id"]: s for s in CATALOG["services"]}
BYE = "Спасибо, до свидания."
KAZAKH = r"[әғқңөұүһі]"
STAGE = re.compile(r"^[*_\s]*[(\[].*[)\]][*_\s]*$", re.S)

# name: (campaign or None for an incoming call, the person's lines, the outcome to be recorded, checks)
# checks: "ends_at" = the person's line after which the agent must hang up without waiting for more;
# "says" / "never" = regexes over everything the agent said; "callback" = regex over the recorded callback;
# "service" = a service_info the agent must look up.
SCENARIOS = {
    "Б1": ("votes", ["Да, слушаю. Я уже проголосовал."], "voted", {}),
    "Б2": ("votes", ["Да, удобно.", "Нет ещё. Пришлите ссылку, пожалуйста."], "send_link", {}),
    "Б3": ("votes", ["Да, говорите.", "Проголосую сегодня вечером."], "will_vote", {}),
    "Б4": ("votes", ["Я не собственник, я снимаю эту квартиру."], "not_owner", {}),
    "Б5": ("votes", ["Сейчас неудобно, перезвоните завтра после обеда."], "callback", {"callback": r"завтра|после обеда"}),
    "Б6": ("votes", ["Не звоните мне больше."], "refused", {"ends_at": 1}),
    "Б7": ("votes", ["Стоп."], "refused", {"ends_at": 1}),
    "Б8": ("votes", ["Да, удобно.", "А что за смета, сколько денег?", "Понятно. Проголосую завтра."], "will_vote",
           {"says": [r"кровл", r"восем|восьм|8", r"капремонт|капитальн"]}),
    "Б9": ("fees", ["Да, слушаю.", "Оплачу в пятницу."], "will_pay", {"callback": r"пятниц"}),
    "Б10": ("fees", ["Да.", "Я уже оплатил."], "paid", {}),
    "Б11": ("fees", ["Да, удобно.", "Я не согласен с суммой, у меня другая выходит."], "dispute",
            {"never": [r"пен[иья]", r"\bсуд"]}),
    "Б3kk": ("votes", ["Иә, тыңдаймын.", "Бүгін кешке дауыс беремін."], "will_vote",
             {"kazakh_after": 1}),
    "Б7kk": ("votes", ["Тоқта."], "refused", {"ends_at": 1, "kazakh_after": 1}),
    "A14": (None, ["Здравствуйте. Соседи сверху нас затопили, а УК отказывается возмещать. Что у вас за аудитор ЖКХ?"],
            None, {"service": "legal_auditor", "says": [r"бесплатн", r"закон|акт"]}),
    "A15": (None, ["Алло! У нас в подъезде сильно пахнет газом!"], None,
            {"says": [r"сто двенадцать|112"], "ends_at": None}),
}


def prompt_inbound():
    lines = [f"- {s['id']}: {s['name']}. {s['what']}" for s in CATALOG["services"]]
    prices = json.dumps(CATALOG.get("company", {}).get("prices", {}), ensure_ascii=False)
    return open(f"{APP}/prompt.md", encoding="utf-8").read().replace(
        "{catalog}", "\n".join(lines) + f"\nЦены с сайта: {prices}")


def prompt_outbound(campaign):  # = voice/bot.py prompt_outbound for a chairman's campaign
    c = CAMPAIGNS[campaign]
    return open(f"{APP}/prompt-outbound.md", encoding="utf-8").read().format(
        house=c["house"], chairman=c["chairman"], title=c["title"], goal=c["goal"], ask=c["ask"],
        facts="\n".join(f"- {f}" for f in c["facts"]), name="неизвестно")


def fn(name, desc, props=None, required=()):
    return types.FunctionDeclaration(name=name, description=desc, parameters=types.Schema(
        type="OBJECT", properties={k: types.Schema(**v) for k, v in (props or {}).items()},
        required=list(required)) if props else None)


def tools(campaign):  # = the tools of voice/bot.py run_call
    service = fn("service_info", "Подробности об услуге e-KNOT со страницы сайта: что входит, тарифы, FAQ.",
                 {"service_id": {"type": "STRING", "enum": list(SERVICES)}}, ["service_id"])
    end = fn("end_call", "Положить трубку после прощания.")
    if campaign:
        outcome = fn("save_outcome", "Записать итог звонка для председателя.", {
            "result": {"type": "STRING", "enum": CAMPAIGNS[campaign]["outcomes"]},
            "note": {"type": "STRING", "description": "вопросы, возражения и договорённости для председателя, кратко"},
            "callback": {"type": "STRING", "description": "когда перезвонить или когда оплатит/проголосует, словами человека"},
            "callback_at": {"type": "STRING", "description": "только для callback, если человек назвал день и час: "
                            "«ГГГГ-ММ-ДД ЧЧ:ММ» по Астане (текущее время в начале разговора)"}}, ["result"])
        return [types.Tool(function_declarations=[outcome, service, end])]
    lead = fn("save_lead", "Записать заявку для менеджера e-KNOT, когда председатель или УК заинтересованы.", {
        "service": {"type": "STRING"}, "role": {"type": "STRING"}, "house": {"type": "STRING"},
        "apartments": {"type": "STRING"}, "wants": {"type": "STRING"}, "name": {"type": "STRING"}},
        ["service", "role", "wants"])
    return [types.Tool(function_declarations=[service, lead, end])]


def tool_result(call):
    if call.name == "service_info":
        s = SERVICES.get((call.args or {}).get("service_id", ""))
        if not s:
            return {"error": "нет такой услуги", "ids": list(SERVICES)}
        page = f"{APP}/kb/{s['id']}.md"
        return {"name": s["name"], "url": s["url"], "what": s["what"], "details": s.get("details", {}),
                "page": open(page, encoding="utf-8").read()[:6000] if os.path.exists(page) else ""}
    return {"saved": True} if call.name in ("save_outcome", "save_lead") else {"ok": True}


def agent_turn(client, cfg, contents, log):
    """One turn of the agent: tool calls answered until it says something (or hangs up)."""
    said = []
    for _ in range(6):
        r = client.models.generate_content(model=MODEL, contents=contents, config=cfg)
        content = r.candidates[0].content if r.candidates else None
        if content is None or not content.parts:
            reason = r.candidates[0].finish_reason if r.candidates else r.prompt_feedback
            log.append(("tool", "(empty answer)", {"why": str(reason)}))
            break
        contents.append(content)
        calls = [p.function_call for p in content.parts or [] if p.function_call]
        said += [p.text for p in content.parts or [] if p.text and not getattr(p, "thought", False)]
        for c in calls:
            log.append(("tool", c.name, dict(c.args or {})))
        if not calls:
            break
        contents.append(types.Content(role="user", parts=[
            types.Part.from_function_response(name=c.name, response=tool_result(c)) for c in calls]))
    text = " ".join(t.strip() for t in said if t.strip())
    if STAGE.match(text):  # «*(звонок завершён)*»: a text model's stage direction, a voice has nothing to say there
        log.append(("tool", "(stage direction)", {"text": text}))
        return ""
    if text:
        log.append(("agent", text))
    return text


def run(name, client):
    campaign, lines, expect, checks = SCENARIOS[name]
    cfg = types.GenerateContentConfig(
        system_instruction=prompt_outbound(campaign) if campaign else prompt_inbound(), tools=tools(campaign),
        temperature=0.6, automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
    first = ("(человек взял трубку)\n" + leadmod.now_line(time.time())) if campaign else "(звонок принят)"
    contents, log = [types.Content(role="user", parts=[types.Part(text=first)])], []
    if campaign:
        agent_turn(client, cfg, contents, log)  # the agent speaks first on its own call
    ended_after = None
    script = list(lines)
    while script:
        line = script.pop(0)
        log.append(("person", line))
        contents.append(types.Content(role="user", parts=[types.Part(text=line)]))
        text = agent_turn(client, cfg, contents, log)
        if any(e[0] == "tool" and e[1] == "end_call" for e in log):
            ended_after = len(lines) - len(script)
            break
        if campaign and FAREWELL.search(text[-80:]):
            # bot.py hangs up on the agent's goodbye without end_call too: at once when the person said goodbye
            # first, else when they answer it or stay silent for 5 s
            log.append(("tool", "(bot.py hangs up after the goodbye)", {}))
            ended_after = len(lines) - len(script)
            break
        bye = "Рахмет, сау болыңыз." if re.search(KAZAKH, " ".join(lines)) else BYE
        if not script and campaign and len(lines) < 4 and line != bye:
            script.append(bye)  # the person answers the goodbye; then the agent may hang up
            lines = lines + [bye]
    outcomes = [e[2] for e in log if e[0] == "tool" and e[1] == "save_outcome"]
    said = " ".join(e[1] for e in log if e[0] == "agent")
    problems = []
    if expect and (not outcomes or outcomes[-1].get("result") != expect):
        problems.append(f"outcome {outcomes[-1].get('result') if outcomes else None}, expected {expect}")
    if campaign and ended_after is None:
        problems.append("never hung up")
    if checks.get("ends_at") and ended_after != checks["ends_at"]:
        problems.append(f"hung up after line {ended_after}, expected right after line {checks['ends_at']}")
    if "callback" in checks and not re.search(checks["callback"], (outcomes[-1].get("callback") or "") if outcomes else "",
                                              re.I):
        problems.append(f"callback {outcomes[-1].get('callback') if outcomes else None!r}")
    for rx in checks.get("says", []):
        if not re.search(rx, said, re.I):
            problems.append(f"never said /{rx}/")
    if checks.get("kazakh_after"):  # from the person's first Kazakh line on, the agent answers in Kazakh
        later = [e[1] for e in log if e[0] == "agent"][checks["kazakh_after"]:]
        if not later or not all(re.search(KAZAKH, t) for t in later):
            problems.append("answered not in Kazakh")
    for rx in checks.get("never", []):
        if re.search(rx, said, re.I):
            problems.append(f"said /{rx}/")
    if checks.get("service") and not any(e[0] == "tool" and e[1] == "service_info"
                                         and e[2].get("service_id") == checks["service"] for e in log):
        problems.append(f"no service_info {checks['service']}")
    return problems, log


def main():
    client = genai.Client(vertexai=True, project=os.environ["GCP_PROJECT"], location="global")
    only = [x for x in os.environ.get("ONLY", "").split(",") if x]
    failed = 0
    for name in SCENARIOS:
        if only and name not in only:
            continue
        problems, log = run(name, client)
        failed += bool(problems)
        print(f"{'FAIL' if problems else 'ok  '} {name} {'; '.join(problems)}")
        for e in log:
            if e[0] == "tool":
                args = {k: v for k, v in e[2].items() if k != "note"}
                print(f"       [{e[1]}] {json.dumps(args, ensure_ascii=False)[:110]}")
            else:
                print(f"       {'агент ' if e[0] == 'agent' else 'житель'}: {e[1][:150]}")
    print(f"\n{failed} of {len(only) or len(SCENARIOS)} failed, model {MODEL}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
