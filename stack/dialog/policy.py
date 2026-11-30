"""Level 3 of the dialog core: the next step of the sale, chosen in code from the stage (stages.py), not by the model.

group-watcher writes it to the conversation attribute `salesbot_next` whenever the facts change (and with the offer),
and the seller follows it after answering what the person asked (seller-prompt.md rule 11). The model still writes
the words; which question comes next and when the manager is called is decided here, the same way for chat and,
later, for voice. When the size of the house is known, the handoff step carries the price computed by tariff.py.

Stdlib only, no I/O.
"""
import stages
import tariff

STEPS = {
    "ASK_ROLE": "Узнай, кто собеседник для дома: председатель ОСИ, член совета, УК или жилец. Спроси одним коротким "
                "вопросом после ответа на его вопрос. Менеджеру пока не передавай.",
    "RESIDENT": "Собеседник жилец: услугу подключает ОСИ (председатель) или УК. Помоги по его вопросу; предложи "
                "показать ссылку на услугу председателю или вынести её на собрание; спор с соседями, УК или ОСИ — "
                "Аудитор ЖКХ. Менеджеру передавай, только если он сам просит связаться с председателем.",
    "ASK_SIZE": "Собеседник решает за дом. Если ему интересно, спроси одним вопросом, сколько в доме квартир, и "
                "после ответа передай менеджеру. Если не знает или просит менеджера сразу — передавай.",
    "HANDOFF": "Роль и размер дома известны. Если ему интересно, назови подходящий тариф из базы знаний и передай "
               "диалог менеджеру (метка lead, заметка, handoff_to_human). Роль и квартиры не переспрашивай.",
}

BY_STAGE = {"ROLE_UNKNOWN": "ASK_ROLE", "RESIDENT": "RESIDENT", "DECIDER": "ASK_SIZE", "QUALIFIED": "HANDOFF"}


def next_step(profile, opted_out=False):
    """(code, instruction for the seller); ("", "") after «стоп»: nothing to sell (rule 9)."""
    if opted_out:
        return "", ""
    code = BY_STAGE[stages.stage(profile)]
    price = tariff.facts(profile) if code == "HANDOFF" else ""
    if price:  # the sum is computed here, the seller only repeats it (tariff.py)
        return code, (STEPS[code].replace("назови подходящий тариф из базы знаний", "назови расчёт ниже (он про "
                      "онлайн-голосование; цены других услуг — из базы знаний)") + " Расчёт: " + price)
    return code, STEPS[code]


def attribute(profile, opted_out=False):
    code, text = next_step(profile, opted_out)
    return f"{code}: {text}" if code else ""
