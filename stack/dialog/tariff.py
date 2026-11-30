"""The price for the person's house, computed in code from the catalog (services.json, online_voting page).

The seller used to work the tariff out itself from the knowledge search: «за каждые 150 квартир» times the
apartments is arithmetic the model gets wrong or rounds. Here it is done once, and the result goes into the next
step (policy.py, attribute `salesbot_next`), so the model only repeats it. Only online voting is priced by the size
of the house; the meetings tariff depends on participants and hours, the other services have no public price.
The figures check.py must accept are `sums()`.

Stdlib only, no I/O.
"""
LITE, LITE_MAX = 12_000, 70            # Lite: up to 70 apartments and non-residential premises
STANDARD, STANDARD_BLOCK = 25_000, 150  # Стандарт: for every 150 apartments
SUBSCRIPTION, SUBSCRIPTION_MAX = 18_000, 450  # monthly, houses up to 450 apartments; also dispatcher and debt calls
MAX_BLOCKS = 20


def money(n):
    return f"{n:,}".replace(",", " ") + " тенге"


def voting(apartments):
    """(plan, sum) of one online vote for a house of `apartments`, or None when the size is unknown."""
    if not apartments or apartments < 1:
        return None
    if apartments <= LITE_MAX:
        return "Lite", LITE
    blocks = -(-apartments // STANDARD_BLOCK)
    return "Стандарт", STANDARD * blocks


def facts(profile):
    """The price facts for the next step, in words the seller may repeat. Empty when the size is unknown."""
    n = ((profile or {}).get("apartments") or {}).get("value")
    v = voting(n) if isinstance(n, int) else None
    if not v:
        return ""
    plan, total = v
    if plan == "Lite":
        out = f"Онлайн-голосование для {n} квартир: тариф Lite, {money(LITE)} (до {LITE_MAX} квартир)."
    else:
        blocks = total // STANDARD
        out = (f"Онлайн-голосование для {n} квартир: тариф Стандарт, {money(STANDARD)} за каждые {STANDARD_BLOCK} "
               f"квартир" + (f", для этого дома {money(total)}." if blocks > 1 else "."))
    if n <= SUBSCRIPTION_MAX:
        out += (f" Есть подписка {money(SUBSCRIPTION)} в месяц (дома до {SUBSCRIPTION_MAX} квартир): кроме голосования, "
                "цифровая диспетчерская и ежемесячный обзвон должников.")
    return out + " Окончательный расчёт делает менеджер."


def sums():
    """Every sum facts() can name, as digits (check.py allows them)."""
    return {str(LITE), str(SUBSCRIPTION)} | {str(STANDARD * k) for k in range(1, MAX_BLOCKS + 1)}
