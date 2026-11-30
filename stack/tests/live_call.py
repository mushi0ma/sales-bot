#!/usr/bin/env python3
"""Simulated WhatsApp calls to the voice agent: a caller with a real voice, no phone needed.

Runs inside the voice container on the VM (it has google-genai, websockets and Vertex credentials):
    docker compose exec -T voice python3 -I - < tests/live_call.py            # all scenarios
    docker compose exec -T -e ONLY=stop voice python3 -I - < tests/live_call.py

The caller's lines are spoken by Gemini Live (another voice than the agent's), resampled to 16 kHz and streamed to
ws://localhost:8090/wa in the WhatsApp connector's protocol (start, answered, media every 60 ms, stop), in real time,
with silence between lines, the way a phone does. What comes back is timed: when the agent spoke, whether it spoke
while the caller was still in a pause mid-thought, how its goodbye ended relative to the hangup. The agent's words
come from voice.db afterwards. The peer is not a phone number, so no note goes to Chatwoot and no card to Twenty.

Checks per scenario:
  pause    the caller pauses 0.7 s mid-thought: the agent must not start talking in that pause
  stop     «Стоп.»: the agent says one goodbye, the hangup comes after its last audio, not during it
  kazakh   the caller speaks Kazakh: the agent answers in Kazakh
"""
import asyncio, base64, json, os, sqlite3, sys, time

import numpy as np
import websockets
from google import genai
from google.genai import types

URL = os.environ.get("CALL_URL", "ws://127.0.0.1:8090/wa")
MODEL = os.environ.get("VOICE_MODEL", "google/gemini-3.8-live").split("/")[-1]
FRAME = 960 * 2  # 60 ms of 16 kHz PCM16
KAZAKH = "әғқңөұүһі"

SCENARIOS = {
    "pause": [("Здравствуйте, я председатель ОСИ, хотим провести онлайн-голосование.", 0),
              ("Дом в городе Астана,", 0.7), ("улица Абая, дом десять.", 0)],
    "stop": [("Здравствуйте, сколько стоит онлайн-голосование?", 0), ("Стоп.", 0)],
    "kazakh": [("Сәлеметсіз бе, мен ОСИ төрағасымын. Онлайн дауыс беру қанша тұрады?", 0)],
}


async def speak(client, text):
    """The caller's line as 16 kHz PCM16, spoken by Gemini Live."""
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction="Ты диктор. Произнеси дословно текст пользователя обычным голосом, ничего не добавляя.",
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Puck"))))
    pcm = bytearray()
    async with client.aio.live.connect(model=MODEL, config=cfg) as s:
        await s.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
        async for m in s.receive():
            if m.data:
                pcm += m.data
            if m.server_content and m.server_content.turn_complete:
                break
    a = np.frombuffer(bytes(pcm), dtype=np.int16).astype(np.float32)  # 24 kHz out of Gemini Live
    n = int(len(a) * 16000 / 24000)
    return np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.int16).tobytes()


async def call(name, lines, client):
    clips = [(await speak(client, t), pause_after) for t, pause_after in lines]
    events, t0 = [], time.monotonic()  # (seconds since start, kind)
    async with websockets.connect(f"{URL}") as ws:
        await ws.send(json.dumps({"event": "start", "call_id": f"sim-{name}", "peer": f"sim-{name}"}))
        await ws.send(json.dumps({"event": "answered"}))

        async def receive():
            async for raw in ws:
                ev = json.loads(raw).get("event")
                events.append((time.monotonic() - t0, ev))
                if ev == "hangup":
                    return

        rx = asyncio.create_task(receive())

        async def send(pcm, kind):
            for i in range(0, len(pcm), FRAME):
                if rx.done():
                    return
                await ws.send(json.dumps({"event": "media", "payload": base64.b64encode(pcm[i:i + FRAME]).decode()}))
                if kind:
                    events.append((time.monotonic() - t0, kind))
                await asyncio.sleep(0.06)

        def agent_quiet_for(secs):
            last = max((t for t, e in events if e == "media"), default=0)
            return time.monotonic() - t0 - last >= secs

        silence = bytes(FRAME)
        async def wait_agent(min_secs=2.0, quiet=1.5, limit=25):
            start = time.monotonic()
            while not rx.done() and time.monotonic() - start < limit:
                if time.monotonic() - start >= min_secs and agent_quiet_for(quiet):
                    return
                await send(silence, None)

        await wait_agent(min_secs=3)  # the greeting
        for i, (pcm, pause_after) in enumerate(clips):
            await send(pcm, f"caller{i}")
            if pause_after:
                events.append((time.monotonic() - t0, f"pause{i}-start"))
                await send(bytes(int(pause_after / 0.06) * FRAME), None)
                events.append((time.monotonic() - t0, f"pause{i}-end"))
                continue
            await wait_agent(min_secs=2.5, limit=12 if name == "stop" and i == len(clips) - 1 else 25)
        if not rx.done():
            await ws.send(json.dumps({"event": "stop"}))
        rx.cancel()
    return events


