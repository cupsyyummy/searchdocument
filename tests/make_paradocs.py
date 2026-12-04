"""Build the paraphrase test set in testdata/paradocs/ (separate from testdata/docs, so the main
test set and its old runs are unchanged).

Two long synthetic logs with invented facts, each well over the skill's 20-chunk "read everything"
size, so the answer has to be found by searching:
    brannock-ferry-log.md     English, ~110 dated entries
    val-sorna-registro.txt    Italian, ~150 dated entries
Most entries are routine filler generated from templates (fixed seed). A few entries carry a
hand-written "needle" fact. The questions in tests/paraphrase.json ask about the needles in words
that avoid the needle's own vocabulary (and some ask about the Italian log in English), which is
the case word search (BM25) is weakest at.
Run:  python tests/make_paradocs.py
"""
import datetime as dt
import random
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "testdata" / "paradocs"

# ---------------------------------------------------------------- English ferry log
EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December"]

EN_NEEDLES = {  # date -> sentence(s) appended to that day's entry
    (2, 14): "A grey seal took up residence on the pontoon this week and the crew have named him Barnaby.",
    (3, 4): "The hull below the waterline was coated with copper antifouling paint at the Selwick slipway "
            "today; the yard invoiced 18,400 pounds for the work.",
    (4, 2): "The seasonal timetable was published: from 15 April to 30 September there will be hourly "
            "departures between 07:00 and 21:00.",
    (5, 20): "Ticket sales moved to a contactless card reader. Cash will no longer be accepted on board "
             "from 1 July.",
    (6, 28): "Captain Moira Delacourt retired after thirty-one years with the service; her last crossing "
             "was the 17:40 from Brannock.",
    (8, 12): "A gearbox bearing on the port engine overheated mid-channel. The vessel returned on the "
             "starboard engine alone and the service was suspended for three days.",
    (8, 26): "Notice posted: fares for foot passengers go up from 6.50 to 7.20 pounds on 1 September.",
    (9, 9): "The insurer raised the annual premium by 14 percent, citing the August breakdown.",
    (10, 21): "The harbour council granted a twelve-year lease on the Brannock pier at an annual rent of "
              "22,000 pounds.",
    (11, 9): "A passenger fell on the wet stairway to the upper deck and broke her wrist. Non-slip treads "
             "are to be fitted to all stairs within the week.",
}
EN_AVOID = {(4, 15), (9, 30), (7, 1), (9, 1)}  # dates named inside needles: no entry heading on them

EN_POOLS = {
    "weather": ["Wind from the {dir} at {n} knots, {sky}.", "Sea state {state} in the morning, easing later.",
                "Visibility {vis} at first light.", "Tide high at {time}, low at {time2}."],
    "crossings": ["{n} crossings completed; {p} passengers and {v} vehicles carried.",
                  "The {time} sailing was full, with {v} vehicles turned away to the next one.",
                  "Quiet day on the water: {p} passengers over {n} crossings."],
    "delay": ["The {time} departure left {m} minutes late because of {reason}.",
              "No delays recorded.", "All departures on time apart from the {time}, held for {reason}."],
    "crew": ["{name} worked the {shift} shift as {role}.", "{name} and {name2} covered the {shift} shift.",
             "{name} is on leave until {day} {month}."],
    "cargo": ["Freight included {n} pallets of {goods} for {place}.",
              "A trailer of {goods} went across on the {time} for {place}.",
              "Mail and parcels loaded for {place} as usual."],
    "checks": ["Routine checks on the {part} showed nothing unusual.", "The {part} was inspected and logged.",
               "{name} tested the {part}; all in order."],
    "people": ["A school group from {place} travelled on the {time} sailing.",
               "Two cyclists from {place} asked about the return times.",
               "The café served {n} breakfasts before noon.", "Lost property: one umbrella, one glove."],
}
EN_FILL = {
    "dir": ["north", "north-west", "west", "south-west", "south", "east"],
    "sky": ["overcast", "clear skies", "light rain", "fog patches by the jetty", "squalls in the afternoon"],
    "state": ["slight", "moderate", "choppy", "calm"],
    "vis": ["good", "fair", "poor in drizzle", "excellent"],
    "reason": ["a late coach", "loading a livestock trailer", "a ticket machine fault",
               "a medical call on the slipway", "waiting for a delayed delivery van"],
    "name": ["Tomas Reyburn", "Ailsa Groat", "Huw Pennick", "Ruth Calder", "Owen Tasker", "Lena Morrow"],
    "shift": ["early", "late", "day", "weekend"],
    "role": ["mate", "deckhand", "purser", "master"],
    "goods": ["animal feed", "timber", "bottled water", "fencing wire", "builders' sand", "fresh fish"],
    "place": ["Ardlow", "Kelsay", "Merrin Point", "Port Ilsa", "Dunreath"],
    "part": ["ramp hydraulics", "bilge pumps", "radar", "lifejacket lockers", "mooring lines", "fire hoses",
             "navigation lights", "bow thruster"],
}


