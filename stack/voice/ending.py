"""How a call ends, decided in code (bot.py uses it): the model forgets end_call or keeps the line open after
"ок, до свидания", and the person may ask to stop in Russian or in Kazakh.

  wants_hangup   a request to end: «стоп» or «тоқта» as a short turn, «положите трубку», «не звоните»,
                 «қоңырау шалмаңыз». The agent says one short goodbye, then the line closes (bot.py).
  NO_MORE_CALLS  the part of such a request that is also a refusal of further calls (outbound campaigns).
  is_closing     after the agent's goodbye, a reply that only closes the call («ок», «спасибо», «сау болыңыз»);
                 any real turn keeps the call.
  FAREWELL       the agent's own goodbye at the end of its turn.
  spoken         Gemini Live now and then writes the tool call as text: "<metadata>{command: "end_call"}</metadata>".
Imperatives only: «не звоните», not «мне никто не звонил»; a lone «Всё?» is a question, not a stop.

Stdlib only, no I/O.
"""
import re

HANGUP = re.compile(r"(повес\w*|полож\w*|клад\w*|брос\w*)\s+трубк|не\s+звони(те)?\b|больше\s+не\s+(звони(те)?|надо\s+звонить)\b"
                    r"|отключ(ись|итесь)|заканчива(й|йте)\b|заверш(ай|айте|ите)\s+(звонок|разговор)|отбой"
                    r"|тұтқа\w*\s+қой|қоңырау\s+шалма(ңыз|ңдар)?\b|хабарласпа(ңыз|ңдар)?\b|сөйлесуді\s+тоқтат", re.I)
SHORT_STOP = re.compile(r"^(?![^?]*\?)\W*(стоп|хватит|всё|все|достаточно|не\s+надо|не\s+нужно|тоқта\w*|жетеді|болды"
                        r"|керек\s+емес|қажет\s+емес)(\W+(стоп|хватит|спасибо|всё|все|рақмет|рахмет|жетеді|болды))*\W*$",
                        re.I)
NO_MORE_CALLS = re.compile(r"не\s+звони(те)?\b|больше\s+не\s+(звони(те)?|надо\s+звонить)\b|^\W*(стоп|тоқта\w*)\W*$"
                           r"|қоңырау\s+шалма(ңыз|ңдар)?\b|хабарласпа(ңыз|ңдар)?\b", re.I)
FAREWELL = re.compile(r"(всего\s+(доброго|хорошего)|до\s+свидания|хорошего\s+(вам\s+)?(дня|вечера)|до\s+связи"
                      r"|сау\s+болыңыз|қош\s+болыңыз|көріскенше)[\s.!)]*$", re.I)
BYE_WORDS = re.compile(r"свидани|\bпока\b|всего\s+(доброго|хорошего)|до\s+связи|хорошего\s+(дня|вечера)|сау\s+бол"
                       r"|қош\s+бол|көріскенше", re.I)
ACK = {"ок", "окей", "о'кей", "ok", "okay", "хорошо", "ладно", "спасибо", "благодарю", "ага", "угу", "да", "нет",
       "понятно", "понял", "поняла", "давайте", "взаимно", "и", "вам", "тоже", "ну", "всё", "все", "так",
       "рахмет", "рақмет", "жақсы", "жарайды", "иә", "иа", "жоқ", "түсінікті", "сізге", "де"}
TEXT_CALL = re.compile(r"<metadata>.*?</metadata>|\{\s*command\s*:[^}]*\}", re.S | re.I)


def wants_hangup(text):
    return bool(HANGUP.search(text or "") or SHORT_STOP.match(text or ""))


def is_closing(text):
    """A reply after the goodbye that ends the call: a farewell anywhere, or only acknowledgements."""
    words = re.findall(r"[\w']+", (text or "").lower().replace("’", "'"))
    return bool(BYE_WORDS.search(text or "")) or (bool(words) and all(w in ACK for w in words))


def spoken(text):
    """(what was said, whether the text carried an end_call)."""
    text = text or ""
    return TEXT_CALL.sub("", text).strip(), bool(re.search(r"end_call", text))
