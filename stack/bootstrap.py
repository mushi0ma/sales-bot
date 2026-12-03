#!/usr/bin/env python3
"""First-run configuration of the stack. Runs ON the GCP VM (cd /srv/salesbot/stack && python3 -I bootstrap.py <step>).

Steps (idempotent where possible; secrets go to ~/secrets/*.env with mode 600 and are never printed):
  chatwoot   create test account + admin user in Chatwoot, mint its API token
  agents     first-run /setup of agents (token read from container logs), store admin credentials
  vault      agents vault entry for Gemini: the LiteLLM gateway (http://litellm:4000/v1, LITELLM_MASTER_KEY)
  connect    connect agents to Chatwoot (private docker network) and select the account
  operator   Chatwoot: the operator's buttons (macros: «🤖 Вернуть боту», «🧪 Допустить к тестам», «👤 Роль: …»,
             «📞 Позвонить: …» from voice/campaigns.json, «☎️ Звонки: …») + contact attributes «Тестировщик бота» and
             «Звонки (кто отвечает)»
  call-inbox CW_INBOX_ID agent|operator   who answers calls on a WhatsApp number when the contact has no policy
             (VOICE_AGENT_INBOXES in stack/.env; numbers not listed ring for the operator)
  testers    testers <contact_id>...: tick «Тестировщик бота» (the bot answers only them)
  tg-userbot API inbox «Telegram (userbot)» for the tg-userbot service (a real account, the Telegram channel):
             writes CW_TGU_* (inbox identifier and id, webhook secret, account id, operator token) to stack/.env,
             binds the seller (private chats), reruns 'group-watcher' (its user joins the inbox: Telegram groups);
             operator user «Оператор (телефон Telegram)» = groups into Chatwoot and the owner's phone messages
  tg-outreach TG_USER_ID TEXT   first message from Chatwoot to a member of an allowed group (via tg-userbot),
             then the hand-back macro: the agent answers the resident's reply
  return-to-bot CONV_ID   apply the hand-back macro to a Chatwoot conversation
  group-watcher  sales needs in WhatsApp groups (stack/group-watcher): Chatwoot user «e-KNOT (предложения)» in every
             inbox, account webhook (message_created, HMAC) to group-watcher, label salesbot-watch (an operator puts
             it on a group to let the service read it), contact attribute salesbot_optout; GW_* to stack/.env
  bind INBOX_ID   bind a Chatwoot inbox (mirror id from `inboxes`) to the seller
  bind-cw CW_INBOX_ID   same by the Chatwoot inbox id (e.g. a WhatsApp inbox just paired in the UI); syncs first
  seller     the sales agent «Продавец e-KNOT»: prompt agent/seller-prompt.md, knowledge base from
             group-watcher/services.json, kb/pages and agent/seller-objections.md (gemini-embedding-001, 1536),
             fact check, handoff to an e-KNOT manager, label `lead`; voice notes through stack/stt (Gemini) and
             photos through Gemini Flash
  inboxes    list inboxes known to agents
  all        chatwoot agents vault connect operator seller
"""
import json, os, pathlib, re, secrets, string, subprocess, sys, time, urllib.error, urllib.request

HOME = pathlib.Path.home()
STACK = pathlib.Path(__file__).resolve().parent
SECRETS = HOME / "secrets"
AGENTS = "http://127.0.0.1:3100/api"
MODEL = os.environ.get("AGENT_MODEL", "gemini-3.8-flash")
# Every model call goes to the LiteLLM gateway (stack/litellm/config.yaml): Gemini on Vertex AI, hard rate limits.
LLM_PROVIDER = "openai-compatible"
LLM_BASE = "http://litellm:4000/v1"
def _domain():
    env = STACK / ".env"
    lines = env.read_text().splitlines() if env.exists() else []
    return next((l.split("=", 1)[1] for l in lines if l.startswith("PUBLIC_DOMAIN=")), "") or sys.exit(
        "bootstrap: no PUBLIC_DOMAIN in stack/.env; run ./render-env.sh")


PUBLIC_URL = "https://" + _domain()
# production: the bot answers by itself (no /teste). Who it answers is BOT_AUDIENCE:
#   testers  (default) only contacts whose Chatwoot attribute "Тестировщик бота" (salesbot_tester) is ticked;
#   everyone any private chat (never a group).
AGENT_MODE = os.environ.get("AGENT_MODE", "production")
BOT_AUDIENCE = os.environ.get("BOT_AUDIENCE", "testers")
if AGENT_MODE not in ("test", "production") or BOT_AUDIENCE not in ("testers", "everyone"):
    sys.exit("AGENT_MODE must be test|production and BOT_AUDIENCE testers|everyone")
TESTER_ATTR = "salesbot_tester"
GROUNDING_MODEL = os.environ.get("GROUNDING_MODEL", "gemini-3.5-flash-lite")
# Second model for a failed turn. Gemini Flash now and then thinks and returns no text at all (finishReason STOP,
# no parts; LiteLLM passes it on as choices=[]), the same again on agents' one same-model retry: the turn needs
# another model. Also takes a 429 or timeout of the primary.
FALLBACK_MODEL = os.environ.get("FALLBACK_MODEL", "gemini-3.5-flash-lite")


def model_fallback(vault_id):
    return {"provider": LLM_PROVIDER, "model": FALLBACK_MODEL, "credentialRef": f"vault:{vault_id}"}
VAULT_NAME = "Gemini (Vertex via LiteLLM)"
CW_ACCOUNT = "УК Тестовая (ЖКХ)"
CW_EMAIL = "admin@salesbot.test"
AG_EMAIL = "admin@salesbot.test"


def die(msg):
    sys.exit(f"bootstrap: {msg}")


def read_env(name):
    p = SECRETS / name
    out = {}
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def write_env(name, data):
    SECRETS.mkdir(mode=0o700, exist_ok=True)
    p = SECRETS / name
    old = os.umask(0o077)
    try:
        p.write_text("".join(f"{k}={v}\n" for k, v in data.items()))
    finally:
        os.umask(old)
    p.chmod(0o600)
    print(f"  wrote {p} (600): {', '.join(data)}")


def gen_password():
    # Chatwoot policy: upper, lower, digit, special.
    core = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(20))
    return core + "Aa1!"


def compose(*args, stdin=None):
    return subprocess.run(["docker", "compose", *args], cwd=STACK, input=stdin, capture_output=True, text=True)


# ---------------------------------------------------------------- Chatwoot
CW_RUBY = r'''
require 'json'
email = ENV.fetch('BS_EMAIL'); pass = ENV.fetch('BS_PASS'); acc_name = ENV.fetch('BS_ACCOUNT')
acc = Account.find_by(name: acc_name) || Account.create!(name: acc_name, locale: 'ru')
u = User.find_by(email: email)
created = false
unless u
  u = SuperAdmin.new(name: 'Test Admin', email: email, password: pass, password_confirmation: pass)
  u.skip_confirmation!
  u.save!
  created = true
end
au = AccountUser.find_by(account: acc, user: u) || AccountUser.create!(account: acc, user: u, role: :administrator)
::Redis::Alfred.delete(::Redis::Alfred::CHATWOOT_INSTALLATION_ONBOARDING) rescue nil
at = AccessToken.find_or_create_by!(owner: u)
puts 'BS_JSON:' + JSON.generate({ account_id: acc.id, user_id: u.id, created: created, token: at.token })
'''


