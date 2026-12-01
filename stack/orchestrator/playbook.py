"""Analyst layer 3: the seller learns from the reviews, a person decides what it learns.

    reviews (review.py) ──curate()──> proposals ──a person──> active rules ──apply()──> the seller's prompt
       lessons, mistakes,      daily, LLM      Twenty task:   approved      a block at the end of the prompt
       weak criteria,          curator         DONE = yes,    (max 15)      in agents, versioned, rollback
       operators' /rate                        deleted = no

curate(): the curator model reads the private-chat reviews since the last run (the judge's lesson, the mistakes,
criteria at 2 or below, the operators' /rate comments) with the active rules, the pending proposals and the seller's
prompt, and proposes up to MAX_PROPOSALS changes: add a rule, edit one, remove one. A pattern must show in two dialogs
or come from an operator; a rule is one line the seller can follow in a chat. Code then drops what the seller must
never be told (a sum of money, a promised time, a guarantee, «бот»), duplicates and anything over 250 characters.
Calls are left out: the voice agent has its own prompt (prompt.md).

Each proposal becomes a Twenty task «Правило продавца на одобрение» with the rule, why, and the dialogs it rests on.
sync() (every 10 min) reads the tasks: DONE applies the proposal, a deleted task rejects it. The CLI does the same:
    python3 playbook.py                     rules, proposals, versions
    python3 playbook.py curate              run the curator now
    python3 playbook.py approve|reject N    decide a proposal by hand
    python3 playbook.py retire N            take an active rule out of the prompt
    python3 playbook.py rollback            the previous version back into the prompt
apply() writes the active rules into the seller's systemPrompt between the markers below (bootstrap.py seller keeps
that block when it pushes seller-prompt.md again) and stores a version. review.py report compares the judge's scores
of private chats before and after the current version.
"""
import json, logging, os, re, sys, time

import cards
import review

log = logging.getLogger("playbook")
E = os.environ.get
AGENTS_URL = E("AGENTS_URL", "http://agents:3000/api").rstrip("/")
AGENTS_KEY = E("AGENTS_KEY", "")
SELLER = E("SELLER_BOT_NAME", "Продавец e-KNOT (тест)")
MODEL = E("CURATOR_MODEL", "gemini-3.8-flash-judge")
MAX_RULES, MAX_PROPOSALS, MAX_LEN = 15, 5, 250
START, END = "<!-- playbook:start -->", "<!-- playbook:end -->"
HEADER = ("\n\n## Правила из разборов (одобрены менеджером)\n\nЭти правила выросли из разборов настоящих диалогов. "
          "Они уточняют правила выше и не отменяют их.\n")
TASK_TITLE = "Правило продавца на одобрение"
DB, LOCK = review.DB, review.LOCK
DB.executescript("""
CREATE TABLE IF NOT EXISTS playbook_rules (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, why TEXT,
  evidence TEXT, op TEXT NOT NULL DEFAULT 'add', target INTEGER, status TEXT NOT NULL, task_id TEXT,
  proposed_at REAL NOT NULL, decided_at REAL, decided_by TEXT);
CREATE TABLE IF NOT EXISTS playbook_versions (version INTEGER PRIMARY KEY AUTOINCREMENT, rules TEXT NOT NULL,
  at REAL NOT NULL, note TEXT);
CREATE TABLE IF NOT EXISTS playbook_curation (id INTEGER PRIMARY KEY AUTOINCREMENT, last_review_id INTEGER NOT NULL,
  at REAL NOT NULL, proposed INTEGER NOT NULL);
""")

# What the seller must never be told, whoever approves it (dialog/check.py has the same for its replies).
FORBIDDEN = re.compile(r"\d[\d\s]*\s*(тенге|теңге|тг\b|₸|kzt)|гарантир|кепілдік|в\s+ближайшее\s+время|"
                       r"в\s+течение\s+\d|через\s+\d+\s*(час|мин|дн)|\bя\s*[—-]?\s*бот\b|искусственн\w+\s+интеллект",
                       re.I)

