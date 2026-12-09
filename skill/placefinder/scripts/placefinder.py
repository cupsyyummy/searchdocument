"""Find the best places of a kind near a place, ranked by the user's parameters.

Usage:
  python placefinder.py search PARAMS [--dry-run] [--allow-paid]   # Google Places API (New)
  python placefinder.py anchor "Parco di Monza, Monza" [--language it] [--region IT]
  python placefinder.py rank PARAMS --candidates FILE              # browser fallback: no network
  python placefinder.py usage                                      # requests made this month

PARAMS is a JSON file, "-" for stdin, or the JSON text itself (starting with "{"). Its keys are listed
in SKILL.md. The API key is read from the GOOGLE_PLACES_API_KEY environment variable, sent only in the
X-Goog-Api-Key header and never printed. Output is JSON on stdout.

Exit codes: 0 ok, 2 bad parameters, 3 no API key (use the browser fallback), 4 the search would go past
the free monthly requests, or the request counter can't be read (re-run with --allow-paid only if the user
agrees), 5 the API returned an error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
KEY_ENV = "GOOGLE_PLACES_API_KEY"

# Field masks. Billing goes by the highest tier of any field asked for (Text Search New field lists).
PRO_FIELDS = {"places.id", "places.name", "places.displayName", "places.formattedAddress",
              "places.shortFormattedAddress", "places.location", "places.viewport", "places.types",
              "places.primaryType", "places.googleMapsUri", "places.businessStatus",
              "places.utcOffsetMinutes", "nextPageToken"}
ENTERPRISE_FIELDS = {"places.rating", "places.userRatingCount", "places.priceLevel",
                     "places.regularOpeningHours", "places.currentOpeningHours", "places.websiteUri",
                     "places.nationalPhoneNumber"}
ANCHOR_MASK = ["places.displayName", "places.formattedAddress", "places.location", "places.viewport",
               "places.types"]
SEARCH_MASK = ["places.id", "places.displayName", "places.formattedAddress", "places.location",
               "places.types", "places.primaryType", "places.googleMapsUri", "places.businessStatus",
               "places.utcOffsetMinutes", "places.rating", "places.userRatingCount", "places.priceLevel",
               "places.regularOpeningHours", "places.currentOpeningHours", "nextPageToken"]
FREE_PER_MONTH = {"pro": 5000, "enterprise": 1000}  # Text Search Pro / Enterprise free monthly caps
WARN_AT = 0.8

PRICE_LEVELS = ["free", "inexpensive", "moderate", "expensive", "very_expensive"]
PRICE_ALIASES = {"cheap": "inexpensive", "economico": "inexpensive", "low": "inexpensive",
                 "medium": "moderate", "mid": "moderate", "medio": "moderate",
                 "pricey": "expensive", "caro": "expensive", "luxury": "very_expensive",
                 "very expensive": "very_expensive"}
DAYS = {  # Google's numbering: 0 = Sunday
    "sunday": 0, "sun": 0, "domenica": 0, "dom": 0,
    "monday": 1, "mon": 1, "lunedi": 1, "lunedì": 1, "lun": 1,
    "tuesday": 2, "tue": 2, "martedi": 2, "martedì": 2, "mar": 2,
    "wednesday": 3, "wed": 3, "mercoledi": 3, "mercoledì": 3, "mer": 3,
    "thursday": 4, "thu": 4, "giovedi": 4, "giovedì": 4, "gio": 4,
    "friday": 5, "fri": 5, "venerdi": 5, "venerdì": 5, "ven": 5,
    "saturday": 6, "sat": 6, "sabato": 6, "sab": 6,
}
DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
WEEK = 7 * 1440
PRIOR_WEIGHT = 20       # reviews' worth of "average" mixed into every rating (Bayesian average)
FEW_REVIEWS = 10
LARGE_ANCHOR_KM = 10.0
# a bare "Closed"/"Chiuso" on a Maps listing means closed right now, so it never counts as closed down
CLOSED_STATUSES = {"CLOSED_PERMANENTLY", "CLOSED_TEMPORARILY"}

# Tests replace this with a fake: transport(url, body, field_mask, key) -> response dict.
TRANSPORT = None


class ParamError(Exception):
    pass


class ApiError(Exception):
    pass


class BilledApiError(ApiError):
    """Google answered 200 (a billed request) but the body couldn't be read."""


# ---------------------------------------------------------------- parameters

def decode_bytes(raw: bytes, what: str) -> str:
    """UTF-8 (with or without BOM), or UTF-16 with a BOM (what PowerShell 5.1's > and Out-File write)."""
    try:
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16")
        return raw.decode("utf-8-sig")
    except UnicodeError:
        raise ParamError(f"{what} is not UTF-8 text; save it as UTF-8")