def step_chatwoot():
    cur = read_env("chatwoot-admin.env")
    pw = stack_env("CW_ADMIN_PASSWORD") or cur.get("CW_ADMIN_PASSWORD") or gen_password()
    # Secrets travel via stdin into a file inside the container, never via argv.
    script = "ENV['BS_EMAIL']=%s\nENV['BS_PASS']=%s\nENV['BS_ACCOUNT']=%s\n" % (
        json.dumps(CW_EMAIL), json.dumps(pw), json.dumps(CW_ACCOUNT)) + CW_RUBY
    r = compose("exec", "-T", "cw-rails", "sh", "-c",
                "umask 077; cat > /tmp/bs.rb && bundle exec rails runner /tmp/bs.rb; rc=$?; rm -f /tmp/bs.rb; exit $rc",
                stdin=script)
    m = re.search(r"^BS_JSON:(.*)$", r.stdout, re.M)
    if r.returncode != 0 or not m:
        die("chatwoot bootstrap failed:\n" + (r.stderr or r.stdout)[-1500:])
    res = json.loads(m.group(1))
    write_env("chatwoot-admin.env", {"CW_URL": PUBLIC_URL, "CW_ADMIN_EMAIL": CW_EMAIL,
                                     "CW_ADMIN_PASSWORD": pw, "CW_ACCOUNT_ID": str(res["account_id"]),
                                     "CW_API_TOKEN": res["token"]})
    print(f"  chatwoot: account {res['account_id']} '{CW_ACCOUNT}', admin {CW_EMAIL} (created={res['created']})")


# ---------------------------------------------------------------- agents HTTP
class Agents:
    def __init__(self):
        self.cookie = None
        self.tenant = None

    def req(self, method, path, body=None, ok=(200, 201, 204)):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.cookie:
            h["Cookie"] = self.cookie
        if self.tenant:
            h["x-tenant-id"] = str(self.tenant)
        r = urllib.request.Request(AGENTS + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=180) as resp:
                self._grab(resp)
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                payload = json.loads(raw)
            except Exception:
                payload = raw[:400].decode(errors="replace")
            if e.code in ok:
                return e.code, payload
            return e.code, payload

    def _grab(self, resp):
        # Secure cookie over http://127.0.0.1: keep it manually (cookiejar would refuse to send it).
        cookies = [c.split(";", 1)[0] for c in resp.headers.get_all("Set-Cookie") or []]
        if cookies:
            self.cookie = "; ".join(cookies)

    def login(self):
        cred = read_env("agents-admin.env")
        if not cred:
            die("no ~/secrets/agents-admin.env; run the 'agents' step first")
        st, b = self.req("POST", "/auth/login", {"email": cred["AGENTS_ADMIN_EMAIL"], "password": cred["AGENTS_ADMIN_PASSWORD"]})
        if st != 200 or not self.cookie:
            die(f"agents login failed: {st} {str(b)[:200]}")
        # The /setup admin is SUPER_ADMIN with no tenant of its own: target the tenant /setup created.
        st, me = self.req("GET", "/auth/me")
        self.tenant = (me or {}).get("defaultTenantId") or ((me or {}).get("user") or {}).get("tenantId")
        return self


def setup_token_from_logs():
    r = compose("logs", "--no-color", "agents")
    m = re.findall(r"/setup\?token=([A-Za-z0-9_\-.~%]+)", r.stdout + r.stderr)
    return m[-1] if m else None


def step_agents():
    if read_env("agents-admin.env"):
        Agents().login()
        print("  agents: admin already set up, login OK")
        return
    tok = setup_token_from_logs()
    if not tok:
        die("setup token not found in agents logs (is the container up? already set up?)")
    pw = stack_env("AGENTS_ADMIN_PASSWORD") or gen_password()
    a = Agents()
    st, b = a.req("POST", "/auth/setup", {"email": AG_EMAIL, "password": pw, "name": "Test Admin",
                                         "companyName": "УК Тестовая", "token": tok})
    if st not in (200, 201):
        die(f"agents /auth/setup failed: {st} {str(b)[:300]}")
    write_env("agents-admin.env", {"AGENTS_URL": "http://localhost:3100", "AGENTS_ADMIN_EMAIL": AG_EMAIL,
                                   "AGENTS_ADMIN_PASSWORD": pw})
    print("  agents: first admin created")


def as_list(b):
    """List endpoints answer {instance, <name>: [...], ...}: take the first list in the payload."""
    if isinstance(b, list):
        return b
    return next((v for v in (b or {}).values() if isinstance(v, list)), [])


def _walk(b):
    """Every value of a JSON answer, nested ones included."""
    if isinstance(b, dict):
        for v in b.values():
            yield from _walk(v)
    elif isinstance(b, list):
        for v in b:
            yield from _walk(v)
    else:
        yield b


def one(b):
    """Single-object endpoints answer {instance, <name>: {...}}: take the object that has an id."""
    if isinstance(b, dict) and "id" not in b:
        return next((v for v in b.values() if isinstance(v, dict) and "id" in v), b)
    return b


def find_vault(a):
    st, b = a.req("GET", "/v1/vault")
    items = as_list(b)
    for it in items:
        if it.get("name") == VAULT_NAME:
            return it
    return None


def step_vault():
    """The one model credential: the LiteLLM gateway's master key, kind openai_compatible, baseUrl LLM_BASE.
    Refreshed from stack/.env (Secret Manager) on every run. No /v1/vault/test: that probe runs behind the SSRF
    guard and answers blocked_url for an internal host; the real check is tests/scenarios.py."""
    a = Agents().login()
    key = stack_env("LITELLM_MASTER_KEY") or die("no LITELLM_MASTER_KEY in stack/.env; run ./render-env.sh")
    v = find_vault(a)
    if v:
        st, r = a.req("PUT", f"/v1/vault/{v['id']}", {"value": key, "baseUrl": LLM_BASE})
        if st >= 300:
            die(f"vault update failed: {st} {str(r)[:300]}")
        print(f"  vault: '{VAULT_NAME}' refreshed")
    else:
        st, b = a.req("POST", "/v1/vault", {"name": VAULT_NAME, "kind": "openai_compatible", "value": key,
                                            "baseUrl": LLM_BASE})
        if st not in (200, 201):
            die(f"vault create failed: {st} {str(b)[:300]}")
        print(f"  vault: '{VAULT_NAME}' stored (kind=openai_compatible, {LLM_BASE})")
    v = find_vault(a) or die("vault entry missing after create")
    if v.get("kind") != "openai_compatible" or (v.get("baseUrl") or "").rstrip("/") != LLM_BASE:
        die(f"vault '{VAULT_NAME}' must be kind openai_compatible with baseUrl {LLM_BASE}; got kind={v.get('kind')} "
            f"baseUrl={v.get('baseUrl')} — refusing (the key would go elsewhere)")