PROMPT = """Ты куратор плейбука ИИ-продавца e-KNOT (переписка в WhatsApp и Telegram с председателями ОСИ, членами
совета, УК и жильцами многоквартирных домов в Казахстане). Тебе дают свежие разборы диалогов (судья и операторы),
действующие правила плейбука, предложения, которые ещё ждут решения, и основной промпт продавца.

Предложи до {n} изменений плейбука: add (новое правило), edit (переписать правило target), remove (убрать правило
target, если разборы показывают, что оно вредит или устарело). Правило: одна строка до 200 символов, конкретное
действие продавца в переписке («Когда …, делай …»), применимое к похожим диалогам, а не пересказ одного случая.

Предлагай только то, что повторяется хотя бы в двух диалогах или о чём прямо написал оператор. Не повторяй то, что
уже есть в основном промпте, в действующих правилах или в предложениях. Правило не может противоречить основному
промпту, называть суммы и цены, обещать сроки или результат. Если нового повода нет, верни пустой список.
evidence: ссылки на диалоги из разборов (вида dm-124), на которых правило основано."""

SCHEMA = {"type": "object", "required": ["proposals"], "properties": {"proposals": {"type": "array", "items": {
    "type": "object", "required": ["op", "target", "text", "why", "evidence"],
    "properties": {"op": {"type": "string", "enum": ["add", "edit", "remove"]}, "target": {"type": "integer"},
                   "text": {"type": "string"}, "why": {"type": "string"},
                   "evidence": {"type": "array", "items": {"type": "string"}}}}}}}


# ---------------------------------------------------------------- state

def rows(sql, args=()):
    with LOCK:
        return DB.execute(sql, args).fetchall()


def run(sql, args=()):
    with LOCK:
        return DB.execute(sql, args)


def active():
    """[(id, text)] of the rules in force, oldest first."""
    return rows("SELECT id, text FROM playbook_rules WHERE status='active' ORDER BY id")


def pending():
    return rows("SELECT id, op, target, text, why, evidence, task_id FROM playbook_rules WHERE status='proposed' "
                "ORDER BY id")


def block(rules):
    """The prompt block for these rule texts ('' when none)."""
    if not rules:
        return ""
    return HEADER + START + "\n" + "\n".join(f"- {t}" for t in rules) + "\n" + END


def strip_block(prompt):
    """The prompt without our block (and the header before it)."""
    i = prompt.find(START)
    if i < 0:
        return prompt.rstrip()
    j = prompt.find(END, i)
    head = prompt[:i]
    h = head.rfind(HEADER.strip().split("\n")[0])
    if h >= 0:
        head = head[:h]
    return (head.rstrip() + (prompt[j + len(END):] if j >= 0 else "")).rstrip()


def allowed(text, have):
    """Why a proposed rule text is refused, or None."""
    t = (text or "").strip()
    if not t:
        return "пусто"
    if len(t) > MAX_LEN:
        return "длиннее 250 символов"
    if FORBIDDEN.search(t):
        return "сумма, срок, гарантия или «бот»"
    norm = lambda s: re.sub(r"\W+", " ", s.lower()).strip()  # noqa: E731
    if any(norm(t) == norm(h) for h in have):
        return "уже есть"
    return None


# ---------------------------------------------------------------- the seller in agents

def agents(method, path, body=None):
    return review.http(method, AGENTS_URL + path, body, {"Authorization": f"Bearer {AGENTS_KEY}",
                                                         "Accept": "application/json"}, timeout=30)


def seller():
    """(agent id, systemPrompt) of the seller, or (None, None)."""
    st, b = agents("GET", "/v1/agents")
    items = (b.get("items") or b.get("agents") or b.get("data") or []) if isinstance(b, dict) else (b or [])
    a = next((a for a in items if isinstance(a, dict) and a.get("name") == SELLER), None)
    if not a:
        return None, None
    st, full = agents("GET", f"/v1/agents/{a['id']}")
    full = (full or {}).get("agent") or full or {}
    return a["id"], full.get("systemPrompt") or a.get("systemPrompt") or ""