def read_text(path: str, what: str) -> str:
    try:
        return decode_bytes(Path(path).read_bytes(), what)
    except OSError as e:
        raise ParamError(f"can't read {what} {path}: {e}")


def load_params(arg: str) -> dict:
    try:
        if arg == "-":
            text = decode_bytes(sys.stdin.buffer.read(), "the parameters")
        elif arg.lstrip().startswith("{"):
            text = arg
        else:
            text = read_text(arg, "parameters file")
        data = json.loads(text)
    except OSError as e:
        raise ParamError(f"can't read {arg}: {e}")
    except json.JSONDecodeError as e:
        raise ParamError(f"parameters are not valid JSON: {e}")
    if not isinstance(data, dict):
        raise ParamError("parameters must be a JSON object")
    return normalize_params(data)


def parse_price(value) -> str:
    v = str(value).strip().lower()
    if v and set(v) <= {"€", "$"}:
        n = len(v)
        if n > 4:
            raise ParamError(f"price {value!r}: use € to €€€€")
        return PRICE_LEVELS[n]
    v = v.replace("price_level_", "").replace("-", "_")
    v = PRICE_ALIASES.get(v, v).replace(" ", "_")
    if v not in PRICE_LEVELS:
        raise ParamError(f"price {value!r}: use one of {', '.join(PRICE_LEVELS)} or € to €€€€")
    return v


def parse_day(value) -> int:
    if isinstance(value, bool):
        raise ParamError(f"day {value!r}: use a day name")
    if isinstance(value, int):
        if 0 <= value <= 6:
            return value
        raise ParamError(f"day {value}: numbers go 0 (Sunday) to 6 (Saturday)")
    v = str(value).strip().lower()
    if v in DAYS:
        return DAYS[v]
    if v in ("today", "oggi", "tomorrow", "domani"):
        d = dt.date.today() + dt.timedelta(days=1 if v in ("tomorrow", "domani") else 0)
        return (d.weekday() + 1) % 7
    raise ParamError(f"day {value!r}: use a day name such as saturday or sabato")


def parse_time(value) -> int:
    m = re.fullmatch(r"\s*(\d{1,2})(?:[:.](\d{2}))?\s*", str(value))
    if not m or int(m.group(1)) > 24 or int(m.group(2) or 0) > 59 or (int(m.group(1)) == 24 and int(m.group(2) or 0)):
        raise ParamError(f"time {value!r}: use HH:MM, e.g. 10:00 or 21:30")
    return int(m.group(1)) * 60 + int(m.group(2) or 0)