def find_agent(a, name=None):
    st, b = a.req("GET", "/v1/agents")
    items = as_list(b)
    return next((x for x in items if x.get("name") == (name or SELLER_NAME)), None)


def merged_settings(a, agent_id, blocks):
    st, cur = a.req("GET", f"/v1/agents/{agent_id}")
    if st != 200:
        die(f"agent read failed: {st} {str(cur)[:300]}")
    settings = dict(((cur or {}).get("agent") or cur or {}).get("settings") or {})
    settings.update(blocks)
    return settings


STT_VAULTS = ("STT (stack/stt, Gemini)", "STT (local whisper)")  # the name, then the old one it replaces
STT_BASE = "http://stt:8000/v1"
STT_MODEL = os.environ.get("STT_MODEL_ID", "gemini-3.5-flash-lite-stt")


def stt_block(a):
    """Voice notes: stack/stt answers agents' OpenAI-style transcription call with Gemini through LiteLLM. Its own
    vault entry holds STT_API_TOKEN (refreshed from stack/.env on every run)."""
    token = stack_env("STT_API_TOKEN") or die("no STT_API_TOKEN in stack/.env; run ./render-env.sh")
    st, b = a.req("GET", "/v1/vault")
    v = next((x for n in STT_VAULTS for x in as_list(b) if x.get("name") == n), None)
    if v:
        st, r = a.req("PUT", f"/v1/vault/{v['id']}", {"name": STT_VAULTS[0], "value": token, "baseUrl": STT_BASE})
        if st >= 300:
            die(f"stt vault update failed: {st} {str(r)[:300]}")
        print(f"  vault: '{STT_VAULTS[0]}' refreshed from stack/.env")
    else:
        st, v = a.req("POST", "/v1/vault", {"name": STT_VAULTS[0], "kind": "openai_compatible", "value": token,
                                            "baseUrl": STT_BASE})
        if st not in (200, 201):
            die(f"stt vault create failed: {st} {str(v)[:300]}")
        v = v.get("entry", v)
        print(f"  vault: '{STT_VAULTS[0]}' stored (kind=openai_compatible, {STT_BASE})")
    # NOTE: no /v1/vault/test here: that probe runs behind the SSRF guard and always answers blocked_url for
    # an internal host, while the STT call itself does not go through the guard. The real end-to-end check is
    # POST /v1/agents/:id/playground/audio/transcribe (see docs/SETUP.md).
    return {"enabled": True, "provider": "openai-compatible", "model": STT_MODEL, "language": "ru",
            "credentialRef": f"vault:{v['id']}"}


VISION_MODEL = os.environ.get("VISION_MODEL", "gemini-3.8-flash")
VISION_PROMPT = (
    "Опиши объективно содержимое изображения или документа от жильца многоквартирного дома. "
    "Перепиши весь видимый текст и цифры дословно. Если это счётчик — тип (вода холодная/горячая, электричество, газ, "
    "тепло), все цифры показаний как на табло (с разделителем, если он виден) и заводской номер. "
    "Если это неисправность или повреждение — что именно видно и где (труба, потолок, щиток, лифт, домофон). "
    "Если это квитанция или документ — его вид и все суммы, даты и реквизиты как написано. "
    "Не додумывай то, чего не видно; неразборчивое отметь как «неразборчиво». Отвечай только по-русски, без комментариев.")


def vision_block(v):
    """Photos and documents: Gemini Flash writes out what is on them before the turn."""
    return {"enabled": True, "provider": LLM_PROVIDER, "model": VISION_MODEL, "credentialRef": f"vault:{v['id']}",
            "extractionPrompt": VISION_PROMPT, "maxOutputTokens": 1000}


def check_gate(a, name=None):
    """Read the seller back: with BOT_AUDIENCE=testers the contact gate MUST be on with our rule, or strangers'
    messages reach the model."""
    ag = one(a.req("GET", f"/v1/agents/{find_agent(a, name)['id']}")[1])
    gate = (ag.get("settings") or {}).get("contactAuth") or {}
    conds = (gate.get("rule") or {}).get("conditions") or []
    if BOT_AUDIENCE == "testers" and not (gate.get("enabled") is True and any(c.get("key") == TESTER_ATTR for c in conds)
                                          and {"kind": "conversation_type", "type": "individual"} in conds):
        die(f"contact gate is NOT active on the agent (stored: {json.dumps(gate, ensure_ascii=False)[:200]})")
    print(f"  agent: mode={ag.get('mode')} gate={'testers only' if gate.get('enabled') else 'off'}")


def stack_env(name):
    for line in (STACK / ".env").read_text().splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip().strip("'\"")  # compose strips quotes too
    return None


def step_connect():
    a = Agents().login()
    cw = read_env("chatwoot-admin.env") or die("run 'chatwoot' first")
    st, b = a.req("GET", "/v1/chatwoot/deployment")
    body = {"baseUrl": "http://cw-rails:3000", "adminToken": cw["CW_API_TOKEN"],
            "webhookBaseUrl": "http://agents:3000", "publicUrl": PUBLIC_URL}
    if st == 200 and (b or {}).get("deployment"):
        st, b = a.req("PATCH", "/v1/chatwoot/deployment", body)
    else:
        st, b = a.req("POST", "/v1/chatwoot/deployment", body)
    print(f"  deployment: HTTP {st} {'' if st < 300 else str(b)[:400]}")
    st, b = a.req("PUT", "/v1/chatwoot/deployment/accounts", {"accountIds": [int(cw["CW_ACCOUNT_ID"])]})
    print(f"  accounts: HTTP {st} {'' if st < 300 else str(b)[:400]}")


def step_inboxes():
    a = Agents().login()
    st, b = a.req("GET", "/v1/chatwoot/inboxes")
    print(json.dumps(b, ensure_ascii=False, indent=1)[:3000])


def step_bind(inbox_id, name=None):
    a = Agents().login()
    ag = find_agent(a, name) or die(f"agent {name or SELLER_NAME!r} missing; run 'seller'")
    st, b = a.req("PATCH", f"/v1/chatwoot/inboxes/{inbox_id}", {"agentId": str(ag["id"])})
    print(f"  bind inbox {inbox_id} -> agent {ag['id']}: HTTP {st} {'' if st < 300 else str(b)[:400]}")
    # Chatwoot auto-assignment hands every new conversation to a human at once, and the bot never answers a
    # conversation a human holds (agents log: "bot silent by gate ... reason=taken_over"). Turn it off.
    st, b = a.req("GET", "/v1/chatwoot/inboxes")
    cw_inbox = next((i.get("chatwootInboxId") for i in as_list(b) if str(i.get("id")) == str(inbox_id)), None)
    cw = read_env("chatwoot-admin.env")
    if cw_inbox and cw:
        r = urllib.request.Request(
            f"http://127.0.0.1:3000/api/v1/accounts/{cw['CW_ACCOUNT_ID']}/inboxes/{cw_inbox}",
            json.dumps({"enable_auto_assignment": False}).encode(),
            {"api_access_token": cw["CW_API_TOKEN"], "Content-Type": "application/json"}, method="PATCH")
        with urllib.request.urlopen(r, timeout=30) as resp:
            print(f"  chatwoot inbox {cw_inbox}: auto-assignment off (HTTP {resp.status})")