def apply(note):
    """The active rules into the seller's prompt; a new version. Returns the version number."""
    aid, prompt = seller()
    if not aid:
        raise RuntimeError(f"seller agent {SELLER!r} not found in agents")
    rules = [t for _, t in active()]
    new = strip_block(prompt) + block(rules)
    if new != prompt:
        st, b = agents("PATCH", f"/v1/agents/{aid}", {"systemPrompt": new})
        if st >= 300:
            raise RuntimeError(f"agents PATCH HTTP {st}: {str(b)[:200]}")
    cur = run("INSERT INTO playbook_versions (rules, at, note) VALUES (?,?,?)",
              (json.dumps(rules, ensure_ascii=False), time.time(), note[:300]))
    log.info("playbook v%s: %s rules (%s)", cur.lastrowid, len(rules), note)
    return cur.lastrowid


def retire(rid, by):
    """Take one active rule out of the prompt by hand. Returns the new version, or None if it was not active."""
    cur = run("UPDATE playbook_rules SET status='retired', decided_at=?, decided_by=? WHERE id=? AND status='active'",
              (time.time(), by, rid))
    return apply(f"правило #{rid} снял {by}") if cur.rowcount else None


def rollback():
    """The version before the current one back into force (rules as they were then)."""
    vs = rows("SELECT version, rules FROM playbook_versions ORDER BY version DESC LIMIT 2")
    if len(vs) < 2:
        raise RuntimeError("no earlier version")
    want = json.loads(vs[1][1])
    now = time.time()
    for rid, text in active():
        if text not in want:
            run("UPDATE playbook_rules SET status='retired', decided_at=?, decided_by='rollback' WHERE id=?", (now, rid))
    have = [t for _, t in active()]
    for text in want:
        if text not in have:
            run("INSERT INTO playbook_rules (text, op, status, proposed_at, decided_at, decided_by) "
                "VALUES (?, 'add', 'active', ?, ?, 'rollback')", (text, now, now))
    return apply(f"откат к версии {vs[1][0]}")


# ---------------------------------------------------------------- decisions

def decide(rid, approve, by):
    """Apply or reject one proposal. Returns the new version when the prompt changed, else None."""
    r = rows("SELECT op, target, text, status FROM playbook_rules WHERE id=?", (rid,))
    if not r or r[0][3] != "proposed":
        return None
    op, target, text, _ = r[0]
    now = time.time()
    if not approve:
        run("UPDATE playbook_rules SET status='rejected', decided_at=?, decided_by=? WHERE id=?", (now, by, rid))
        return None
    if op in ("edit", "remove") and target:
        run("UPDATE playbook_rules SET status='retired', decided_at=?, decided_by=? WHERE id=? AND status='active'",
            (now, by, target))
    if op == "remove":
        run("UPDATE playbook_rules SET status='done', decided_at=?, decided_by=? WHERE id=?", (now, by, rid))
    else:
        if len(active()) >= MAX_RULES:
            run("UPDATE playbook_rules SET status='rejected', decided_at=?, decided_by='limit' WHERE id=?", (now, rid))
            log.warning("playbook: proposal %s not applied, %s rules already", rid, MAX_RULES)
            return None
        run("UPDATE playbook_rules SET status='active', decided_at=?, decided_by=? WHERE id=?", (now, by, rid))
    return apply(f"{'правило' if op == 'add' else 'правка' if op == 'edit' else 'удаление'} #{rid} одобрил {by}")


def sync():
    """Read the proposals' tasks in Twenty: DONE approves, a deleted task rejects. Returns [(id, decision)]."""
    out = []
    props = [p for p in pending() if p[6]]
    if not props or not cards.TWENTY_KEY:
        return out
    d = cards.gql("query($ids: [UUID!]) { tasks(filter: {id: {in: $ids}}, first: 100) { edges { node { id status } } } }",
                  {"ids": [p[6] for p in props]})
    found = {e["node"]["id"]: e["node"] for e in d["tasks"]["edges"]}
    for p in props:
        t = found.get(p[6])
        if t is None:
            decide(p[0], False, "задача удалена")
            out.append((p[0], "rejected"))
        elif t.get("status") == "DONE":
            decide(p[0], True, "менеджер в Twenty")
            out.append((p[0], "approved"))
    return out