def en_entries(rng: random.Random) -> list[tuple[str, str]]:
    days, d = [], dt.date(2024, 1, 3)
    while d.year == 2024:
        days.append((d.month, d.day))
        d += dt.timedelta(days=rng.choice([3, 4]))
    days = sorted((set(days) | set(EN_NEEDLES)) - EN_AVOID)
    entries = []
    for m, day in days:
        sents = []
        for pool in EN_POOLS.values():
            for t in rng.sample(pool, k=min(len(pool), rng.choice([2, 3]))):
                sents.append(fill(t, rng, EN_FILL, EN_MONTHS))
        rng.shuffle(sents)
        if (m, day) in EN_NEEDLES:
            sents.insert(rng.randrange(1, len(sents)), EN_NEEDLES[(m, day)])
        entries.append((f"{day} {EN_MONTHS[m - 1]} 2024", " ".join(sents)))
    return entries


# ---------------------------------------------------------------- Italian register
IT_MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
             "settembre", "ottobre", "novembre", "dicembre"]

IT_NEEDLES = {
    (3, 14): "Una nutria ha scavato una tana nell'argine sinistro del canale Rovegno, causando "
             "un'infiltrazione nei campi vicini.",
    (4, 23): "L'assemblea dei consorziati ha approvato il nuovo contributo di bonifica: 38 euro per ettaro.",
    (5, 6): "Sostituita la paratoia di Ca' Loredan; la ditta Fenzi ha fatturato 41.300 euro per il lavoro.",
    (9, 30): "Il geometra Arturo Zanin è andato in pensione dopo ventisei anni di servizio.",
    (11, 18): "Durante la piena di novembre l'idrovora di Ponte Brusà ha funzionato per 212 ore "
              "senza interruzioni.",
}
IT_AVOID: set[tuple[int, int]] = set()

IT_POOLS = {
    "meteo": ["Cielo {cielo}, temperatura minima {n} gradi.", "Vento debole da {dir}.",
              "Pioggia registrata al pluviometro di {luogo}: {n} millimetri."],
    "livelli": ["Livello del collettore principale a {liv} metri.", "Portata del {canale} nella norma.",
                "Il {canale} è stato misurato alle {ora}: livello stabile."],
    "squadre": ["La squadra di {nome} ha lavorato a {luogo}.", "{nome} e {nome2} di turno in sede.",
                "{nome} in ferie fino al {giorno} {mese}."],
    "lavori": ["Sfalcio dell'erba sugli argini del {canale}, tratto di {n} metri.",
               "Pulizia delle griglie della chiavica di {luogo}.",
               "Controllo dei cartelli di divieto lungo il {canale}.",
               "Rimozione di rami caduti nel {canale} vicino a {luogo}."],
    "ufficio": ["Ricevute {n} segnalazioni da agricoltori di {luogo}.",
                "Aggiornato il catasto delle opere per il comprensorio di {luogo}.",
                "Riunione tecnica in sede alle {ora}.", "Inviate le richieste di preventivo per il gasolio."],
}
IT_FILL = {
    "cielo": ["sereno", "nuvoloso", "coperto", "variabile", "nebbioso al mattino"],
    "dir": ["nord", "nord-est", "est", "sud", "ovest"],
    "luogo": ["Saletto", "Borgo Fieno", "Corte Mussi", "Valdorsa", "Pra' Longo"],
    "liv": ["1,20", "1,35", "0,95", "1,60", "1,10"],
    "canale": ["canale Sorna", "scolo Fossetta", "canale Morto", "scolo Bragadina"],
    "ora": ["8:30", "10:00", "14:15", "16:45"],
    "nome": ["Lucia Bortot", "Davide Furlan", "Marta Pavan", "Enrico Tessaro", "Giulia Rizzato"],
}