EMBED_MODEL = os.environ.get("EMBED_MODEL", "gemini-embedding-001")


def embedding_credential(a, v):
    """Knowledge-base embeddings: gemini-embedding-001 through LiteLLM (1536 wide:
    stack/patches/agents-embedding-dimensions.patch + EMBEDDING_SEND_DIMENSIONS, LiteLLM maps `dimensions` to
    outputDimensionality). PUT /v1/tenant-settings/embedding stores ONLY credentialRef; the endpoint then comes from
    the vault entry, and only for kind openai_compatible (step 'vault' checks the kind and the address)."""
    st, b = a.req("PUT", "/v1/tenant-settings/embedding", {"credentialRef": f"vault:{v['id']}"})
    if st >= 300:
        die(f"embedding settings failed: {st} {str(b)[:300]}")
    st, ts = a.req("GET", "/v1/tenant-settings")
    stored = ((ts or {}).get("settings") or ts or {}).get("embedding", {}).get("credentialRef")
    if stored != f"vault:{v['id']}":
        die(f"embedding credential is {stored!r}, expected vault:{v['id']} — refusing to index")
    print(f"  embedding credential -> vault:{v['id']} (verified)")
def search_smoke(a, kb, q):
    st, r = a.req("POST", "/v1/knowledge/search", {"query": q, "knowledgeBaseIds": [str(kb["id"])], "limit": 1})
    hit = (as_list(r) or [{}])[0]
    print(f"  search {q!r}: HTTP {st} | {(hit.get('content') or hit.get('text') or str(r))[:90]!r}")


def upsert_kb(a, name, description, docs):
    """A knowledge base that mirrors the given [(title, text), ...] (documents replaced on every run), indexed
    before returning."""
    st, b = a.req("GET", "/v1/knowledge/bases")
    kb = next((k for k in as_list(b) if k.get("name") == name), None)
    if not kb:
        st, kb = a.req("POST", "/v1/knowledge/bases", {"name": name, "description": description,
                                                       "embeddingModel": EMBED_MODEL})
        kb = one(kb)
        print(f"  knowledge base: HTTP {st} id={kb.get('id')}")
    elif kb.get("embeddingModel") != EMBED_MODEL:  # each base names its own model; the default is OpenAI's
        st, _ = a.req("PATCH", f"/v1/knowledge/bases/{kb['id']}", {"embeddingModel": EMBED_MODEL})
        print(f"  knowledge base {kb['id']}: embeddingModel -> {EMBED_MODEL} HTTP {st}")
    st, b = a.req("GET", f"/v1/knowledge/bases/{kb['id']}/documents")
    for d in as_list(b):  # replace, so the base always mirrors the file
        a.req("DELETE", f"/v1/knowledge/documents/{d['id']}")
    ids = []
    for title, text in docs:
        st, doc = a.req("POST", f"/v1/knowledge/bases/{kb['id']}/documents", {"title": title, "text": text})
        doc = one(doc)
        if st >= 300 or not isinstance(doc, dict) or "id" not in doc:
            die(f"document '{title}': HTTP {st} {str(doc)[:200]}")
        ids.append((title, doc["id"]))
    for title, doc_id in ids:
        for _ in range(30):
            st, d = a.req("GET", f"/v1/knowledge/documents/{doc_id}")
            d = one(d)
            if d.get("status") not in ("PENDING", "PROCESSING", "INDEXING"):
                break
            time.sleep(2)
        print(f"  indexed '{title}': status={d.get('status')} chunks={d.get('chunkCount', d.get('chunks'))} "
              f"{str(d.get('error') or '')[:200]}")
    return kb


SELLER_NAME = "Продавец e-KNOT (тест)"
SELLER_KB = "Услуги e-KNOT (eknot.me)"
SELLER_NATIVE = ["handoff_to_human", "private_note", "set_labels", "get_current_time"]


def seller_knowledge_docs():
    """Catalog (one source with group-watcher), page snapshots of eknot.me (stack/kb/refresh.py) and objections."""
    docs = [("Услуги e-KNOT: каталог", seller_knowledge_text()),
            ("Возражения и ответы", (STACK / "agent" / "seller-objections.md").read_text(encoding="utf-8"))]
    for page in sorted((STACK / "kb" / "pages").glob("*.md")):
        text = page.read_text(encoding="utf-8")
        docs.append((f"Страница сайта: {text.splitlines()[0].lstrip('# ').strip()}", text))
    return docs


def seller_knowledge_text():
    """The seller's knowledge base from the same catalog group-watcher matches needs against (one source)."""
    d = json.loads((STACK / "group-watcher" / "services.json").read_text(encoding="utf-8"))
    c = d["company"]
    parts = ["УСЛУГИ И ПРОДУКТЫ E-KNOT (по сайтам eknot.me и zhkh.zerde.site, прочитано 24.11.2026).",
             f"Цены. {c['prices']}",
             f"Контакты e-KNOT. Сайт {c['site']}; связаться: {c['contact']}; поддержка в Telegram: "
             f"{c['support_telegram']}. Приложение E-KNOT: Android {c['app_android']}, iPhone {c['app_ios']}."]
    for sv in d["services"]:
        parts.append(f"\n{sv['name']}.\nСсылка: {sv['url']}\nЧто это: {sv['what']}\n{sv['details']}\n"
                     f"Когда нужно: {sv['signals']}.")
    return "\n".join(parts) + "\n"


PLAYBOOK_HEADER = "## Правила из разборов (одобрены менеджером)"  # orchestrator/playbook.py HEADER


