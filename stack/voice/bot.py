"""Voice agent of e-KNOT: Gemini Live on Vertex AI through Pipecat.

Doors:
  /wa       a WhatsApp call to the test number. The connector inside Chatwoot answers the call and dials this
            WebSocket (JSON frames: start, answered, media every 60 ms, stop; we send media, clear, hangup), 16 kHz
            PCM both ways. Chatwoot hands the call over when WHATSAPP_VOICE_AGENT_URL is set (stack/patches).
  /wa?campaign=votes&name=...  an outbound call the agent makes for the ОСИ chairman (stack/voice/dial.sh): the
            connector rings the number and dials this WebSocket; `answered` comes when the person picks up. The
            campaign (campaigns.json: what to say, what to find out) picks prompt-outbound.md; the result goes to
            the outcomes table. A campaign of `"kind": "sales"` (`lead`) is e-KNOT's own call back on a request from
            the chat: prompt-sales.md, and the person's chat context in the first turn (lead.py).
  /callbacks  the callbacks due now, at the time a person named (lead.py); group-watcher places them.
  /browser  the same agent from a browser page (/), raw PCM over a WebSocket: 16 kHz up, 24 kHz down. For
            testing through an SSH tunnel to localhost (a secure context, so the microphone works).

Knowledge: the e-KNOT catalog (services.json) in the prompt, page snapshots (kb/pages) through the service_info
tool. Leads go to SQLite (/data/voice.db) with the call's transcript.
After every WhatsApp call a private note goes to the person's conversation in Chatwoot (CW_* env): the kind of call,
the outcome or lead, the transcript; labels `call` (+ `lead`). Without a token the note is skipped.
Limits (the mentor's "no runaway spend"): MAX_CALLS at once, MAX_CALL_SECS per call, DAILY_CALLS per day.
"""
import asyncio, base64, json, logging, os, re, sqlite3, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

from loguru import logger