def it_entries(rng: random.Random) -> list[tuple[str, str]]:
    days, d = [], dt.date(2024, 1, 5)
    while d.year == 2024:
        days.append((d.month, d.day))
        d += dt.timedelta(days=rng.choice([2, 3]))
    days = sorted((set(days) | set(IT_NEEDLES)) - IT_AVOID)
    entries = []
    for m, day in days:
        sents = []
        for pool in IT_POOLS.values():
            for t in rng.sample(pool, k=min(len(pool), rng.choice([2, 3]))):
                sents.append(fill(t, rng, IT_FILL, IT_MONTHS, it=True))
        rng.shuffle(sents)
        if (m, day) in IT_NEEDLES:
            sents.insert(rng.randrange(1, len(sents)), IT_NEEDLES[(m, day)])
        entries.append((f"{day} {IT_MONTHS[m - 1]} 2024", " ".join(sents)))
    return entries


# ---------------------------------------------------------------- shared
# dates that are answers in tests/paraphrase.json: filler must never mention them
FACT_DATES = {"4 March", "1 July", "15 April", "30 September", "6 maggio"}


def fill(template: str, rng: random.Random, pools: dict, months: list[str], it: bool = False) -> str:
    vals = {k: rng.choice(v) for k, v in pools.items()}
    vals["dir"] = rng.choice(pools["dir"])
    vals["n"] = rng.randint(3, 60)
    vals["p"], vals["v"], vals["m"] = rng.randint(40, 400), rng.randint(5, 60), rng.randint(5, 40)
    vals["day"] = vals["giorno"] = rng.randint(2, 27)
    vals["month"] = vals["mese"] = rng.choice(months)
    if f"{vals['day']} {vals['month']}" in FACT_DATES:  # keep answer dates out of the filler
        vals["day"] = vals["giorno"] = vals["day"] + 1  # (no extra random draw: the rest stays the same)
    hh = rng.randint(6, 20)
    vals["time"], vals["time2"] = f"{hh:02d}:{rng.choice(['05', '15', '30', '45'])}", f"{(hh + 6) % 24:02d}:10"
    key2 = "nome" if it else "name"
    vals[key2 + "2"] = rng.choice([x for x in pools[key2] if x != vals[key2]])
    return template.format(**vals)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    en = en_entries(random.Random(1342))
    md = ["# Brannock Ferry Service - operations log 2024", "",
          "Daily log kept by the duty master. Entries are in date order.", ""]
    for head, body in en:
        md += [f"## {head}", "", body, ""]
    (OUT / "brannock-ferry-log.md").write_text("\n".join(md), encoding="utf-8")

    it = it_entries(random.Random(2024))
    txt = ["CONSORZIO DI BONIFICA DELLA VAL SORNA", "Registro dei lavori - anno 2024", ""]
    for head, body in it:
        txt += [head.upper(), "", body, ""]
    (OUT / "val-sorna-registro.txt").write_text("\n".join(txt), encoding="utf-8")
    for p in sorted(OUT.iterdir()):
        if p.is_file():
            words = len(p.read_text(encoding="utf-8").split())
            print(f"{p.name:28} {words:>7,} words")


if __name__ == "__main__":
    main()