def step_seller():
    """The sales agent (answers residents after group-watcher's offer, and anyone who writes the WhatsApp number):
    Gemini Flash, knowledge base of e-KNOT services, fact check on Flash-Lite, handoff = e-KNOT manager, voice notes
    and photos. Bind its inbox with `bind-cw <id>`."""
    a = Agents().login()
    v = find_vault(a) or die("vault entry missing; run 'vault'")
    settings = {
        "stt": stt_block(a),
        "vision": vision_block(v),
        "handoff": {"mode": "route", "instructions":
                    "Передай менеджеру e-KNOT, если председатель, член совета или УК хочет подключить услугу или "
                    "расчёт, человек просит живого человека или жалуется, или нужен факт, которого нет в базе знаний. "
                    "Вопрос о цене сам по себе не повод: сначала узнай, кто собеседник."},
        # 3 s: a quick burst of messages is one turn; group-watcher reads the facts (~2 s) before the window closes.
        "debounce": {"enabled": True, "windowSeconds": 3, "maxWindowSeconds": 30, "maxMessagesPerBurst": 10},
        "modelFallback": model_fallback(v["id"]),
        # Short balloons with "typing..." proportional to the words, fast enough not to read as a delay.
        # The pause comes before every balloon, the first included, on top of the model's own seconds: keep it short.
        "split": {"enabled": True, "maxChars": 280, "typingWpm": 400, "minDelayMs": 200, "maxDelayMs": 800,
                  "maxChunks": 4},
        # group-watcher writes the offer of this conversation here (watcher.py OFFER_ATTR); shown in the prompt.
        # salesbot_optout: the person wrote «стоп»; the seller still answers when they write first (prompt rule 9).
        # salesbot_profile: role, house, apartments the person already gave (group-watcher, dialog/extract.py).
        # salesbot_next: the next step of the sale chosen in code from those facts (dialog/policy.py, prompt rule 11).
        # salesbot_kb: the knowledge passages group-watcher found for the person's last message (prompt rule 1): the
        # seller answers from them without its own search step, about 3 s faster (agents ATTRIBUTE_VALUE_MAX patch).
        "attributeContext": {"conversation": ["salesbot_offer", "salesbot_next", "salesbot_kb",
                                              "salesbot_kb_more"], "contact": ["salesbot_optout", "salesbot_profile"],
                             "task": []},
        # Level 4 before delivery: agents asks group-watcher (dialog/check.py guard()) about every reply; a broken rule
        # comes back with the part cut out, never a block. Down or slow (15 s) = the reply goes out unchecked (pass).
        # http to a service name needs stack/patches/agents-external-check-internal-targets.patch + SSRF_INTERNAL_TARGETS.
        "guardrails": {"enabled": True, "input": {"enabled": False}, "output": {"enabled": False}, "onFailure": "pass",
                       "external": {"url": "http://group-watcher:8080/guardrail", "credentialRef": None,
                                    "sendToolValues": True},
                       "factualGrounding": {"enabled": True, "action": "revise", "contextMessages": 6,
                                            "sourceTools": ["search_knowledge"], "provider": LLM_PROVIDER,
                                            "model": GROUNDING_MODEL, "credentialRef": f"vault:{v['id']}"}},
        "contactAuth": ({"enabled": True, "rule": {"kind": "all", "conditions": [
                            {"kind": "attribute", "scope": "contact", "key": TESTER_ATTR, "equals": "true"},
                            {"kind": "conversation_type", "type": "individual"}]},
                         "denyMessage": None, "handoffEnabled": False, "operatorNoteEnabled": False}
                        if BOT_AUDIENCE == "testers" else
                        {"enabled": True, "rule": {"kind": "conversation_type", "type": "individual"},
                         "denyMessage": None, "handoffEnabled": False, "operatorNoteEnabled": False}),
    }
    body = {"name": SELLER_NAME, "systemPrompt": (STACK / "agent" / "seller-prompt.md").read_text(encoding="utf-8"),
            "enabled": True, "mode": AGENT_MODE, "kind": "text",
            "modelConfig": {"provider": LLM_PROVIDER, "model": MODEL, "credentialRef": f"vault:{v['id']}",
                            "temperature": 0.4},
            "settings": settings}
    cur = find_agent(a, SELLER_NAME)
    if cur:
        body["settings"] = merged_settings(a, cur["id"], settings)
        # The approved rules from the reviews (orchestrator/playbook.py) live at the end of the prompt in agents,
        # not in seller-prompt.md: keep that block when the file is pushed again.
        st, full = a.req("GET", f"/v1/agents/{cur['id']}")
        live = ((full or {}).get("agent") or full or {}).get("systemPrompt") or ""
        i = live.find(PLAYBOOK_HEADER)
        if i >= 0 and "<!-- playbook:end -->" in live[i:]:
            body["systemPrompt"] = body["systemPrompt"].rstrip() + "\n\n" + live[i:live.index("<!-- playbook:end -->", i)
                                                                               + len("<!-- playbook:end -->")]
            print("  seller prompt: the approved playbook block kept")
        st, b = a.req("PATCH", f"/v1/agents/{cur['id']}", body)
    else:
        st, b = a.req("POST", "/v1/agents", body)
    if st >= 300:
        die(f"seller agent: HTTP {st} {str(b)[:400]}")
    ag = find_agent(a, SELLER_NAME) or die("seller agent not found after save")
    print(f"  seller agent id={ag['id']} model={MODEL} stt={STT_MODEL} vision={VISION_MODEL} HTTP {st}")
    check_gate(a, SELLER_NAME)
    embedding_credential(a, v)
    kb = upsert_kb(a, SELLER_KB, "services.json + stack/kb/pages + agent/seller-objections.md", seller_knowledge_docs())
    st, cur = a.req("GET", f"/v1/agents/{ag['id']}/tool-selections")
    keep = [g for g in (cur or {}).get("grants", []) if g.get("source") not in ("NATIVE", "RAG")]
    st, r = a.req("PUT", f"/v1/agents/{ag['id']}/tool-selections", {"grants": keep + [
        {"source": "NATIVE", "enabledTools": SELLER_NATIVE},
        {"source": "RAG", "knowledgeBaseIds": [str(kb["id"])], "enabledTools": ["search_knowledge"]}]})
    if st >= 300:
        die(f"seller grants: HTTP {st} {str(r)[:300]}")
    print(f"  seller grants: natives={SELLER_NATIVE} + search_knowledge over base {kb['id']}")
    st, b = cw_api("GET", "/labels")
    if not any(l.get("title") == "lead" for l in (b or {}).get("payload", [])):
        st, _ = cw_api("POST", "/labels", {"title": "lead", "color": "#F57C00", "show_on_sidebar": True,
                                           "description": "Продавец: человек хочет подключение или расчёт"})
    print(f"  label 'lead': HTTP {st}")
    for q in ("как работает обзвон должников", "сколько стоит онлайн собрание расширенный",
              "что делать если не собирается кворум", "председатель против"):
        search_smoke(a, kb, q)


# ---------------------------------------------------------------- Chatwoot operator side
def cw_api(method, path, body=None):
    cw = read_env("chatwoot-admin.env") or die("run 'chatwoot' first")
    r = urllib.request.Request(f"http://127.0.0.1:3000/api/v1/accounts/{cw['CW_ACCOUNT_ID']}{path}",
                               json.dumps(body).encode() if body is not None else None,
                               {"api_access_token": cw["CW_API_TOKEN"], "Content-Type": "application/json"},
                               method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:400]


MACRO_NAME = "🤖 Вернуть боту"
CALL_POLICY_ATTR = "salesbot_call_policy"  # watcher.py CALL_POLICY_ATTR; Chatwoot reads it on every WhatsApp call
BUTTON_PREFIXES = ("🧪 ", "👤 ", "📞 ", "☎️ ")  # macros the 'operator' step owns besides MACRO_NAME


def operator_buttons():
    """[(macro name, command)]: each macro writes the command as a private note, group-watcher carries it out and
    answers with a note (watcher.py button_command and call_command)."""
    camp = json.loads((STACK / "voice" / "campaigns.json").read_text(encoding="utf-8"))
    return ([("🧪 Допустить к тестам", "/tester on")]
            + [(f"👤 Роль: {label}", f"/role {key}") for key, label in (
                ("chairman", "председатель ОСИ"), ("council", "член совета"), ("uk", "УК"), ("owner", "собственник"),
                ("resident", "жилец"))]
            + [(f"📞 Позвонить: {v.get('title', k)}", f"/call {k}") for k, v in camp.items() if not k.startswith("_")]
            + [("☎️ Звонки: берёт агент", "/calls agent"), ("☎️ Звонки: только оператор", "/calls operator"),
               ("☎️ Звонки: отклонять", "/calls reject"), ("☎️ Звонки: как у номера", "/calls default")])


