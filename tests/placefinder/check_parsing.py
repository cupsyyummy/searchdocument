"""Grade the parameters runners wrote for tests/placefinder/parsing.json.

Usage: python tests/placefinder/check_parsing.py RUN_DIR

RUN_DIR holds one file per case, pNN.json: either the parameters (a JSON object for placefinder.py) or
{"ask": "the question to the user"} when the request can't be searched as it stands. Each file is first
validated with placefinder.py's own normalize_params, then checked against the case's expectations.
"""
import json
import sys
import unicodedata
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "skill" / "placefinder" / "scripts"))
import placefinder as pf  # noqa: E402


def fold(s):
    return "".join(c for c in unicodedata.normalize("NFKD", str(s).lower()) if not unicodedata.combining(c))


def check(raw: dict, exp: dict) -> list[str]:
    if exp.get("ask_user"):
        return [] if isinstance(raw.get("ask"), str) and raw["ask"].strip() else ["should have asked the user"]
    if "ask" in raw:
        return [f"asked instead of searching: {raw['ask']!r}"]
    try:
        p = pf.normalize_params(raw)
    except pf.ParamError as e:
        return [f"invalid parameters: {e}"]
    errs = []
    anchor = fold(p["anchor"])
    for w in exp.get("anchor_all", []):
        if fold(w) not in anchor:
            errs.append(f"anchor {p['anchor']!r} lacks {w!r}")
    if exp.get("anchor_any") and not any(fold(w) in anchor for w in exp["anchor_any"]):
        errs.append(f"anchor {p['anchor']!r} has none of {exp['anchor_any']}")
    query = fold(p["query"])
    for w in exp.get("anchor_all", []):
        if fold(w) in query:
            errs.append(f"query {p['query']!r} contains the place {w!r}")
    if "type_any" in exp and p.get("type") not in exp["type_any"]:
        errs.append(f"type {p.get('type')!r} not in {exp['type_any']}")
    if exp.get("fuel") != p.get("fuel"):
        errs.append(f"fuel {p.get('fuel')!r} != {exp.get('fuel')!r}")
    if exp.get("cheap") and not (p["weights"]["price"] >= 0.3 - 1e-9 or p.get("price")):
        errs.append(f"asked for cheap places, but price weight is {p['weights']['price']:.2f} and no price filter")
    for key in ("radius_km", "weights_quality", "weights_distance", "weights_price", "top", "min_reviews"):
        if key in exp:
            lo, hi = exp[key]
            v = p["weights"][key[8:]] if key.startswith("weights_") else p[key]
            if not lo - 1e-9 <= v <= hi + 1e-9:
                errs.append(f"{key} {v:g} not in [{lo}, {hi}]")
    for key in ("min_rating", "min_reviews", "price", "open_at"):
        if key not in exp and key + "_any" not in exp and p.get(key):
            errs.append(f"{key} {p[key]} was not asked for")
    if "open_now" not in exp and p["open_now"]:
        errs.append("open_now was not asked for")
    if "min_rating" in exp and p.get("min_rating") != exp["min_rating"]:
        errs.append(f"min_rating {p.get('min_rating')} != {exp['min_rating']}")
    if "price" in exp and p.get("price") != exp["price"]:
        errs.append(f"price {p.get('price')} != {exp['price']}")
    if "price_any" in exp and p.get("price") not in exp["price_any"]:
        errs.append(f"price {p.get('price')} not one of {exp['price_any']}")
    if "open_at" in exp:
        oa, e = p.get("open_at"), exp["open_at"]
        day = pf.parse_day(e["day"])
        if "minute_any" in e:
            ranges = e["minute_any"]
        elif e.get("minute") is None:
            ranges = None  # any time that day: the minute must be left out
        else:
            ranges = [e["minute"]]
        if e["day"] == "today" and str(raw.get("open_at", {}).get("day", "today")).lower() in (
                "today", "oggi", "tonight", "stasera"):
            day = oa["day"] if oa else day  # resolved when the runner wrote it, not now
        ok = bool(oa) and oa["day"] == day and (
            oa["minute"] is None if ranges is None
            else oa["minute"] is not None and any(lo <= oa["minute"] <= hi for lo, hi in ranges))
        if not ok:
            errs.append(f"open_at {oa} != day {day}, minute {'any (left out)' if ranges is None else ranges}")
    if exp.get("open_now") and not p["open_now"]:
        errs.append("open_now not set")
    if "language" in exp and p["language"].lower().split("-")[0] != exp["language"]:
        errs.append(f"language {p['language']!r} != {exp['language']!r}")
    return errs


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    run = Path(sys.argv[1])
    cases = json.loads((Path(__file__).parent / "parsing.json").read_text(encoding="utf-8"))["cases"]
    passed = 0
    for c in cases:
        f = run / f"{c['id']}.json"
        try:
            raw = json.loads(f.read_text(encoding="utf-8-sig"))
            errs = check(raw, c["expect"]) if isinstance(raw, dict) else ["not a JSON object"]
        except (OSError, json.JSONDecodeError) as e:
            errs = [f"can't read {f.name}: {e}"]
        passed += not errs
        print(f"{'PASS' if not errs else 'FAIL'} {c['id']}  {c['request']}")
        for e in errs:
            print(f"       - {e}")
    print(f"\n{passed}/{len(cases)} passed")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