# ---------------------------------------------------------------- the curator

def material(since_id):
    """The private-chat reviews after since_id, as text for the curator, and the last review id."""
    rs = rows("SELECT id, ref, score, result FROM reviews WHERE kind='dm' AND id > ? ORDER BY id", (since_id,))
    rated = {}
    for kind, ref, human, comment in rows("SELECT kind, ref, human, comment FROM ratings WHERE kind='dm'"):
        rated.setdefault(ref, []).append((human, comment))
    parts = []
    for rid, ref, score, result in rs:
        r = json.loads(result)
        weak = [review.AGENT_RU[k] + f" {v}" for k, v in (r.get("agent") or {}).items() if 0 < v <= 2]
        line = [f"dm-{ref}: оценка {score}; итог {review.OUTCOMES.get((r.get('case') or {}).get('outcome'), '?')}"]
        if weak:
            line.append("слабо: " + ", ".join(weak))
        if r.get("mistakes"):
            line.append("ошибки: " + "; ".join(r["mistakes"]))
        if r.get("lesson"):
            line.append("урок судьи: " + r["lesson"])
        for human, comment in rated.get(str(ref), []):
            line.append(f"оператор: {human} из 5" + (f", «{comment}»" if comment else ""))
        parts.append("\n  ".join(line))
    return "\n".join(parts), (rs[-1][0] if rs else since_id)


def curate(call=None):
    """One curator run: new proposals stored and sent to Twenty as tasks. Returns the proposal ids."""
    last = rows("SELECT last_review_id FROM playbook_curation ORDER BY id DESC LIMIT 1")
    text, upto = material(last[0][0] if last else 0)
    if not text:
        return []
    _, prompt = seller()
    act, pend = active(), pending()
    user = ("Разборы:\n" + text + "\n\nДействующие правила (id: текст):\n"
            + ("\n".join(f"{i}: {t}" for i, t in act) or "нет")
            + "\n\nЖдут решения:\n" + ("\n".join(f"- {p[3]}" for p in pend) or "нет")
            + "\n\nОсновной промпт продавца:\n" + strip_block(prompt or "")[:9000])
    body = {"model": MODEL, "temperature": 0,
            "messages": [{"role": "system", "content": PROMPT.format(n=MAX_PROPOSALS)},
                         {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "playbook", "schema": SCHEMA,
                                                                       "strict": True}},
            "metadata": {"trace_name": "playbook-curator", "tags": ["playbook"]}}
    if call:
        raw = call(body)
    else:
        st, b = review.http("POST", f"{review.LLM_URL}/chat/completions", body,
                            {"Authorization": f"Bearer {review.LLM_KEY}"}, timeout=180)
        if st != 200:
            raise RuntimeError(f"curator HTTP {st}: {str(b)[:200]}")
        raw = b["choices"][0]["message"]["content"]
    have = [t for _, t in act] + [p[3] for p in pend]
    ids, active_ids = [], {i for i, _ in act}
    for p in (json.loads(raw or "{}").get("proposals") or [])[:MAX_PROPOSALS]:
        op, target = p.get("op"), int(p.get("target") or 0)
        if op not in ("add", "edit", "remove") or (op != "add" and target not in active_ids):
            continue
        text_ = re.sub(r"\s+", " ", str(p.get("text") or "")).strip().lstrip("-• ")
        if op == "remove":
            text_ = text_ or dict(act)[target]
        why_not = None if op == "remove" else allowed(text_, have)
        if why_not:
            log.info("curator proposal dropped (%s): %s", why_not, text_[:80])
            continue
        cur = run("INSERT INTO playbook_rules (text, why, evidence, op, target, status, proposed_at) "
                  "VALUES (?,?,?,?,?,'proposed',?)", (text_, str(p.get("why") or "")[:500],
                                                     json.dumps(p.get("evidence") or [], ensure_ascii=False)[:500],
                                                     op, target or None, time.time()))
        ids.append(cur.lastrowid)
        have.append(text_)
        try:
            run("UPDATE playbook_rules SET task_id=? WHERE id=?", (to_task(cur.lastrowid), cur.lastrowid))
        except Exception as e:  # the proposal stays; the CLI decides it, a later run does not repeat it
            log.warning("playbook task for proposal %s: %s", cur.lastrowid, str(e)[:200])
    run("INSERT INTO playbook_curation (last_review_id, at, proposed) VALUES (?,?,?)", (upto, time.time(), len(ids)))
    log.info("curator: %s proposals from reviews up to %s", len(ids), upto)
    return ids