def agent_spans(events):
    """[(from, to)] of the agent's speech: its media frames, a gap over 0.4 s splits a span."""
    spans = []
    for t, e in events:
        if e != "media":
            continue
        if spans and t - spans[-1][1] <= 0.4:
            spans[-1][1] = t
        else:
            spans.append([t, t])
    return spans


DB = "/data/voice.db"


def last_call_id():
    return sqlite3.connect(DB).execute("SELECT COALESCE(MAX(id), 0) FROM calls").fetchone()[0]


async def transcript(peer, after):
    """(call id, turns) of this run's call: voice.db gets the row when the pipeline has ended."""
    db = sqlite3.connect(DB)
    for _ in range(40):
        row = db.execute("SELECT id, transcript FROM calls WHERE peer=? AND id>? AND ended_at IS NOT NULL "
                         "ORDER BY id DESC LIMIT 1", (peer, after)).fetchone()
        if row:
            return row[0], json.loads(row[1])
        await asyncio.sleep(0.5)
    return None, []


def forget_sims():
    """The simulated calls leave nothing behind in voice.db."""
    db = sqlite3.connect(DB, isolation_level=None)
    ids = [r[0] for r in db.execute("SELECT id FROM calls WHERE peer LIKE 'sim-%'")]
    for t in ("leads", "outcomes"):
        db.executemany(f"DELETE FROM {t} WHERE call_id=?", [(i,) for i in ids])
    db.execute("DELETE FROM calls WHERE peer LIKE 'sim-%'")


async def main():
    client = genai.Client(vertexai=True, project=os.environ["GCP_PROJECT"],
                          location=os.environ.get("VOICE_LOCATION", "eu"))
    only = os.environ.get("ONLY")
    failed = 0
    for name, lines in SCENARIOS.items():
        if only and name != only:
            continue
        before = last_call_id()
        events = await call(name, lines, client)
        call_id, turns = await transcript(f"sim-{name}", before)
        spans = agent_spans(events)
        hangup = next((t for t, e in events if e == "hangup"), None)
        problems = []
        if name == "pause":
            p0 = next((t for t, e in events if e.startswith("pause") and e.endswith("start")), None)
            p1 = next((t for t, e in events if e.startswith("pause") and e.endswith("end")), None)
            if p0 and any(a < p1 + 0.2 and b > p0 + 0.1 for a, b in spans):
                problems.append("the agent spoke in the caller's 0.7 s pause")
        if name == "stop":
            said_stop = max((t for t, e in events if e == f"caller{len(lines) - 1}"), default=0)
            after = [s for s in spans if s[1] > said_stop]
            bye = [x["text"] for x in turns if x["who"] == "bot"][-1:] or [""]
            if hangup is None:
                problems.append("no hangup")
            elif not after:
                problems.append("no goodbye before the hangup")
            elif hangup < after[-1][1]:
                problems.append(f"hangup {after[-1][1] - hangup:.1f} s before the goodbye ended")
            if not any(w in bye[0].lower() for w in ("свидани", "сау бол", "всего")):
                problems.append(f"last words not a goodbye: {bye[0]!r}")
        if name == "kazakh":
            reply = [x["text"] for x in turns if x["who"] == "bot"][1:]
            if not any(set(r.lower()) & set(KAZAKH) for r in reply):
                problems.append("the agent did not answer in Kazakh")
        failed += bool(problems)
        print(f"\n== {name} (call {call_id}): {'OK' if not problems else 'FAIL: ' + '; '.join(problems)}")
        print("   agent speech:", ", ".join(f"{a:.1f}-{b:.1f}" for a, b in spans),
              "| caller:", ", ".join(f"{e} {t:.1f}" for t, e in events if e.startswith(("caller", "pause"))
                                     and (e.startswith("pause") or e != (events[events.index((t, e)) - 1][1]))),
              f"| hangup {hangup:.1f}" if hangup else "| no hangup")
        for x in turns:
            print(f"   {x['who']}: {x['text']}")
    forget_sims()
    sys.exit(1 if failed else 0)


asyncio.run(main())