def normalize_params(p: dict) -> dict:
    out = {}
    q = str(p.get("query") or "").strip()
    if not q:
        raise ParamError('"query" is required: what to look for, without the place (e.g. "barber shop")')
    out["query"] = q
    if p.get("type"):
        if not re.fullmatch(r"[a-z_]+", str(p["type"])):
            raise ParamError(f'"type" {p["type"]!r} must be a Places type such as barber_shop')
        out["type"] = str(p["type"])
    out["strict_type"] = bool(p.get("strict_type", False))

    anchor = str(p.get("anchor") or "").strip()
    loc = p.get("anchor_location")
    if loc is not None:
        try:
            lat, lng = float(loc["lat"]), float(loc["lng"])
        except (TypeError, KeyError, ValueError):
            raise ParamError('"anchor_location" must look like {"lat": 45.58, "lng": 9.27}')
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise ParamError('"anchor_location" is out of range')
        out["anchor_location"] = {"lat": lat, "lng": lng}
    if not anchor and loc is None:
        raise ParamError('give "anchor" (a named place, e.g. "Parco di Monza, Monza") or "anchor_location"')
    out["anchor"] = anchor
    out["anchor_area"] = bool(p.get("anchor_area", True))
    try:
        out["anchor_extra_km"] = min(max(float(p.get("anchor_extra_km") or 0), 0.0), 10.0)
    except (TypeError, ValueError):
        raise ParamError('"anchor_extra_km" must be a number')

    try:
        r = float(p.get("radius_km", 1.5))
    except (TypeError, ValueError):
        raise ParamError('"radius_km" must be a number')
    if not 0.05 <= r <= 50:
        raise ParamError('"radius_km" must be between 0.05 and 50')
    out["radius_km"] = r

    if p.get("min_rating") is not None:
        try:
            mr = float(p["min_rating"])
        except (TypeError, ValueError):
            raise ParamError('"min_rating" must be a number')
        if not 0 <= mr <= 5:
            raise ParamError('"min_rating" must be between 0 and 5')
        out["min_rating"] = mr
    try:
        out["min_reviews"] = max(0, int(p.get("min_reviews") or 0))
    except (TypeError, ValueError):
        raise ParamError('"min_reviews" must be a whole number')

    price = p.get("price")
    if price:
        if isinstance(price, str):
            price = [price]
        out["price"] = sorted({parse_price(x) for x in price}, key=PRICE_LEVELS.index)

    if p.get("open_at") and p.get("open_now"):
        raise ParamError('use "open_at" or "open_now", not both')
    if p.get("open_at"):
        oa = p["open_at"]
        if not isinstance(oa, dict) or all(oa.get(k) in (None, "") for k in ("day", "time")):
            raise ParamError('"open_at" must look like {"day": "saturday", "time": "10:00"} (day or time may be left out)')
        day = parse_day(oa["day"]) if oa.get("day") not in (None, "") else parse_day("today")
        minute = parse_time(oa["time"]) if oa.get("time") not in (None, "") else None  # None: any time that day
        out["open_at"] = {"day": day, "minute": minute}
    out["open_now"] = bool(p.get("open_now", False))

    w = p.get("weights") or {}
    try:
        wq, wd = float(w.get("quality", 0.7)), float(w.get("distance", 0.3))
    except (TypeError, ValueError, AttributeError):
        raise ParamError('"weights" must look like {"quality": 0.7, "distance": 0.3}')
    if wq < 0 or wd < 0 or wq + wd == 0:
        raise ParamError('"weights" must be non-negative and not both zero')
    out["weights"] = {"quality": wq / (wq + wd), "distance": wd / (wq + wd)}

    out["language"] = str(p.get("language") or "en")
    if p.get("region"):
        if not re.fullmatch(r"[A-Za-z]{2}", str(p["region"])):
            raise ParamError('"region" must be a two-letter code such as IT')
        out["region"] = str(p["region"]).upper()
    try:
        mx = int(p.get("max_results", 60))
        top = int(p.get("top", 10))
    except (TypeError, ValueError):
        raise ParamError('"max_results" and "top" must be whole numbers')
    out["max_results"] = min(max(mx, 1), 60)
    out["top"] = max(top, 1)
    return out


# ---------------------------------------------------------------- geometry