def to_task(rid):
    if not cards.TWENTY_KEY:
        return None
    op, target, text, why, evidence = rows("SELECT op, target, text, why, evidence FROM playbook_rules WHERE id=?",
                                           (rid,))[0]
    old = dict(active()).get(target) if target else None
    links = ", ".join(f"[{e}]({cards.CW_PUBLIC}/app/accounts/{cards.CW_ACCOUNT_ID}/conversations/{e[3:]})"
                      if e.startswith("dm-") and e[3:].isdigit() and cards.CW_PUBLIC else e
                      for e in json.loads(evidence or "[]"))
    what = {"add": "Новое правило", "edit": "Правка правила", "remove": "Убрать правило"}[op]
    md = "\n\n".join(filter(None, [
        f"**{what}:** {text}", f"**Было:** {old}" if old and op == "edit" else None,
        f"**Почему:** {why}", f"**Из диалогов:** {links}" if links else None,
        "**Решение:** отметьте задачу выполненной, чтобы правило вошло в промпт продавца. Удалите задачу, чтобы "
        "отклонить. Действующие правила и откат: `python3 playbook.py` в контейнере orchestrator.",
        f"_ИИ-куратор плейбука, предложение #{rid}_"]))
    return cards.gql("mutation($d: TaskCreateInput!) { createTask(data: $d) { id } }",
                     {"d": {"title": f"{TASK_TITLE}: {text}"[:140], "status": "TODO",
                            "bodyV2": {"markdown": md}}})["createTask"]["id"]


# ---------------------------------------------------------------- report

def effect():
    """The judge's private-chat scores before and after the current version (None without a version)."""
    v = rows("SELECT version, at, rules FROM playbook_versions ORDER BY version DESC LIMIT 1")
    if not v:
        return None
    version, at, rules = v[0]
    def stats(where, args):
        latest = {}
        for ref, score in rows(f"SELECT ref, score FROM reviews WHERE kind='dm' AND score IS NOT NULL AND {where} "
                               "ORDER BY id", args):
            latest[ref] = score
        xs = list(latest.values())
        return (round(sum(xs) / len(xs), 2) if xs else None), len(xs)
    before, nb = stats("at < ?", (at,))
    after, na = stats("at >= ?", (at,))
    return {"version": version, "rules": len(json.loads(rules)), "since": time.strftime("%d.%m %H:%M", time.gmtime(at)),
            "score_before": before, "dialogs_before": nb, "score_after": after, "dialogs_after": na,
            "pending": len(pending())}


def show():
    print("Действующие правила:")
    for i, t in active():
        print(f"  #{i} {t}")
    print("Ждут решения:")
    for i, op, target, text, why, ev, task in pending():
        print(f"  #{i} {op}{f' #{target}' if target else ''}: {text}\n      почему: {why}\n      из: {ev}")
    for v, rules, at, note in rows("SELECT version, rules, at, note FROM playbook_versions ORDER BY version DESC "
                                   "LIMIT 5"):
        print(f"версия {v} {time.strftime('%d.%m %H:%M', time.gmtime(at))}: {len(json.loads(rules))} правил, {note}")
    print("эффект:", json.dumps(effect(), ensure_ascii=False))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    a = sys.argv[1:]
    if not a:
        show()
    elif a[0] == "curate":
        print(curate())
    elif a[0] in ("approve", "reject") and len(a) == 2 and a[1].isdigit():
        print(decide(int(a[1]), a[0] == "approve", "CLI"))
    elif a[0] == "retire" and len(a) == 2 and a[1].isdigit():
        print(retire(int(a[1]), "CLI"))
    elif a[0] == "rollback":
        print(rollback())
    elif a[0] == "sync":
        print(sync())
    else:
        sys.exit(__doc__)