def step_operator():
    """Chatwoot side of the operator's work: the 'Вернуть боту' macro (unassign + pending: the bot answers the next
    message, with the operator's replies in its memory), the buttons (operator_buttons) and the contact attributes
    that admit testers to the bot and say who answers a person's calls."""
    st, b = cw_api("GET", "/macros")
    macros = b.get("payload", b) if isinstance(b, dict) else (b if isinstance(b, list) else [])
    want = {MACRO_NAME: [{"action_name": "remove_assigned_agent", "action_params": []},
                         {"action_name": "change_status", "action_params": ["pending"]},
                         {"action_name": "add_private_note", "action_params": [
                             "Диалог возвращён боту: он ответит на следующее сообщение жильца и помнит переписку с "
                             "оператором."]}]}
    want.update({name: [{"action_name": "add_private_note", "action_params": [cmd]}] for name, cmd in operator_buttons()})
    for name, actions in want.items():
        m = next((x for x in macros if x.get("name") == name), None)
        body = {"name": name, "visibility": "global", "actions": actions}
        st, r = cw_api("PATCH" if m else "POST", f"/macros/{m['id']}" if m else "/macros", body)
        print(f"  macro '{name}': HTTP {st} {'' if st < 300 else r}")
    for m in macros:  # a button that is no longer offered (a campaign removed): gone
        if m.get("name", "").startswith(BUTTON_PREFIXES) and m["name"] not in want:
            st, _ = cw_api("DELETE", f"/macros/{m['id']}")
            print(f"  macro '{m['name']}': removed HTTP {st}")
    # Chatwoot's conversation list opens on "Open", but a conversation the bot is handling is "pending": with the
    # bot answering by itself the default view looks empty. Show every status to the admin.
    cw = read_env("chatwoot-admin.env")
    h = {"api_access_token": cw["CW_API_TOKEN"], "Content-Type": "application/json"}
    with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:3000/api/v1/profile", headers=h)) as r:
        ui = json.load(r).get("ui_settings") or {}
    ui["conversations_filter_by"] = {**(ui.get("conversations_filter_by") or {}), "status": "all"}
    urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:3000/api/v1/profile", json.dumps(
        {"profile": {"ui_settings": ui}}).encode(), h, method="PUT")).close()
    print("  admin conversation list: status filter = all")
    st, b = cw_api("GET", "/custom_attribute_definitions?attribute_model=1")
    defs = b if isinstance(b, list) else []
    if not any(d.get("attribute_key") == TESTER_ATTR for d in defs):
        st, r = cw_api("POST", "/custom_attribute_definitions", {
            "attribute_display_name": "Тестировщик бота", "attribute_key": TESTER_ATTR,
            "attribute_display_type": "checkbox", "attribute_model": "contact_attribute",
            "attribute_description": "Бот отвечает только контактам с этой галочкой (тестовая среда)"})
        print(f"  contact attribute '{TESTER_ATTR}': HTTP {st} {'' if st < 300 else r}")
    else:
        print(f"  contact attribute '{TESTER_ATTR}': exists")
    if not any(d.get("attribute_key") == CALL_POLICY_ATTR for d in defs):
        st, r = cw_api("POST", "/custom_attribute_definitions", {
            "attribute_display_name": "Звонки (кто отвечает)", "attribute_key": CALL_POLICY_ATTR,
            "attribute_display_type": "list", "attribute_values": ["Агент", "Оператор", "Отклонять"],
            "attribute_model": "contact_attribute",
            "attribute_description": "Кто отвечает на звонки человека в WhatsApp; пусто: как у номера. Кнопки «☎️ Звонки»"})
        print(f"  contact attribute '{CALL_POLICY_ATTR}': HTTP {st} {'' if st < 300 else r}")
    else:
        print(f"  contact attribute '{CALL_POLICY_ATTR}': exists")


def step_call_inbox(inbox_id, mode):
    """Who answers calls on a WhatsApp number when the contact has no policy: the inbox ids in VOICE_AGENT_INBOXES
    (stack/.env) go to the voice agent, every other number rings for the operator."""
    if not (inbox_id.isdigit() and mode in ("agent", "operator")):
        die("usage: call-inbox CW_INBOX_ID agent|operator")
    cur = {i.strip() for i in (stack_env("VOICE_AGENT_INBOXES") or "").split(",") if i.strip()}
    new = sorted((cur | {inbox_id}) if mode == "agent" else (cur - {inbox_id}), key=int)
    set_stack_env({"VOICE_AGENT_INBOXES": ",".join(new)})
    print(f"  calls with no contact policy: the voice agent on inbox(es) {', '.join(new) or 'none'}, "
          "the operator's phone on every other number")
    print("  next: docker compose up -d cw-rails cw-sidekiq group-watcher")


def step_testers(ids):
    """Tick 'Тестировщик бота' on the given contact ids (explicit only: a blanket "all" would also admit a stranger who
    already wrote to the real SIM or the bot). Prints ids only, never names or phones."""
    if not all(i.isdigit() for i in ids):
        die("usage: testers <contact_id>...  (ids from Chatwoot → Contacts)")
    for cid in ids:
        st, r = cw_api("PATCH", f"/contacts/{cid}", {"custom_attributes": {TESTER_ATTR: True}})
        print(f"  contact {cid}: tester HTTP {st}")


def bind_cw_inbox(cw_inbox_id, name=None):
    """Make agents see a Chatwoot inbox it has not mirrored yet, then bind it to the agent."""
    a = Agents().login()
    # agents mirrors inboxes on its own schedule; ask it to read Chatwoot's list now.
    st, b = a.req("GET", "/v1/chatwoot/deployment")
    inst = ((b or {}).get("deployment") or {}).get("instanceId") or ((b or {}).get("deployment") or {}).get("id")
    if inst:
        st, _ = a.req("POST", f"/v1/chatwoot/instances/{inst}/sync-inboxes")
        print(f"  agents: sync-inboxes HTTP {st}")
    for _ in range(10):
        st, b = a.req("GET", "/v1/chatwoot/inboxes")
        mine = next((i for i in as_list(b) if str(i.get("chatwootInboxId")) == str(cw_inbox_id)), None)
        if mine:
            break
        time.sleep(3)
    if not mine:
        die("agents does not list the new inbox yet; run 'connect', then 'bind <id>' (ids: 'inboxes')")
    step_bind(mine["id"], name)


def set_stack_env(values):
    """Set KEY=value lines in stack/.env (600), replacing existing keys. Prints names only."""
    p = STACK / ".env"
    lines = [l for l in p.read_text().splitlines() if l.split("=", 1)[0] not in values]
    p.write_text("\n".join(lines + [f"{k}={v}" for k, v in values.items()]) + "\n")
    p.chmod(0o600)
    print(f"  stack/.env: {', '.join(values)}")