def haversine_km(a: dict, b: dict) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a["lat"], a["lng"], b["lat"], b["lng"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def distance_to_area_km(point: dict, area: dict) -> float:
    """Distance from a point to the anchor's area (a lat/lng box); 0 inside it."""
    lat = min(max(point["lat"], area["low"]["lat"]), area["high"]["lat"])
    lng = min(max(point["lng"], area["low"]["lng"]), area["high"]["lng"])
    return haversine_km(point, {"lat": lat, "lng": lng})


def expand_area(area: dict, km: float) -> dict:
    mid_lat = (area["low"]["lat"] + area["high"]["lat"]) / 2
    dlat = km / 111.32
    dlng = km / (111.32 * max(math.cos(math.radians(mid_lat)), 0.01))
    return {"low": {"lat": max(area["low"]["lat"] - dlat, -90), "lng": max(area["low"]["lng"] - dlng, -180)},
            "high": {"lat": min(area["high"]["lat"] + dlat, 90), "lng": min(area["high"]["lng"] + dlng, 180)}}


def point_area(loc: dict) -> dict:
    return {"low": dict(loc), "high": dict(loc)}


def area_size_km(area: dict) -> float:
    return haversine_km(area["low"], area["high"])


def g_latlng(loc: dict) -> dict:
    return {"latitude": loc["lat"], "longitude": loc["lng"]}


def from_g(loc: dict | None) -> dict | None:
    if not isinstance(loc, dict) or "latitude" not in loc or "longitude" not in loc:
        return None
    return {"lat": float(loc["latitude"]), "lng": float(loc["longitude"])}


# ---------------------------------------------------------------- opening hours

def open_at(hours, day: int, minute):
    """True/False if the opening hours say, None if unknown. hours: Google regularOpeningHours.
    minute None means "at any time that day"."""
    if not isinstance(hours, dict):
        return None
    periods = hours.get("periods")
    if not isinstance(periods, list) or not periods:
        return None
    if minute is None:
        return any(open_at(hours, day, m) for m in range(0, 1440, 15))
    w = (day * 1440 + minute) % WEEK
    for per in periods:
        o = per.get("open") if isinstance(per, dict) else None
        if not isinstance(o, dict):
            continue
        c = per.get("close")
        if not isinstance(c, dict):  # an open with no close: open around the clock
            return True
        start = int(o.get("day", 0)) * 1440 + int(o.get("hour", 0)) * 60 + int(o.get("minute", 0))
        end = int(c.get("day", 0)) * 1440 + int(c.get("hour", 0)) * 60 + int(c.get("minute", 0))
        if end <= start:  # wraps past Saturday night into Sunday
            end += WEEK
        if start <= w < end or start <= w + WEEK < end:
            return True
    return False


def local_now(utc_offset_minutes):
    now = dt.datetime.now(dt.timezone.utc)
    if utc_offset_minutes is not None:
        now = now + dt.timedelta(minutes=int(utc_offset_minutes))
    else:
        now = dt.datetime.now()
    return (now.weekday() + 1) % 7, now.hour * 60 + now.minute


def fmt_when(day: int, minute) -> str:
    if minute is None:
        return DAY_NAMES[day]
    return f"{DAY_NAMES[day]} {minute // 60:02d}:{minute % 60:02d}"


# ---------------------------------------------------------------- usage counter

def usage_path() -> Path:
    base = os.environ.get("PLACEFINDER_HOME")
    return Path(base) if base else Path.home() / ".placefinder"


def month_key() -> str:
    return dt.date.today().strftime("%Y-%m")


class UsageError(Exception):
    pass


def read_usage() -> dict:
    f = usage_path() / "usage.json"
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
            raise ValueError("unexpected shape")
        for m in data.values():
            for v in m.values():
                int(v)
        return data
    except (OSError, ValueError, TypeError) as e:
        raise UsageError(f"the request counter {f} can't be read ({e}); the free-request check can't run. "
                         f"Fix or delete the file (deleting it resets this month's count to 0).")


def month_usage() -> dict:
    m = read_usage().get(month_key(), {})
    return {t: int(m.get(t, 0)) for t in FREE_PER_MONTH}


def month_assumed() -> bool:
    try:
        return bool(read_usage().get(month_key(), {}).get("assumed_from_broken_file"))
    except UsageError:
        return False


def add_usage(tier: str, n: int = 1) -> None:
    try:
        data = read_usage()
    except UsageError:  # only reached with --allow-paid; keep the broken file for the user to look at
        broken = usage_path() / "usage.json"
        broken.replace(broken.with_name(f"usage.broken-{int(time.time())}.json"))
        # the real count is unknown: assume the free requests are used up, so later searches still stop
        data = {month_key(): dict(FREE_PER_MONTH, assumed_from_broken_file=True)}
    m = data.setdefault(month_key(), {})
    m[tier] = int(m.get(tier, 0)) + n
    folder = usage_path()
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".usage-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        for attempt in range(40):
            try:
                os.replace(tmp, folder / "usage.json")
                break
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def usage_report() -> dict:
    try:
        used = month_usage()
    except UsageError as e:
        return {"month": month_key(), "error": str(e)}
    rep = {"month": month_key(), "counted_on": "this computer only"}
    for tier, cap in FREE_PER_MONTH.items():
        rep[tier] = {"requests": used[tier], "free_per_month": cap}
    warn = [f"{tier}: {used[tier]} of {cap} free requests used this month"
            for tier, cap in FREE_PER_MONTH.items() if used[tier] >= WARN_AT * cap]
    if month_assumed():
        warn.append("the counter file was unreadable, so this month's free requests are assumed used up")
    if warn:
        rep["warning"] = "; ".join(warn)
    return rep


# ---------------------------------------------------------------- API

def field_tier(mask: list[str]) -> str:
    unknown = [f for f in mask if f not in PRO_FIELDS | ENTERPRISE_FIELDS]
    if unknown:  # Atmosphere fields (reviews, outdoorSeating, ...) are deliberately not supported
        raise ValueError(f"fields not allowed: {unknown}")
    return "enterprise" if any(f in ENTERPRISE_FIELDS for f in mask) else "pro"


def http_transport(url: str, body: dict, field_mask: str, key: str) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json", "X-Goog-Api-Key": key, "X-Goog-FieldMask": field_mask})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            try:
                return r.read().decode("utf-8", errors="replace")  # parsed in call(), after counting it
            except (OSError, http.client.HTTPException) as e:
                raise BilledApiError(f"the response was cut off: {e}".replace(key, "<key>"))
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8")).get("error", {})
            msg = f"{err.get('status', e.code)}: {err.get('message', '')}".strip()
        except (ValueError, AttributeError):
            msg = f"HTTP {e.code}"
        raise ApiError(msg.replace(key, "<key>"))
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
        raise ApiError(f"network error: {e}".replace(key, "<key>"))


def call(body: dict, mask: list[str], key: str) -> dict:
    tier = field_tier(mask)
    transport = TRANSPORT or http_transport
    try:
        resp = transport(SEARCH_URL, body, ",".join(mask), key)
    except BilledApiError:
        add_usage(tier)
        raise
    add_usage(tier)  # a 200 is billed whether or not its body parses
    if isinstance(resp, str):
        try:
            resp = json.loads(resp)
        except ValueError:
            raise ApiError("the response was not JSON (a proxy or captive portal in the way?)")
    return resp if isinstance(resp, dict) else {}


def lang_region(params: dict) -> dict:
    body = {"languageCode": params["language"]}
    if params.get("region"):
        body["regionCode"] = params["region"]
    return body


def resolve_anchor(text: str, params: dict, key: str) -> dict:
    body = {"textQuery": text, "pageSize": 1, **lang_region(params)}
    places = call(body, ANCHOR_MASK, key).get("places") or []
    if not places:
        raise ApiError(f"no place found for the anchor {text!r}; name a landmark, street or square and its town")
    p = places[0]
    loc = from_g(p.get("location"))
    if loc is None:
        raise ApiError(f"the anchor {text!r} came back without a location")
    vp = p.get("viewport") or {}
    low, high = from_g(vp.get("low")), from_g(vp.get("high"))
    area = {"low": low, "high": high} if low and high and low["lat"] <= high["lat"] and low["lng"] <= high["lng"] else None
    return {"name": (p.get("displayName") or {}).get("text", text), "address": p.get("formattedAddress", ""),
            "location": loc, "area": area, "types": p.get("types", [])}


def search_body(params: dict, area: dict, restrict: bool) -> dict:
    body = {"textQuery": params["query"], "pageSize": 20, **lang_region(params)}
    if params.get("type"):
        body["includedType"] = params["type"]
        if params["strict_type"]:
            body["strictTypeFiltering"] = True
    if restrict:
        body["locationRestriction"] = {"rectangle": {"low": g_latlng(area["low"]), "high": g_latlng(area["high"])}}
    else:  # fallback when the query isn't categorical: a bias circle around the area's middle
        mid = {"lat": (area["low"]["lat"] + area["high"]["lat"]) / 2,
               "lng": (area["low"]["lng"] + area["high"]["lng"]) / 2}
        body["locationBias"] = {"circle": {"center": g_latlng(mid),
                                           "radius": min(50000.0, max(area_size_km(area) * 500, 100.0))}}
    if params.get("min_rating"):
        body["minRating"] = math.floor(params["min_rating"] * 2) / 2  # the API rounds up; filter exactly here
    return body


def fetch_places(params: dict, area: dict, key: str) -> tuple[list[dict], int, str]:
    pages = math.ceil(params["max_results"] / 20)
    restrict, places, seen, requests = True, [], set(), 0
    body = search_body(params, area, restrict)
    token = None
    while requests < pages:
        b = dict(body, pageToken=token) if token else body
        try:
            resp = call(b, SEARCH_MASK, key)
        except ApiError as e:
            if restrict and requests == 0 and "INVALID_ARGUMENT" in str(e) and "location" in str(e).lower():
                restrict = False
                body = search_body(params, area, restrict)
                continue
            raise
        requests += 1
        for p in resp.get("places") or []:
            pid = p.get("id") or p.get("googleMapsUri") or json.dumps(p, sort_keys=True)
            if pid not in seen:
                seen.add(pid)
                places.append(p)
        token = resp.get("nextPageToken")
        if not token or len(places) >= params["max_results"]:
            break
    return places[:params["max_results"]], requests, "restriction" if restrict else "bias"


def from_api(p: dict) -> dict:
    price = p.get("priceLevel")
    price = price.replace("PRICE_LEVEL_", "").lower() if isinstance(price, str) else None
    if price not in PRICE_LEVELS:
        price = None
    return {"name": (p.get("displayName") or {}).get("text", "?"), "address": p.get("formattedAddress", ""),
            "location": from_g(p.get("location")), "location_approx": False,
            "maps_url": p.get("googleMapsUri", ""), "status": p.get("businessStatus"),
            "utc_offset": p.get("utcOffsetMinutes"), "rating": p.get("rating"),
            "reviews": p.get("userRatingCount", 0), "price": price, "hours": p.get("regularOpeningHours"),
            "open_now": (p.get("currentOpeningHours") or {}).get("openNow"),
            "open": None, "types": p.get("types", [])}


# ---------------------------------------------------------------- browser candidates

COORD_PLACE = re.compile(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)")
COORD_VIEW = re.compile(r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")


def browser_rating(c: dict):
    v = c.get("rating")
    if v in (None, ""):
        return None
    if isinstance(v, bool):
        raise ParamError(f"candidate {c['name']!r}: rating must be a number")
    try:
        r = float(v) if isinstance(v, (int, float)) else float(str(v).strip().rstrip("★*").strip().replace(",", "."))
    except ValueError:
        raise ParamError(f"candidate {c['name']!r}: rating {v!r} must be a number such as 4.6")
    if not 0 <= r <= 5:
        raise ParamError(f"candidate {c['name']!r}: rating {v!r} must be between 0 and 5")
    return r


def browser_count(c: dict):
    """Review counts as Google Maps shows them: 812, "1.234", "1,234", "1.2K", "1,2 mila", "(812)"."""
    v = c.get("reviews")
    if v in (None, ""):
        return None
    if isinstance(v, bool):
        raise ParamError(f"candidate {c['name']!r}: reviews must be a number")
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v.is_integer():
            return int(v)
        raise ParamError(f"candidate {c['name']!r}: reviews {v!r} is not a whole number; write counts with "
                         f"thousands separators as text, e.g. \"1.234\"")
    s = str(v).strip().lower().replace("\u00a0", " ").strip("() ")
    s = re.sub(r"\s*(reviews?|recension[ei]|ratings?|valutazion[ei])\)?$", "", s).strip("() ")
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(k|mila|m|mln)\.?", s)
    if m:
        mult = 1000 if m.group(2) in ("k", "mila") else 1_000_000
        return int(round(float(m.group(1).replace(",", ".")) * mult))
    digits = re.sub(r"[.,\s']", "", s)
    if digits.isdigit():
        return int(digits)
    raise ParamError(f"candidate {c['name']!r}: reviews {v!r} must be a number such as 812 or 1.2K")


def from_browser(c: dict) -> dict:
    if not isinstance(c, dict) or not c.get("name"):
        raise ParamError("every candidate needs at least a \"name\"")
    loc, approx = None, False
    if c.get("lat") is not None and c.get("lng") is not None:
        try:
            loc = {"lat": float(c["lat"]), "lng": float(c["lng"])}
        except (TypeError, ValueError):
            raise ParamError(f"candidate {c['name']!r}: lat/lng must be numbers")
    else:
        url = str(c.get("maps_url") or "")
        m = COORD_PLACE.search(url)
        if m:
            loc = {"lat": float(m.group(1)), "lng": float(m.group(2))}
        elif (m := COORD_VIEW.search(url)):
            loc, approx = {"lat": float(m.group(1)), "lng": float(m.group(2))}, True

    price_text = c.get("price")
    try:
        price = parse_price(price_text) if price_text not in (None, "") else None
    except ParamError:  # e.g. "€10–20" per person: kept as text, treated as unknown
        price = None
    status = c.get("status")
    is_open = c.get("open")
    if is_open is not None and not isinstance(is_open, bool):
        raise ParamError(f"candidate {c['name']!r}: open must be true, false or null")
    return {"name": str(c["name"]), "address": str(c.get("address") or ""), "location": loc,
            "location_approx": approx, "maps_url": str(c.get("maps_url") or ""),
            "status": status, "utc_offset": None, "rating": browser_rating(c),
            "reviews": browser_count(c), "price": price,
            "price_text": str(price_text) if price_text not in (None, "") and price is None else None,
            "hours": None, "open": is_open, "open_now": None, "types": []}


# ---------------------------------------------------------------- ranking

def rank(cands: list[dict], params: dict, area: dict | None) -> dict:
    rated = [c["rating"] for c in cands if isinstance(c.get("rating"), (int, float))]
    prior = sum(rated) / len(rated) if rated else 4.0
    when = None
    if params.get("open_at"):
        when = (params["open_at"]["day"], params["open_at"]["minute"])
    kept, dropped = [], {}

    def drop(reason, c):
        dropped.setdefault(reason, []).append(c["name"])

    for c in cands:
        flags = []
        st = str(c.get("status") or "").upper().strip()
        if st in CLOSED_STATUSES or any(w in st for w in ("PERMANENT", "TEMPORA", "DEFINITIV")):
            drop("closed down (permanently or temporarily)", c)
            continue
        rating = c.get("rating") if isinstance(c.get("rating"), (int, float)) else None
        if rating is None:
            if params.get("min_rating") is not None or params["min_reviews"]:
                drop("no rating", c)
                continue
            flags.append("no rating")
        elif params.get("min_rating") is not None and rating < params["min_rating"]:
            drop(f"rating below {params['min_rating']:g}", c)
            continue
        reviews = c.get("reviews")
        if reviews is None and rating is not None:
            flags.append("review count unknown")
        elif reviews is not None and reviews < params["min_reviews"]:
            drop(f"fewer than {params['min_reviews']} reviews", c)
            continue
        dist = None
        if area and c.get("location"):
            dist = distance_to_area_km(c["location"], area)
            if dist > params["radius_km"]:
                drop(f"farther than {params['radius_km']:g} km", c)
                continue
            if c.get("location_approx"):
                flags.append("distance approximate")
        else:
            flags.append("distance unknown")
        if params.get("price"):
            if c.get("price") is None:
                flags.append(f"price unknown ({c['price_text']})" if c.get("price_text") else "price unknown")
            elif c["price"] not in params["price"]:
                drop("price level not wanted", c)
                continue
        is_open = None
        if when or params.get("open_now"):
            if c.get("open") is not None:
                is_open = c["open"]
            elif params.get("open_now") and c.get("open_now") is not None:  # includes holiday hours
                is_open = bool(c["open_now"])
            elif c.get("hours") is not None:
                d, m = when if when else local_now(c.get("utc_offset"))
                is_open = open_at(c["hours"], d, m)
            if is_open is False:
                drop(f"closed at {fmt_when(*when)}" if when else "closed now", c)
                continue
            if is_open is None:
                flags.append("opening hours unknown")
        n = reviews or 0
        if rating is not None and reviews is not None and n < FEW_REVIEWS:
            flags.append("few reviews")
        if rating is None:
            n = 0  # an unrated place scores as the average
        adjusted = (n * (rating or 0) + PRIOR_WEIGHT * prior) / (n + PRIOR_WEIGHT)
        # quality: 3.5 stars or less scores 0, 5 stars scores 1. Distance: every place kept is inside the
        # radius, so being at its edge costs half the distance score, not all of it; unknown is the middle.
        quality = min(max((adjusted - 3.5) / 1.5, 0.0), 1.0)
        dscore = 0.75 if dist is None else 1.0 - 0.5 * min(dist / params["radius_km"], 1.0)
        score = 100 * (params["weights"]["quality"] * quality + params["weights"]["distance"] * dscore)
        kept.append({"name": c["name"], "address": c["address"], "rating": rating, "reviews": reviews,
                     "adjusted_rating": round(adjusted, 2),
                     "distance_km": None if dist is None else round(dist, 2),
                     "price": c.get("price"), "open": is_open, "score": round(score, 1),
                     "flags": flags, "maps_url": c["maps_url"]})
    kept.sort(key=lambda r: (-r["score"], -(r["reviews"] or 0), r["name"]))
    for i, r in enumerate(kept, 1):
        r["rank"] = i
    return {"results": kept[:params["top"]], "matched": len(kept),
            "dropped": {k: {"count": len(v), "examples": v[:25]} for k, v in dropped.items()},
            "prior_rating": round(prior, 2)}


def describe_filters(params: dict) -> dict:
    f = {"query": params["query"], "radius_km": params["radius_km"], "weights": params["weights"]}
    for k in ("type", "min_rating", "price"):
        if params.get(k) is not None:
            f[k] = params[k]
    if params["min_reviews"]:
        f["min_reviews"] = params["min_reviews"]
    if params.get("open_at"):
        f["open_at"] = fmt_when(params["open_at"]["day"], params["open_at"]["minute"])
    if params.get("open_now"):
        f["open_now"] = True
    return f


# ---------------------------------------------------------------- commands

def get_key() -> str | None:
    k = os.environ.get(KEY_ENV, "").strip()
    return k or None


def emit(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cap_ok(planned: dict, allow_paid: bool) -> bool:
    try:
        used = month_usage()
    except UsageError as e:
        if allow_paid:
            return True
        print(f"error: {e} Re-run with --allow-paid only if the user agrees.", file=sys.stderr)
        return False
    over = [f"{tier}: {used[tier]} used + up to {n} now > {FREE_PER_MONTH[tier]} free"
            for tier, n in planned.items() if n and used[tier] + n > FREE_PER_MONTH[tier]]
    if over and not allow_paid:
        why = (" The counter file was unreadable earlier, so the free requests are assumed used up; "
               "delete ~/.placefinder/usage.json to reset it if you know the real count is lower."
               if month_assumed() else "")
        print("error: this would go past the free monthly requests (" + "; ".join(over) +
              ")." + why + " Ask the user; re-run with --allow-paid only if they agree.", file=sys.stderr)
        return False
    return True


def cmd_search(args) -> int:
    params = load_params(args.params)
    pages = math.ceil(params["max_results"] / 20)
    anchor_calls = 0 if params.get("anchor_location") else 1
    if args.dry_run:
        area = point_area(params.get("anchor_location") or {"lat": 0.0, "lng": 0.0})
        emit({"dry_run": True, "params": describe_filters(params),
              "note": "nothing was sent; the search area below is a placeholder until the anchor is resolved"
                      if not params.get("anchor_location") else "nothing was sent",
              "planned_requests": {"pro (anchor)": anchor_calls, "enterprise (search), at most": pages},
              "search_body_example": search_body(params, expand_area(area, params["radius_km"]), True),
              "search_fields": ",".join(SEARCH_MASK), "usage": usage_report()})
        return 0
    key = get_key()
    if not key:
        print(f"error: no API key: set {KEY_ENV}, or use the browser fallback in SKILL.md", file=sys.stderr)
        return 3
    if not cap_ok({"pro": anchor_calls, "enterprise": pages}, args.allow_paid):
        return 4
    warnings = []
    if params.get("anchor_location"):
        loc = params["anchor_location"]
        anchor = {"name": params["anchor"] or "given coordinates", "address": "", "location": loc, "area": None,
                  "types": []}
    else:
        anchor = resolve_anchor(params["anchor"], params, key)
    area = anchor["area"] if params["anchor_area"] and anchor.get("area") else point_area(anchor["location"])
    size = area_size_km(area)
    town = {"locality", "postal_town", "administrative_area_level_3"} & set(anchor.get("types") or [])
    if size > LARGE_ANCHOR_KM and not town:
        warnings.append(f"the anchor is a large area ({size:.0f} km across); distances are measured to its "
                        f"edge. Name a more specific landmark if that's not what the user meant.")
    places, requests, mode = fetch_places(params, expand_area(area, params["radius_km"]), key)
    if mode == "bias":
        warnings.append("Google refused a hard area limit for this query, so results were only biased "
                        "toward the area; distance filtering still applies.")
    if len(places) >= 60:
        warnings.append("Google returns at most 60 places per search; narrow the radius or add a type "
                        "if good places may be missing.")
    ranked = rank([from_api(p) for p in places], params, area)
    emit({"anchor": {"name": anchor["name"], "address": anchor["address"], "location": anchor["location"],
                     "measured_from": "area" if area["low"] != area["high"] else "point",
                     "area_km_across": round(size, 2)},
          "filters": describe_filters(params), "source": "google_places_api",
          "candidates": len(places), "search_requests": requests, **ranked,
          "warnings": warnings, "usage": usage_report()})
    return 0


def cmd_anchor(args) -> int:
    key = get_key()
    if not key:
        print(f"error: no API key: set {KEY_ENV}", file=sys.stderr)
        return 3
    if not cap_ok({"pro": 1}, args.allow_paid):
        return 4
    params = {"language": args.language, "region": args.region.upper() if args.region else None}
    a = resolve_anchor(args.text, params, key)
    a["area_km_across"] = round(area_size_km(a["area"]), 2) if a["area"] else 0
    emit({**a, "usage": usage_report()})
    return 0


def cmd_rank(args) -> int:
    params = load_params(args.params)
    try:
        raw = json.loads(read_text(args.candidates, "candidates file"))
    except json.JSONDecodeError as e:
        raise ParamError(f"the candidates file is not valid JSON: {e}")
    if isinstance(raw, dict):
        raw = raw.get("candidates", [])
    if not isinstance(raw, list):
        raise ParamError("candidates must be a JSON list of places")
    cands = [from_browser(c) for c in raw]
    loc = params.get("anchor_location")
    area = point_area(loc) if loc else None
    if loc and params.get("anchor_extra_km"):
        area = expand_area(area, params["anchor_extra_km"])
    warnings = ["approximate: collected from the Google Maps page in a browser, not the API"]
    if not loc:
        warnings.append("no anchor_location given, so distances are unknown and not used in the score")
    ranked = rank(cands, params, area)
    emit({"anchor": {"name": params["anchor"], "location": loc}, "filters": describe_filters(params),
          "source": "browser", "candidates": len(cands), **ranked, "warnings": warnings})
    return 0


def cmd_usage(args) -> int:
    emit(usage_report())
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="search with the Places API and rank")
    s.add_argument("params")
    s.add_argument("--dry-run", action="store_true", help="show the planned requests, call nothing")
    s.add_argument("--allow-paid", action="store_true", help="go past the free monthly requests")
    a = sub.add_parser("anchor", help="check what an anchor resolves to (one cheap request)")
    a.add_argument("text")
    a.add_argument("--language", default="en")
    a.add_argument("--region")
    a.add_argument("--allow-paid", action="store_true", help="go past the free monthly requests")
    r = sub.add_parser("rank", help="rank places collected in the browser (no network)")
    r.add_argument("params")
    r.add_argument("--candidates", required=True)
    sub.add_parser("usage", help="requests counted this month on this computer")
    args = ap.parse_args(argv)
    try:
        return {"search": cmd_search, "anchor": cmd_anchor, "rank": cmd_rank, "usage": cmd_usage}[args.cmd](args)
    except ParamError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except ApiError as e:
        print(f"error: Places API: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
