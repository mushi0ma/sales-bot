"""Level 2 of the dialog core: the stage of the sale, decided in code from the facts level 1 accepted (extract.py).

Only the ОСИ (its chairman or council) or a management company connects e-KNOT services; a resident cannot buy,
but can pass the service to the chairman. So the stage follows who the person is and what the manager needs to
price the house:

    ROLE_UNKNOWN  the person has not said who they are for the house
    RESIDENT      owner, tenant or resident: the resident's path (show the chairman, the app, Аудитор ЖКХ)
    DECIDER       chairman, council member or management company, house and apartments not known yet
    QUALIFIED     a decider with the house or the apartment count: ready for the manager (funnel stage QUALIFIED)

Stdlib only, no I/O. group-watcher calls it after each profile change; the voice agent will call the same.
"""
DECIDERS = {"CHAIRMAN", "COUNCIL", "UK"}
RESIDENTS = {"OWNER", "TENANT", "RESIDENT"}
ORDER = ("ROLE_UNKNOWN", "RESIDENT", "DECIDER", "QUALIFIED")


def _value(profile, field):
    return ((profile or {}).get(field) or {}).get("value")


def stage(profile):
    role = _value(profile, "role")
    if role in DECIDERS:
        return "QUALIFIED" if _value(profile, "house") or _value(profile, "apartments") else "DECIDER"
    if role in RESIDENTS:
        return "RESIDENT"
    return "ROLE_UNKNOWN"


def missing(profile):
    """The facts still to learn at this stage, in the order to ask them."""
    s = stage(profile)
    if s == "ROLE_UNKNOWN":
        return ["role"]
    if s in ("DECIDER", "QUALIFIED"):
        return [f for f in ("apartments", "house") if not _value(profile, f)]
    return []


def events(old_profile, new_profile):
    """Funnel events the change means: ["lead.qualified"] when the person became qualified now. A later correction
    (a chairman who turns out to be an owner) does not pull the card back: the funnel only moves forward."""
    return ["lead.qualified"] if stage(new_profile) == "QUALIFIED" != stage(old_profile) else []