TGU_INBOX = "Telegram (userbot)"
TGU_OPERATOR_EMAIL = "tg-phone@salesbot.test"
TGU_OPERATOR_RUBY = r'''
require 'json'; require 'securerandom'
acc = Account.find(ENV.fetch('CW_ACCOUNT_ID').to_i); inbox = acc.inboxes.find(ENV.fetch('TGU_INBOX_ID').to_i)
u = User.find_by(email: ENV.fetch('TGU_EMAIL'))
unless u
  u = User.new(email: ENV.fetch('TGU_EMAIL'), name: 'Оператор (телефон Telegram)', password: SecureRandom.base64(24) + 'aA1!')
  u.skip_confirmation!
  u.save!
end
AccountUser.find_or_create_by!(account: acc, user: u) { |au| au.role = :agent }
InboxMember.find_or_create_by!(inbox: inbox, user: u)
token = u.access_token || u.create_access_token
STDOUT.write('TGU_JSON:' + JSON.generate({ user_id: u.id, token: token.token }) + "\n")
'''
TGU_WEBHOOK = "http://tg-userbot:8080/chatwoot"


def step_tg_userbot():
    st, b = cw_api("GET", "/inboxes")
    inbox = next((i for i in (b or {}).get("payload", []) if i.get("name") == TGU_INBOX), None)
    if inbox is None:
        st, inbox = cw_api("POST", "/inboxes", {"name": TGU_INBOX,
                                                "channel": {"type": "api", "webhook_url": TGU_WEBHOOK}})
        if st >= 300:
            die(f"API inbox: HTTP {st} {str(inbox)[:300]}")
        print(f"  chatwoot: created API inbox {inbox['id']} «{TGU_INBOX}»")
    st, full = cw_api("GET", f"/inboxes/{inbox['id']}")
    if full.get("webhook_url") != TGU_WEBHOOK:
        die(f"inbox {inbox['id']} webhook_url is not {TGU_WEBHOOK}; fix it in Chatwoot inbox settings")
    if not (full.get("inbox_identifier") and full.get("secret")):
        die("inbox API did not return inbox_identifier/secret (admin token required)")
    cw = read_env("chatwoot-admin.env")
    # The owner's phone messages are mirrored as an operator's: a dedicated agent user with only this inbox.
    env = dict(os.environ, CW_ACCOUNT_ID=cw["CW_ACCOUNT_ID"], TGU_INBOX_ID=str(inbox["id"]), TGU_EMAIL=TGU_OPERATOR_EMAIL)
    r = subprocess.run(["docker", "compose", "exec", "-T", "-e", "CW_ACCOUNT_ID", "-e", "TGU_INBOX_ID", "-e", "TGU_EMAIL",
                        "cw-rails", "sh", "-c", "umask 077; cat > /tmp/tgu.rb && bundle exec rails runner /tmp/tgu.rb; "
                        "rc=$?; rm -f /tmp/tgu.rb; exit $rc"], cwd=STACK, input=TGU_OPERATOR_RUBY, capture_output=True,
                       text=True, env=env)
    m = re.search(r"^TGU_JSON:(.*)$", r.stdout, re.M)
    if r.returncode != 0 or not m:
        die("operator user failed (output withheld: it may hold a token); rerun the runner by hand to debug")
    op = json.loads(m.group(1))
    print(f"  chatwoot: operator user {op['user_id']} ({TGU_OPERATOR_EMAIL}), agent of inbox {inbox['id']} only")
    set_stack_env({"CW_TGU_INBOX_IDENTIFIER": full["inbox_identifier"], "CW_TGU_WEBHOOK_SECRET": full["secret"],
                   "CW_TGU_ACCOUNT_ID": cw["CW_ACCOUNT_ID"], "CW_TGU_OPERATOR_TOKEN": op["token"],
                   "CW_TGU_INBOX_ID": str(inbox["id"])})
    # Private chats go to the seller, as WhatsApp's; group-watcher joins the inbox to read and answer its groups.
    bind_cw_inbox(inbox["id"])
    step_group_watcher()
    print("  next: docker compose up -d group-watcher && docker compose --profile tg-userbot up -d --build "
          "tg-userbot (login once first, see SETUP.md)")


def step_tg_outreach(tg_user_id, text):
    """First contact (plan v2: operator approved an offer): a conversation for the Telegram user in the userbot inbox
    and an outgoing message in it. tg-userbot sends it only to members of an allowed group."""
    tg_user_id.isdigit() or die("usage: tg-outreach TG_USER_ID TEXT")
    ident = stack_env("CW_TGU_INBOX_IDENTIFIER") or die("run 'tg-userbot' first")
    base = f"http://127.0.0.1:3000/public/api/v1/inboxes/{ident}"

    def post(url, body):
        r = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(r, timeout=30) as resp:
            return json.load(resp)

    # Finds the contact by identifier when it exists (the bridge made it on a private message); new contact_inbox.
    c = post(f"{base}/contacts", {"identifier": f"tg:{tg_user_id}", "name": f"tg {tg_user_id}"})
    src, contact = c["source_id"], c
    conv = post(f"{base}/contacts/{src}/conversations", {})["id"]
    if BOT_AUDIENCE == "testers":
        step_testers([str(contact["id"])])
    st, m = cw_api("POST", f"/conversations/{conv}/messages", {"content": text, "message_type": "outgoing"})
    print(f"  contact {contact['id']}, conversation {conv}: message HTTP {st} (tg-userbot log shows the send)")
    return_to_bot(conv)


GW_EMAIL = "offers@salesbot.test"
GW_URL = "http://group-watcher:8080/chatwoot"
GW_LABEL = "salesbot-watch"
OPTOUT_ATTR = "salesbot_optout"
PROFILE_ATTR = "salesbot_profile"  # watcher.py: role, house, apartments from the person's words
PORTRAIT_ATTR = "salesbot_portrait"  # watcher.py + portrait.py: portrait and buyer rating, for the operator only
GW_RUBY = r'''
require 'json'; require 'securerandom'
acc = Account.find(ENV.fetch('CW_ACCOUNT_ID').to_i)
u = User.find_by(email: ENV.fetch('GW_EMAIL'))
unless u
  u = User.new(email: ENV.fetch('GW_EMAIL'), name: 'e-KNOT (предложения)', password: SecureRandom.base64(24) + 'aA1!')
  u.skip_confirmation!
  u.save!
end
AccountUser.find_or_create_by!(account: acc, user: u) { |au| au.role = :agent }
acc.inboxes.each { |i| InboxMember.find_or_create_by!(inbox: i, user: u) }
token = u.access_token || u.create_access_token
STDOUT.write('GW_JSON:' + JSON.generate({ user_id: u.id, inboxes: acc.inboxes.count, token: token.token }) + "\n")
'''


