#!/usr/bin/env python3
"""Speech-to-text for the sales-bot TEST stack: OpenAI-compatible /v1/audio/transcriptions for agents' voice notes.

First Gemini through our LiteLLM (STT_LLM_URL): about 1 s per note, Russian and Kazakh as spoken. faster-whisper
on the CPU is the fallback when LiteLLM fails or is not configured: it pads every note to a 30 s window, so even a
3 s note costs 10-15 s, four notes in a row outlived agents' 60 s timeout, and its Kazakh is weak. The whisper
model is baked into the image; the container lives on the internal docker network only (LiteLLM is on it too),
Bearer STT_API_TOKEN on every /v1 route.

  POST /v1/audio/transcriptions   multipart: file, model, language, response_format (json|verbose_json|text)
  GET  /v1/models                 the one model served (the agents vault probe calls it)
  GET  /healthz                   no auth
Logs carry method, path, status, audio seconds and processing time only, never text.
"""
import base64, email.parser, email.policy, hmac, json, os, re, sys, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

from faster_whisper import WhisperModel

PORT = int(os.environ.get("PORT", "8000"))
MODEL_DIR = os.environ["WHISPER_MODEL_DIR"]
MODEL_ID = os.environ.get("WHISPER_MODEL_ID", "whisper-small")  # the name agents sees, kept for its config
MAX_BODY = 25 * 1024 * 1024
model = WhisperModel(MODEL_DIR, device="cpu", compute_type="int8",
                     cpu_threads=int(os.environ.get("STT_THREADS", "3")), num_workers=1)
_busy = threading.Lock()  # one transcription at a time: CPU-bound, and the VM runs the whole stack
LLM_URL = os.environ.get("STT_LLM_URL", "")  # http://litellm:4000/v1/chat/completions; empty: whisper only
LLM_KEY = os.environ.get("STT_LLM_KEY", "")
LLM_MODEL = os.environ.get("STT_LLM_MODEL", "gemini-3.5-flash-lite-stt")
LLM_TIMEOUT = float(os.environ.get("STT_LLM_TIMEOUT", "20"))
LLM_PROMPT = ("Это голосовое сообщение жителя многоквартирного дома в Казахстане. Перепиши дословно, что он говорит, "
              "на том языке, на котором он говорит (русский или казахский, бывает вперемешку). Не переводи, не "
              "исправляй и не пересказывай, без пояснений и кавычек. Если речи нет, ответь пустой строкой. Слова, которые "
              "здесь часто звучат: ОСИ, КСК, УК, председатель ОСИ, совет дома, e-KNOT, кворум, взносы, капремонт; "
              "по-казахски ОСИ төрағасы (төрағасымын), үй кеңесі, пәтер, тұрғын, жарна, дауыс беру.")
KAZAKH = re.compile(r"[әғқңөұүһі]", re.I)
NO_SPEECH = re.compile(r"^\W*(\(|\[)?\s*(тишина|нет речи|речи нет|музыка|шум|no speech|silence)\s*(\)|\])?\W*$", re.I)


def parse_multipart(content_type, raw):
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw)
    if not msg.is_multipart():
        raise ValueError("expected multipart/form-data")
    fields, audio = {}, None
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name == "file":
            audio = part.get_payload(decode=True)
            fields["_mime"] = part.get_content_type()
        elif name:
            fields[name] = (part.get_payload(decode=True) or b"").decode("utf-8", "replace").strip()
    if not audio:
        raise ValueError("file is required")
    return audio, fields


def clean(text):
    """The model's answer as the person's words: no quotes around it, nothing for a note without speech."""
    text = (text or "").strip().strip('"«»').strip()
    return "" if NO_SPEECH.match(text) else text