from fastapi import FastAPI, WebSocket
from google.genai.types import EndSensitivity
from fastapi.responses import FileResponse
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (AudioRawFrame, CancelFrame, EndFrame, Frame, InputAudioRawFrame, InterruptionFrame,
                                   LLMRunFrame, OutputTransportMessageFrame, OutputTransportMessageUrgentFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.services.google.gemini_live.llm import GeminiVADParams
from pipecat.services.google.gemini_live.vertex.llm import GeminiLiveVertexLLMService
from pipecat.services.llm_service import FunctionCallParams
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport

import lead as leadmod

E = os.environ.get
PROJECT = E("GCP_PROJECT", "")
LOCATION = E("VOICE_LOCATION", "eu")
MODEL = E("VOICE_MODEL", "google/gemini-3.8-live")
VOICE = E("VOICE_NAME", "Kore")
# Below the default 1.0: at full temperature the native-audio model drifts mid-call (another timbre, an Indonesian word).
TEMPERATURE = float(E("VOICE_TEMPERATURE", "0.6"))
# When the person has finished a turn. Gemini's default ends it at a short pause, so the agent cut in while the
# person was still thinking («город... Астана»): a turn ends after SILENCE_MS of silence, judged with low sensitivity.
SILENCE_MS = int(E("VOICE_SILENCE_MS", "1000"))
END_SENSITIVITY = E("VOICE_END_SENSITIVITY", "low")
# After «стоп»: the agent's one-line goodbye plays out, then the line closes; at most this long to say it.
GOODBYE_SECS = float(E("VOICE_GOODBYE_SECS", "6"))
MAX_CALLS = int(E("MAX_CALLS", "2"))
MAX_CALL_SECS = int(E("MAX_CALL_SECS", "600"))
DAILY_CALLS = int(E("DAILY_CALLS", "40"))
DB_PATH = E("DB_PATH", "/data/voice.db")
HERE = Path(__file__).resolve().parent
CW_URL = E("CW_URL", "http://cw-rails:3000").rstrip("/")
CW_ACCOUNT_ID = E("CW_ACCOUNT_ID", "1")
CW_TOKEN = E("CW_API_TOKEN", "")
CW_INBOX_ID = int(E("CW_INBOX_ID", "2"))  # the WhatsApp inbox the test number lives in
sys.path.insert(0, str(Path(__file__).resolve().parent))  # outbox.py is mounted next to bot.py
from ending import BYE_WORDS, FAREWELL, NO_MORE_CALLS, is_closing, spoken, wants_hangup  # noqa: E402
try:
    from outbox import Outbox  # stack/events/outbox.py: call.ended to the orchestrator (the card in Twenty)
    EVENTS = Outbox(str(Path(E("DB_PATH", "/data/voice.db")).with_name("outbox.db")), "voice").start()
except ImportError:
    EVENTS = None
CATALOG = json.loads(Path(E("CATALOG_PATH", "/app/services.json")).read_text(encoding="utf-8"))
SERVICES = {s["id"]: s for s in CATALOG["services"]}
KB_DIR = Path(E("KB_DIR", "/app/kb"))
_cp = Path(E("CAMPAIGNS_PATH", "/app/campaigns.json"))
CAMPAIGNS = {k: v for k, v in (json.loads(_cp.read_text(encoding="utf-8")) if _cp.exists() else {}).items()
             if not k.startswith("_")}

# Pipecat logs the system prompt, tool arguments and transcripts at DEBUG; the transcript lives in voice.db only.
logger.remove()
logger.add(sys.stderr, level=E("PIPECAT_LOG_LEVEL", "INFO"))


def setup_tracing():
    """Every call as one trace in the self-hosted Langfuse (OTLP/HTTP): Pipecat's conversation > turn > Gemini Live
    spans with setup, tool calls and results. Off without the Langfuse keys or the OpenTelemetry packages."""
    pk, sk, host = E("LANGFUSE_PUBLIC_KEY", ""), E("LANGFUSE_SECRET_KEY", ""), E("LANGFUSE_HOST", "").rstrip("/")
    if not (pk and sk and host):
        return False
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from pipecat.utils.tracing.setup import setup_tracing as pipecat_tracing
    except ImportError:
        return False
    auth = base64.b64encode(f"{pk}:{sk}".encode()).decode()
    return pipecat_tracing("voice", exporter=OTLPSpanExporter(endpoint=f"{host}/api/public/otel/v1/traces",
                                                              headers={"Authorization": f"Basic {auth}"}))


TRACING = setup_tracing()
log = logging.getLogger("voice")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
db = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
db.executescript("""
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY AUTOINCREMENT, door TEXT NOT NULL, peer TEXT,
  started_at REAL NOT NULL, ended_at REAL, transcript TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS leads (id INTEGER PRIMARY KEY AUTOINCREMENT, call_id INTEGER NOT NULL, peer TEXT,
  at REAL NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outcomes (id INTEGER PRIMARY KEY AUTOINCREMENT, call_id INTEGER NOT NULL, peer TEXT,
  campaign TEXT NOT NULL, result TEXT NOT NULL, note TEXT, callback TEXT, at REAL NOT NULL);
""")
if "campaign" not in {r[1] for r in db.execute("PRAGMA table_info(calls)")}:
    db.execute("ALTER TABLE calls ADD COLUMN campaign TEXT")
if "cw_conv" not in {r[1] for r in db.execute("PRAGMA table_info(calls)")}:
    db.execute("ALTER TABLE calls ADD COLUMN cw_conv INTEGER")  # the Chatwoot conversation the call's note went to
if "callback_at" not in {r[1] for r in db.execute("PRAGMA table_info(outcomes)")}:
    db.execute("ALTER TABLE outcomes ADD COLUMN callback_at REAL")  # the time the person named, epoch (lead.py)
active = 0


def prompt():
    lines = [f"- {s['id']}: {s['name']}. {s['what']}" for s in CATALOG["services"]]
    prices = json.dumps(CATALOG.get("company", {}).get("prices", {}), ensure_ascii=False)
    return (HERE / "prompt.md").read_text(encoding="utf-8").replace(
        "{catalog}", "\n".join(lines) + f"\nЦены с сайта: {prices}")


def prompt_outbound(campaign, name):
    c = CAMPAIGNS[campaign]
    if c.get("kind") == "sales":
        lines = [f"- {s['id']}: {s['name']}. {s['what']}" for s in CATALOG["services"]]
        return (HERE / "prompt-sales.md").read_text(encoding="utf-8").replace("{catalog}", "\n".join(lines))
    return (HERE / "prompt-outbound.md").read_text(encoding="utf-8").format(
        house=c["house"], chairman=c["chairman"], title=c["title"], goal=c["goal"], ask=c["ask"],
        facts="\n".join(f"- {f}" for f in c["facts"]), name=name or "неизвестно")


def calls_today():
    midnight = time.time() - (time.time() + 5 * 3600) % 86400  # Astana midnight
    return db.execute("SELECT COUNT(*) FROM calls WHERE started_at >= ?", (midnight,)).fetchone()[0]


# ---------------------------------------------------------------- wire formats

class ConnectorSerializer(FrameSerializer):
    """The WhatsApp connector's media stream (vendor/whatsapp-connector/contract/PROTOCOL.md, call.accept stream)."""

    def __init__(self):
        super().__init__()
        self.peer, self.call_id, self.answered, self.ended = None, None, asyncio.Event(), asyncio.Event()
        self.muted = False  # set once the call is closing: the model hears nothing more and says nothing more
        self.last_audio = 0.0  # monotonic time the agent's last audio went out (paced in real time by Pipecat)

    async def serialize(self, frame: Frame):
        if isinstance(frame, (EndFrame, CancelFrame)):
            return json.dumps({"event": "hangup", "by": "agent"})
        if isinstance(frame, InterruptionFrame):
            return json.dumps({"event": "clear"})
        if isinstance(frame, AudioRawFrame) and frame.audio:
            self.last_audio = time.monotonic()
            return json.dumps({"event": "media", "payload": base64.b64encode(frame.audio).decode()})
        return None

    async def deserialize(self, data):
        try:
            m = json.loads(data)
        except (ValueError, TypeError):
            return None
        ev = m.get("event")
        if ev == "media" and m.get("payload"):
            if self.muted:
                return None
            return InputAudioRawFrame(audio=base64.b64decode(m["payload"]), sample_rate=16000, num_channels=1)
        if ev == "start":
            self.call_id, self.peer = m.get("call_id"), m.get("peer")
        elif ev == "answered":
            self.answered.set()
        elif ev == "stop":  # the call ended: rejected or unanswered before anybody picked up, or hung up
            self.ended.set()
        return None


class BrowserSerializer(FrameSerializer):
    """Binary frames are PCM16 audio (16 kHz in, 24 kHz out); text frames are JSON events for the page."""

    def __init__(self):
        super().__init__()
        self.peer, self.call_id, self.answered, self.ended = "browser", None, asyncio.Event(), asyncio.Event()
        self.answered.set()
        self.muted, self.last_audio = False, 0.0

    async def serialize(self, frame: Frame):
        if isinstance(frame, InterruptionFrame):
            return json.dumps({"type": "interrupted"})
        if isinstance(frame, (OutputTransportMessageFrame, OutputTransportMessageUrgentFrame)):
            return json.dumps(frame.message)
        if isinstance(frame, AudioRawFrame) and frame.audio:
            self.last_audio = time.monotonic()
            return frame.audio
        return None

    async def deserialize(self, data):
        if isinstance(data, (bytes, bytearray)):
            if self.muted:
                return None
            return InputAudioRawFrame(audio=bytes(data), sample_rate=16000, num_channels=1)
        return None


# ---------------------------------------------------------------- the call in Chatwoot

RESULTS = {"meeting": "договорились о встрече или созвоне с менеджером",
           "send_offer": "прислать расчёт и договор в WhatsApp", "thinking": "подумает",
           "not_decider": "не решает за дом",
           "voted": "уже проголосовал", "will_vote": "проголосует", "send_link": "прислать ссылку",
           "will_pay": "оплатит", "paid": "говорит, что оплатил", "dispute": "не согласен с суммой, нужна сверка",
           "refused": "отказ", "callback": "перезвонить", "not_owner": "не собственник",
           "wrong_person": "не тот человек"}


def cw(method, path, body=None):
    req = urllib.request.Request(f"{CW_URL}/api/v1/accounts/{CW_ACCOUNT_ID}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"api_access_token": CW_TOKEN, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, None


def conversation_for(phone):
    """(conversation id, contact) of the person in CW_INBOX_ID: their latest conversation, else a new one; a new
    contact too."""
    st, b = cw("GET", f"/contacts/search?q={phone}")
    contact = next((c for c in (b or {}).get("payload", []) if re.sub(r"\D", "", c.get("phone_number") or "") == phone),
                   None)
    if contact is None:
        st, b = cw("POST", "/contacts", {"name": "+" + phone, "phone_number": "+" + phone, "inbox_id": CW_INBOX_ID})
        contact = ((b or {}).get("payload") or {}).get("contact") if st < 300 else None
        if not contact:
            raise RuntimeError(f"create contact HTTP {st}")
    st, b = cw("GET", f"/contacts/{contact['id']}/conversations")
    convs = [c for c in (b or {}).get("payload", []) if c.get("inbox_id") == CW_INBOX_ID]
    if convs:
        return max(convs, key=lambda c: c.get("last_activity_at") or 0)["id"], contact
    st, b = cw("GET", f"/contacts/{contact['id']}/contactable_inboxes")
    src = next((e.get("source_id") for e in (b or {}).get("payload", []) if (e.get("inbox") or {}).get("id") == CW_INBOX_ID),
               None)
    st, c = cw("POST", "/conversations", {"inbox_id": CW_INBOX_ID, "contact_id": contact["id"], "source_id": src})
    if st >= 300 or not (c or {}).get("id"):
        raise RuntimeError(f"create conversation HTTP {st}")
    return c["id"], contact


def call_note(call_id):
    door, campaign, started, ended, transcript = db.execute(
        "SELECT door, campaign, started_at, ended_at, transcript FROM calls WHERE id=?", (call_id,)).fetchone()
    turns = json.loads(transcript)
    secs = int((ended or started) - started)
    kind = (f"Исходящий звонок помощника (повод: {CAMPAIGNS[campaign]['title']})" if campaign
            else "Входящий звонок помощнику")
    lines = [f"📞 {kind}, {secs // 60} мин {secs % 60} с" if turns else f"📞 {kind}: не дозвонились"]
    sales = (CAMPAIGNS.get(campaign) or {}).get("kind") == "sales"
    for result, note, callback, at in db.execute("SELECT result, note, callback, callback_at FROM outcomes "
                                                 "WHERE call_id=? ORDER BY id", (call_id,)):
        lines.append("Итог: " + RESULTS.get(result, result) + (f"; когда: {callback}" if callback else "")
                     + (f"; перезвон {time.strftime('%d.%m %H:%M', time.gmtime(at + 5 * 3600))} по Астане, "
                        "наберу сама" if at else "")
                     + (f"; {'для менеджера' if sales else 'для председателя'}: {note}" if note else ""))
    for (data,) in db.execute("SELECT data FROM leads WHERE call_id=? ORDER BY id", (call_id,)):
        d = json.loads(data)
        lines.append("Заявка: " + ", ".join(str(d[k]) for k in ("role", "house", "apartments", "wants", "name")
                                              if d.get(k)))
    if turns:
        lines.append("")
        lines += [("Помощник: " if t["who"] == "bot" else "Собеседник: ") + t["text"] for t in turns]
    return "\n".join(lines)[:4000], bool(db.execute("SELECT 1 FROM leads WHERE call_id=?", (call_id,)).fetchone())


def to_chatwoot(call_id, peer):
    phone = re.sub(r"\D", "", peer or "")
    if not CW_TOKEN or not (10 <= len(phone) <= 15):
        return
    try:
        conv, contact = conversation_for(phone)
        db.execute("UPDATE calls SET cw_conv=? WHERE id=?", (conv, call_id))
        note, lead = call_note(call_id)
        st, _ = cw("POST", f"/conversations/{conv}/messages", {"content": note, "private": True})
        _, b = cw("GET", f"/conversations/{conv}/labels")
        labels = sorted(set((b or {}).get("payload", [])) | {"call"} | ({"lead"} if lead else set()))
        st2, _ = cw("POST", f"/conversations/{conv}/labels", {"labels": labels})
        log.info("call=%s note in conversation=%s HTTP %s, labels HTTP %s", call_id, conv, st, st2)
        call_event(call_id, conv, contact, phone)
    except Exception as e:  # the call is in voice.db either way
        log.warning("call=%s chatwoot note failed: %s", call_id, str(e)[:160])


LEAD_SERVICE = [("online_voting", ("голосован", "опрос")), ("online_meetings", ("собрани", "zoom")),
                ("convening_assembly", ("созыв",)), ("debt_collection", ("долг", "должник")),
                ("dispatcher", ("диспетчер", "заявк")), ("accounting", ("бухгалтер",)),
                ("payments", ("платеж", "платёж", "оплат")), ("legal_auditor", ("аудитор", "юрист", "закон"))]


def call_event(call_id, conv, contact, phone):
    """call.ended to the orchestrator: the resident's card in Twenty (outcome, lead, transcript on the timeline)."""
    if EVENTS is None:
        return
    door, campaign, started, ended, transcript = db.execute(
        "SELECT door, campaign, started_at, ended_at, transcript FROM calls WHERE id=?", (call_id,)).fetchone()
    turns = json.loads(transcript)
    o = db.execute("SELECT result, note, callback, callback_at FROM outcomes WHERE call_id=? ORDER BY id DESC LIMIT 1",
                   (call_id,)).fetchone()
    lead = db.execute("SELECT data FROM leads WHERE call_id=? ORDER BY id DESC LIMIT 1", (call_id,)).fetchone()
    lead = json.loads(lead[0]) if lead else None
    c = CAMPAIGNS.get(campaign) or {}
    data = {"direction": "out" if door == "wa-out" else "in", "campaign": campaign, "campaign_title": c.get("title"),
            "secs": int((ended or started) - started), "answered": bool(turns), "cw_conversation_id": conv,
            "call_id": call_id, "outcome": o[0] if o else ("no_answer" if not turns else None),
            "outcome_label": RESULTS.get(o[0], o[0]) if o else ("не дозвонились" if not turns else None),
            "note": o[1] if o else None, "callback": o[2] if o else None, "callback_at": o[3] if o else None,
            "lead": lead,
            "transcript": "\n".join(("Помощник: " if t["who"] == "bot" else "Собеседник: ") + t["text"]
                                     for t in turns)[:6000] or None}
    if lead:  # which e-KNOT service the lead is about, so the card of that service moves (funnel: same service)
        want = " ".join(str(lead.get(k) or "") for k in ("wants", "service")).lower()
        data["service"] = next((sid for sid, words in LEAD_SERVICE if any(w in want for w in words)), None)
    if lead and lead.get("role"):
        role = lead["role"].lower()
        data["role"] = ("CHAIRMAN" if "председ" in role else "UK" if "управля" in role or role == "ук"
                        else "COUNCIL" if "совет" in role else "OWNER" if "собствен" in role else None)
    EVENTS.emit("call.ended", contact.get("id"), data, name=contact.get("name"), phone=phone,
                house=(lead or {}).get("house") or c.get("house"), once=f"call:{call_id}", at=started)


def chat_context(phone, name):
    """What the chat knows about the person, for a sales call's first turn (lead.py context_text)."""
    if not CW_TOKEN:
        return None
    conv, contact = conversation_for(phone)
    st, c = cw("GET", f"/contacts/{contact['id']}")
    attrs = ((c or {}).get("payload") or {}).get("custom_attributes") or {}
    # The chat where the request came from: the person's latest conversation in any inbox (WhatsApp or Telegram).
    st, b = cw("GET", f"/contacts/{contact['id']}/conversations")
    convs = [x for x in (b or {}).get("payload", []) if x.get("id")]
    best = max(convs, key=lambda x: x.get("last_activity_at") or 0) if convs else {"id": conv}
    cattrs = best.get("custom_attributes") or {}
    st, m = cw("GET", f"/conversations/{best['id']}/messages")
    turns = leadmod.chat_turns((m or {}).get("payload", []))
    return leadmod.context_text(name or contact.get("name"), attrs.get("salesbot_profile"), cattrs.get("salesbot_next"),
                                cattrs.get("salesbot_offer"), turns, time.time())


# ---------------------------------------------------------------- one call

async def run_call(ws: WebSocket, door: str, serializer, out_rate: int, campaign=None, name=None):
    global active
    if active >= MAX_CALLS or calls_today() >= DAILY_CALLS:
        log.warning("call refused: active=%s today=%s", active, calls_today())
        if door == "wa":
            await ws.send_text(json.dumps({"event": "hangup", "by": "agent", "reason": "busy"}))
        await ws.close()
        return
    active += 1
    call_id = db.execute("INSERT INTO calls (door, started_at, campaign) VALUES (?, ?, ?)",
                         (door, time.time(), campaign)).lastrowid
    transcript = []
    task = None

    async def service_info(params: FunctionCallParams):
        s = SERVICES.get(params.arguments.get("service_id", ""))
        if not s:
            await params.result_callback({"error": "нет такой услуги", "ids": list(SERVICES)})
            return
        page = KB_DIR / f"{s['id']}.md"
        await params.result_callback({
            "name": s["name"], "url": s["url"], "what": s["what"], "details": s.get("details", {}),
            "page": page.read_text(encoding="utf-8")[:6000] if page.exists() else ""})

    async def save_lead(params: FunctionCallParams):
        db.execute("INSERT INTO leads (call_id, peer, at, data) VALUES (?,?,?,?)",
                   (call_id, serializer.peer, time.time(), json.dumps(params.arguments, ensure_ascii=False)))
        log.info("call=%s lead saved: %s", call_id, sorted(params.arguments))
        await params.result_callback({"saved": True})

    async def save_outcome(params: FunctionCallParams):
        a = params.arguments
        at = leadmod.callback_epoch(a.get("callback_at"), time.time()) if a.get("result") == "callback" else None
        db.execute("INSERT INTO outcomes (call_id, peer, campaign, result, note, callback, at, callback_at) "
                   "VALUES (?,?,?,?,?,?,?,?)", (call_id, serializer.peer, campaign, a.get("result", ""), a.get("note"),
                                                a.get("callback"), time.time(), at))
        log.info("call=%s outcome %s callback_at=%s", call_id, a.get("result"), at)
        res = {"saved": True}
        if a.get("result") == "callback":
            res["callback"] = ("перезвоню сама в это время" if at else
                               "точное время не записано: если человек назвал день и час, вызови ещё раз с callback_at "
                               "в виде «ГГГГ-ММ-ДД ЧЧ:ММ» по Астане; если не назвал, так и оставь")
        await params.result_callback(res)

    ending = {"goodbye_at": None, "done": False, "stop_at": None, "said_bye": asyncio.Event()}

    async def hang_up(why):
        """The line closes once the agent's last word has gone out. Not by an EndFrame alone: Pipecat's input
        transport closes the socket as soon as the EndFrame enters the pipeline, and the audio still queued for the
        output is dropped, which cut the goodbye mid-word. So: stop listening, wait until no audio has gone out for
        0.7 s (the phone's own buffer plays out), send the connector's hangup, then end the pipeline."""
        if ending["done"]:
            return
        ending["done"] = True
        serializer.muted = True
        until = time.monotonic() + 15
        while time.monotonic() - serializer.last_audio < 0.7 and time.monotonic() < until:
            await asyncio.sleep(0.1)
        log.info("call=%s hang up: %s", call_id, why)
        if door != "browser":
            try:
                await ws.send_text(json.dumps({"event": "hangup", "by": "agent"}))
            except Exception:  # the person already hung up
                pass
        await task.queue_frame(EndFrame())

    async def after_goodbye(at):
        """The goodbye plays out, then the line closes, unless the person came back with a real turn."""
        await asyncio.sleep(5)
        if ending["goodbye_at"] != at or ending["done"]:
            return
        if any(x["who"] == "user" and x["t"] > at and not is_closing(x["text"]) for x in transcript):
            log.info("call=%s goodbye withdrawn: the person went on", call_id)
            ending["goodbye_at"] = None
            return
        await hang_up("after the goodbye")

    async def say_goodbye_and_go(why, wait=GOODBYE_SECS):
        """The person asked to end: the model already answers «Хорошо, до свидания» (prompt rule 7). The line
        stops listening at once (no second answer, no second goodbye), the goodbye plays out to its last word, and
        only then the call ends. Before, the line was cut at once and the goodbye with it."""
        if ending["done"] or ending["stop_at"]:
            return
        ending["stop_at"] = time.time()
        serializer.muted = True
        log.info("call=%s closing: %s", call_id, why)
        try:
            await asyncio.wait_for(ending["said_bye"].wait(), wait)
        except asyncio.TimeoutError:
            log.info("call=%s no goodbye in %.1f s", call_id, wait)
        await hang_up(why)  # after the goodbye's last audio

    def goodbye():
        if ending["goodbye_at"] is None:
            ending["goodbye_at"] = time.time()
            asyncio.create_task(after_goodbye(ending["goodbye_at"]))

    async def end_call(params: FunctionCallParams):
        await params.result_callback({"ok": True})
        goodbye()

    service_tool = FunctionSchema(
        "service_info", "Подробности об услуге e-KNOT со страницы сайта: что входит, тарифы, FAQ.",
        {"service_id": {"type": "string", "enum": list(SERVICES)}}, ["service_id"], service_info)
    end_tool = FunctionSchema("end_call", "Положить трубку после прощания.", {}, [], end_call)
    sales = bool(campaign) and CAMPAIGNS[campaign].get("kind") == "sales"
    lead_tool = FunctionSchema(
        "save_lead", "Записать заявку для менеджера e-KNOT, когда председатель или УК заинтересованы. "
                     "Человек исправил данные: вызвать ещё раз, менеджер увидит последнюю.",
        {"service": {"type": "string"},
         "role": {"type": "string", "description": "председатель, УК, член совета, жилец"},
         "house": {"type": "string", "description": "город, улица и дом или ЖК"},
         "apartments": {"type": "string"}, "wants": {"type": "string"},
         "name": {"type": "string", "description": "имя собеседника"}},
        ["service", "role", "wants"], save_lead)
    if campaign:
        tools = ToolsSchema(standard_tools=[
            FunctionSchema("save_outcome", "Записать итог звонка для " + ("менеджера e-KNOT." if sales else "председателя."),
                           {"result": {"type": "string", "enum": CAMPAIGNS[campaign]["outcomes"]},
                            "note": {"type": "string", "description": "вопросы, возражения и договорённости для "
                                     + ("менеджера" if sales else "председателя") + ", кратко"},
                            "callback": {"type": "string", "description": "когда перезвонить или когда оплатит/"
                                                                          "проголосует, словами человека"},
                            "callback_at": {"type": "string", "description": "только для callback, если человек назвал "
                                            "день и час: «ГГГГ-ММ-ДД ЧЧ:ММ» по Астане (текущее время в начале "
                                            "разговора)"}},
                           ["result"], save_outcome),
            service_tool, end_tool] + ([lead_tool] if sales else []))
    else:
        tools = ToolsSchema(standard_tools=[service_tool, lead_tool, end_tool])
    llm = GeminiLiveVertexLLMService(
        project_id=PROJECT, location=LOCATION,
        system_instruction=prompt_outbound(campaign, name) if campaign else prompt(), tools=tools,
        settings=GeminiLiveVertexLLMService.Settings(
            model=MODEL, voice=VOICE, language="ru-RU", temperature=TEMPERATURE,
            vad=GeminiVADParams(end_sensitivity=EndSensitivity.END_SENSITIVITY_LOW if END_SENSITIVITY == "low"
                                else EndSensitivity.END_SENSITIVITY_HIGH, silence_duration_ms=SILENCE_MS)))
    # The first turn: who picked up and the current time (for callback_at); a sales call adds the chat context
    # once the person's number is known (_connected, while it rings).
    first = ("(человек взял трубку)\n" + leadmod.now_line(time.time())) if campaign else "(звонок принят)"
    context = LLMContext([{"role": "user", "content": first}], tools)
    agg = LLMContextAggregatorPair(context)
    transport = FastAPIWebsocketTransport(ws, FastAPIWebsocketParams(
        audio_in_enabled=True, audio_out_enabled=True, add_wav_header=False, serializer=serializer,
        session_timeout=MAX_CALL_SECS))
    task = PipelineTask(Pipeline([transport.input(), agg.user(), llm, transport.output(), agg.assistant()]),
                        params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=out_rate),
                        idle_timeout_secs=120, enable_tracing=TRACING, conversation_id=f"call-{call_id}",
                        additional_span_attributes={"langfuse.session.id": f"call-{call_id}",
                                                    "langfuse.trace.name": f"call {door}"
                                                                           + (f" {campaign}" if campaign else ""),
                                                    "langfuse.trace.tags": ["voice", door]})

    async def said(who, text):
        text = re.sub(r"<no speech>|\{pause\}", "", spoken(text)[0]).strip()  # Gemini Live's markers, not speech
        if not re.search(r"\w", text):  # "...", "-": a pause, not speech
            return
        transcript.append({"who": who, "text": text, "t": round(time.time(), 1)})
        if door == "browser":
            await task.queue_frame(OutputTransportMessageUrgentFrame(message={"type": "transcript", "who": who,
                                                                              "text": text}))

    @agg.user().event_handler("on_user_turn_message_added")
    async def _user(_, message):
        text = message.content or ""
        await said("user", text)
        if wants_hangup(text):
            if campaign and NO_MORE_CALLS.search(text) and not db.execute(
                    "SELECT 1 FROM outcomes WHERE call_id=?", (call_id,)).fetchone():
                db.execute("INSERT INTO outcomes (call_id, peer, campaign, result, note, callback, at) "
                           "VALUES (?,?,?,?,?,?,?)", (call_id, serializer.peer, campaign, "refused",
                                                      "попросил закончить звонок", None, time.time()))
            asyncio.create_task(say_goodbye_and_go("the person asked to end the call"))
        elif ending["stop_at"]:
            return
        elif ending["goodbye_at"] and is_closing(text):
            # The model should stay silent here (prompt rule 7); a short «До свидания» back is let through whole.
            asyncio.create_task(say_goodbye_and_go("the person answered the goodbye", wait=2.5))

    @agg.assistant().event_handler("on_assistant_turn_stopped")
    async def _bot(_, message):
        text, called = spoken(message.content)
        await said("bot", text)
        if ending["stop_at"]:  # closing after «стоп»: this turn is the goodbye (or what was cut by it)
            if BYE_WORDS.search(text) or FAREWELL.search(text[-80:]) or called:
                ending["said_bye"].set()
            return
        if not (FAREWELL.search(text[-80:]) or called):
            return
        last = next((x for x in reversed(transcript) if x["who"] == "user"), None)
        if last and BYE_WORDS.search(last["text"]) and "?" not in last["text"]:
            asyncio.create_task(hang_up("the person said goodbye first"))  # after the farewell has played out
        else:
            goodbye()  # also when the model said goodbye and forgot end_call

    @transport.event_handler("on_client_connected")
    async def _connected(_, __):
        # An outbound call rings until the person picks up, rejects it, or WhatsApp gives up (~60 s).
        ctx = asyncio.create_task(sales_context()) if sales else None
        waits = [asyncio.create_task(serializer.answered.wait()), asyncio.create_task(serializer.ended.wait())]
        await asyncio.wait(waits, timeout=90 if campaign else 30, return_when=asyncio.FIRST_COMPLETED)
        for w in waits:
            w.cancel()
        if not serializer.answered.is_set():
            log.info("call=%s not answered (%s)", call_id, "ended" if serializer.ended.is_set() else "timeout")
            if ctx:
                ctx.cancel()
            await task.cancel()
            return
        if ctx:
            try:
                text = await asyncio.wait_for(ctx, 3)
                if text:
                    context.set_messages([{"role": "user", "content": text}])
            except Exception as e:  # the call goes on without the chat context
                log.warning("call=%s sales context: %s", call_id, str(e)[:160])
        await task.queue_frame(LLMRunFrame())

    async def sales_context():
        for _ in range(30):  # the connector's `start` (with the number) is the first frame
            if serializer.peer:
                break
            await asyncio.sleep(0.1)
        phone = re.sub(r"\D", "", serializer.peer or "")
        return await asyncio.to_thread(chat_context, phone, name) if phone else None

    @transport.event_handler("on_client_disconnected")
    async def _gone(_, __):
        await task.cancel()

    @transport.event_handler("on_session_timeout")
    async def _timeout(_, __):
        await task.queue_frame(EndFrame())

    log.info("call=%s door=%s campaign=%s started (active=%s)", call_id, door, campaign, active)
    try:
        await PipelineRunner(handle_sigint=False).run(task)
    finally:
        active -= 1
        db.execute("UPDATE calls SET ended_at=?, peer=?, transcript=? WHERE id=?",
                   (time.time(), serializer.peer, json.dumps(transcript, ensure_ascii=False), call_id))
        log.info("call=%s ended: %s turns", call_id, len(transcript))
        if door != "browser":
            asyncio.get_running_loop().run_in_executor(None, to_chatwoot, call_id, serializer.peer)


app = FastAPI(telemetry={"tracing": False})  # FastAPI 0.165 traces every request (healthz too): only calls go to Langfuse


@app.get("/")
async def page():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/healthz")
async def health():
    return {"ok": True, "active": active}


@app.get("/outbound")
async def outbound(campaign: str, peer: str):
    """For obzvon.py: the slots and today's count, and this person's earlier calls in the campaign with their outcomes."""
    peer = re.sub(r"\D", "", peer)
    rows = db.execute("SELECT id, started_at, transcript != '[]' FROM calls WHERE door='wa-out' AND campaign=? AND peer=?"
                      " ORDER BY id", (campaign, peer)).fetchall()
    attempts = []
    for call_id, at, talked in rows:
        o = db.execute("SELECT result, callback FROM outcomes WHERE call_id=? ORDER BY id DESC LIMIT 1",
                       (call_id,)).fetchone()
        attempts.append({"call_id": call_id, "at": at, "talked": bool(talked),
                         "result": o[0] if o else None, "callback": o[1] if o else None})
    return {"active": active, "max_calls": MAX_CALLS, "today": calls_today(), "daily": DAILY_CALLS,
            "attempts": attempts}


@app.get("/callbacks")
async def callbacks():
    """The callbacks due now (lead.py due): the person's last outcome in the campaign was `callback` with a time."""
    rows = db.execute(
        "SELECT o.id, o.call_id, o.peer, o.campaign, o.callback, o.callback_at, c.cw_conv, EXISTS (SELECT 1 FROM calls "
        "c2 WHERE c2.peer=o.peer AND c2.campaign=o.campaign AND c2.id > o.call_id) FROM outcomes o JOIN calls c ON "
        "c.id=o.call_id WHERE o.callback_at IS NOT NULL AND o.id = (SELECT MAX(id) FROM outcomes WHERE call_id=o.call_id)"
        " AND o.callback_at > ?", (time.time() - leadmod.DUE_WINDOW - 60,)).fetchall()
    return {"due": leadmod.due(rows, time.time())}


@app.websocket("/wa")
async def wa(ws: WebSocket):
    campaign = ws.query_params.get("campaign") or None
    if campaign and campaign not in CAMPAIGNS:
        await ws.close(code=4404)
        return
    await ws.accept()
    await run_call(ws, "wa-out" if campaign else "wa", ConnectorSerializer(), 16000, campaign,
                   (ws.query_params.get("name") or "")[:60] or None)


@app.websocket("/browser")
async def browser(ws: WebSocket):
    await ws.accept()
    await run_call(ws, "browser", BrowserSerializer(), 24000)