def step_group_watcher():
    """group-watcher's Chatwoot side. Rerun after adding an inbox (the user joins every inbox)."""
    cw = read_env("chatwoot-admin.env") or die("run 'chatwoot' first")
    env = dict(os.environ, CW_ACCOUNT_ID=cw["CW_ACCOUNT_ID"], GW_EMAIL=GW_EMAIL)
    r = subprocess.run(["docker", "compose", "exec", "-T", "-e", "CW_ACCOUNT_ID", "-e", "GW_EMAIL",
                        "cw-rails", "sh", "-c", "umask 077; cat > /tmp/gw.rb && bundle exec rails runner /tmp/gw.rb; "
                        "rc=$?; rm -f /tmp/gw.rb; exit $rc"], cwd=STACK, input=GW_RUBY, capture_output=True,
                       text=True, env=env)
    m = re.search(r"^GW_JSON:(.*)$", r.stdout, re.M)
    if r.returncode != 0 or not m:
        die("offers user failed (output withheld: it may hold a token); rerun the runner by hand to debug")
    u = json.loads(m.group(1))
    print(f"  chatwoot: user {u['user_id']} ({GW_EMAIL}), member of {u['inboxes']} inbox(es)")
    st, b = cw_api("GET", "/labels")
    if not any(l.get("title") == GW_LABEL for l in (b or {}).get("payload", [])):
        st, _ = cw_api("POST", "/labels", {"title": GW_LABEL, "color": "#2E7D32", "show_on_sidebar": True,
                                           "description": "group-watcher читает эту группу и ищет потребности"})
    print(f"  label '{GW_LABEL}': HTTP {st}")
    st, b = cw_api("GET", "/custom_attribute_definitions?attribute_model=1")
    defs = b if isinstance(b, list) else (b or {}).get("payload", [])
    if not any(d.get("attribute_key") == OPTOUT_ATTR for d in defs):
        st, _ = cw_api("POST", "/custom_attribute_definitions", {
            "attribute_display_name": "Отказ от предложений", "attribute_key": OPTOUT_ATTR,
            "attribute_display_type": "checkbox", "attribute_model": "contact_attribute",
            "attribute_description": "Человек написал «стоп»: group-watcher ему не пишет"})
    print(f"  contact attribute '{OPTOUT_ATTR}': HTTP {st}")
    if not any(d.get("attribute_key") == PROFILE_ATTR for d in defs):
        st, _ = cw_api("POST", "/custom_attribute_definitions", {
            "attribute_display_name": "Со слов человека", "attribute_key": PROFILE_ATTR,
            "attribute_display_type": "text", "attribute_model": "contact_attribute",
            "attribute_description": "Роль, дом и число квартир из лички, проверенные по словам человека (group-watcher)"})
    print(f"  contact attribute '{PROFILE_ATTR}': HTTP {st}")
    if not any(d.get("attribute_key") == PORTRAIT_ATTR for d in defs):
        st, _ = cw_api("POST", "/custom_attribute_definitions", {
            "attribute_display_name": "Портрет и рейтинг (ИИ)", "attribute_key": PORTRAIT_ATTR,
            "attribute_display_type": "text", "attribute_model": "contact_attribute",
            "attribute_description": "Рейтинг покупателя 0–100 с причинами, темы, как говорить; по сообщениям в чатах "
                                     "дома (group-watcher, portrait.py). Только для менеджера, продавец не видит"})
    print(f"  contact attribute '{PORTRAIT_ATTR}': HTTP {st}")
    st, b = cw_api("GET", "/webhooks")
    hooks = (b or {}).get("payload", {}).get("webhooks", []) if isinstance(b, dict) else []
    hook = next((h for h in hooks if h.get("url") == GW_URL), None)
    if hook is None:
        st, b = cw_api("POST", "/webhooks", {"webhook": {"url": GW_URL, "name": "group-watcher",
                                                         "subscriptions": ["message_created"]}})
        hook = ((b or {}).get("payload") or {}).get("webhook") if isinstance(b, dict) else None
        if st >= 300 or not hook:
            die(f"webhook: HTTP {st} {str(b)[:200]}")
    if not hook.get("secret"):
        die("webhook has no secret in the API answer; cannot verify signatures")
    print(f"  webhook {hook.get('id')} -> {GW_URL} (message_created, signed)")
    set_stack_env({"GW_CW_TOKEN": u["token"], "GW_WEBHOOK_SECRET": hook["secret"], "GW_CW_ACCOUNT_ID": cw["CW_ACCOUNT_ID"]})
    if not stack_env("GW_AGENTS_KEY"):
        # group-watcher returns a handed-off private chat nobody answers to the seller (return + reengage).
        a = Agents().login()
        st, b = a.req("POST", "/v1/api-keys", {"displayName": "group-watcher",
                                               "password": read_env("agents-admin.env")["AGENTS_ADMIN_PASSWORD"]})
        # The answer carries the key once, beside its short display prefix: take the full one.
        key = max((v for v in _walk(b) if isinstance(v, str) and v.startswith("fazerai_")), key=len, default="")
        if st >= 300 or len(key) < 30:
            die(f"agents API key: HTTP {st} (no key in the answer)")
        set_stack_env({"GW_AGENTS_KEY": key})
    print("  agents API key for group-watcher: set")
    print("  next: docker compose up -d cw-rails cw-sidekiq group-watcher; label a test group "
          f"'{GW_LABEL}' in Chatwoot")


def return_to_bot(conv):
    """The operator's hand-back macro: the agent answers the resident's reply, with the first message in memory.
    A person's message makes the agent step aside (status open); wait for that, then hand back."""
    for _ in range(20):
        st, c = cw_api("GET", f"/conversations/{conv}")
        if c.get("status") == "open":
            break
        time.sleep(1)
    st, b = cw_api("GET", "/macros")
    macros = b.get("payload", b) if isinstance(b, dict) else b
    macro = next((x for x in macros or [] if x.get("name") == MACRO_NAME), None) or die("run 'operator' first")
    st, _ = cw_api("POST", f"/macros/{macro['id']}/execute", {"conversation_ids": [conv]})
    for _ in range(10):
        time.sleep(1)
        st, c = cw_api("GET", f"/conversations/{conv}")
        if c.get("status") == "pending":
            break
    print(f"  conversation {conv}: '{MACRO_NAME}' HTTP {st}, status {c.get('status')}")


STEPS = {"chatwoot": step_chatwoot, "agents": step_agents, "vault": step_vault, "connect": step_connect,
         "inboxes": step_inboxes, "operator": step_operator, "tg-userbot": step_tg_userbot,
         "group-watcher": step_group_watcher, "seller": step_seller}

if __name__ == "__main__":
    if len(sys.argv) < 2:
        die(__doc__)
    cmd = sys.argv[1]
    if cmd == "all":
        for s in ("chatwoot", "agents", "vault", "connect", "operator", "seller"):
            print(f"== {s}"); STEPS[s]()
    elif cmd == "bind":
        step_bind(sys.argv[2])
    elif cmd == "bind-cw":
        bind_cw_inbox(sys.argv[2])  # a trailing `seller` from older notes changes nothing
    elif cmd == "tg-outreach":
        len(sys.argv) == 4 or die("usage: tg-outreach TG_USER_ID TEXT")
        step_tg_outreach(sys.argv[2], sys.argv[3])
    elif cmd == "return-to-bot":
        return_to_bot(int(sys.argv[2]))
    elif cmd == "call-inbox":
        len(sys.argv) == 4 or die("usage: call-inbox CW_INBOX_ID agent|operator")
        step_call_inbox(sys.argv[2], sys.argv[3])
    elif cmd == "testers":
        step_testers(sys.argv[2:] or die("usage: testers <contact_id>..."))
    elif cmd in STEPS:
        STEPS[cmd]()
    else:
        die(__doc__)