def via_llm(audio, fields):
    """(text, language) from Gemini through LiteLLM; raises on any failure (the caller falls back to whisper)."""
    mime = fields.get("_mime") or "audio/ogg"
    if not mime.startswith("audio/"):
        mime = "audio/ogg"
    body = {"model": LLM_MODEL, "temperature": 0, "messages": [{"role": "user", "content": [
        {"type": "text", "text": LLM_PROMPT},
        {"type": "file", "file": {"file_data": f"data:{mime};base64," + base64.b64encode(audio).decode(),
                                  "format": mime}}]}]}
    req = urllib.request.Request(LLM_URL, json.dumps(body).encode(), {"Authorization": f"Bearer {LLM_KEY}",
                                                                      "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as r:
        out = json.loads(r.read())
    text = clean(out["choices"][0]["message"]["content"])
    return text, ("kk" if KAZAKH.search(text) else "ru")


def transcribe(audio, fields):
    """(text, info, segments): Gemini first, whisper when it fails. Gemini gives no segments (agents then takes the
    text as it is) and no duration."""
    if LLM_URL and LLM_KEY:
        try:
            text, lang = via_llm(audio, fields)
            return text, SimpleNamespace(language=lang, duration=0.0, backend="llm"), []
        except Exception as e:  # LiteLLM down, a 429, a timeout: the note still gets the local model
            sys.stderr.write(f"llm transcription failed, whisper instead: {type(e).__name__}\n")
    text, info, segs = transcribe_local(audio, fields)
    return text, SimpleNamespace(language=info.language, duration=info.duration, backend="whisper"), segs


def transcribe_local(audio, fields):
    with tempfile.NamedTemporaryFile(dir="/tmp", suffix=".audio") as f:
        f.write(audio)
        f.flush()
        with _busy:
            segments, info = model.transcribe(
                f.name, language=(fields.get("language") or None), vad_filter=True, beam_size=1,
                temperature=0.0, condition_on_previous_text=False)
            segs = list(segments)
    text = " ".join(s.text.strip() for s in segs).strip()
    return text, info, segs


class Handler(BaseHTTPRequestHandler):
    server_version = "salesbot-stt/1"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def log_request(self, code="-", size="-"):
        extra = getattr(self, "_extra", "")
        sys.stderr.write(f"{self.log_date_time_string()} {self.command} {urlsplit(self.path).path} {code}{extra}\n")

    def send(self, code, payload, ctype="application/json; charset=utf-8"):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):  # the caller gave up waiting (agents' 60 s): nothing to send
            sys.stderr.write(f"{self.command} {urlsplit(self.path).path}: caller gone before the answer\n")

    def authed(self):
        token = os.environ.get("STT_API_TOKEN", "")
        got = self.headers.get("Authorization", "")
        if token and hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
            return True
        self.send(401, {"error": {"message": "unauthorized"}})
        return False

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/healthz":
            return self.send(200, {"ok": True})
        if path == "/v1/models":
            if self.authed():
                self.send(200, {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "local"}]})
            return
        self.send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        if urlsplit(self.path).path != "/v1/audio/transcriptions":
            return self.send(404, {"error": {"message": "not found"}})
        if not self.authed():
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_BODY:
                raise ValueError("body missing or too large")
            audio, fields = parse_multipart(self.headers.get("Content-Type", ""), self.rfile.read(n))
            t0 = time.monotonic()
            text, info, segs = transcribe(audio, fields)
            self._extra = (f" {info.backend} lang={info.language} audio={info.duration:.1f}s"
                           f" took={time.monotonic() - t0:.1f}s")
        except ValueError as e:
            return self.send(400, {"error": {"message": str(e)}})
        except Exception as e:  # undecodable audio and the like: say so without echoing content
            sys.stderr.write(f"transcribe failed: {type(e).__name__}\n")
            return self.send(400, {"error": {"message": "could not decode or transcribe audio"}})
        fmt = fields.get("response_format", "json")
        if fmt == "text":
            return self.send(200, text.encode(), "text/plain; charset=utf-8")
        if fmt == "verbose_json":
            return self.send(200, {
                "task": "transcribe", "language": info.language, "duration": info.duration, "text": text,
                "segments": [{"id": i, "start": s.start, "end": s.end, "text": s.text,
                              "avg_logprob": s.avg_logprob, "no_speech_prob": s.no_speech_prob,
                              "compression_ratio": s.compression_ratio, "temperature": s.temperature}
                             for i, s in enumerate(segs)]})
        return self.send(200, {"text": text})


if __name__ == "__main__":
    if not os.environ.get("STT_API_TOKEN"):
        sys.exit("STT_API_TOKEN is not set")
    sys.stderr.write(f"stt: {MODEL_ID} from {MODEL_DIR}, listening on :{PORT}\n")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
