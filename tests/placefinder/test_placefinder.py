"""Tests for skill/placefinder: python tests/placefinder/test_placefinder.py

Offline only: the Places API is replaced by a fake transport and every response is made up, so no key
is needed and nothing is billed. The usage counter is pointed at a temp folder.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "skill" / "placefinder" / "scripts"))
import placefinder as pf  # noqa: E402

FAKE_KEY = "test-key-not-real-123"
ANCHOR = {"lat": 45.6000, "lng": 9.2700}
KM_LAT = 1 / 111.2  # degrees of latitude per km, close enough for tests


def north(km, base=ANCHOR):
    return {"latitude": base["lat"] + km * KM_LAT, "longitude": base["lng"]}


def place(pid, name, rating=4.5, reviews=100, km=0.5, price=None, hours=None, status="OPERATIONAL"):
    p = {"id": pid, "displayName": {"text": name}, "formattedAddress": f"{name} street, Testtown",
         "location": north(km), "googleMapsUri": f"https://maps.google.com/?cid={pid}",
         "businessStatus": status, "types": ["barber_shop"]}
    if rating is not None:
        p["rating"] = rating
    if reviews is not None:
        p["userRatingCount"] = reviews
    if price:
        p["priceLevel"] = "PRICE_LEVEL_" + price.upper()
    if hours is not None:
        p["regularOpeningHours"] = hours
    return p


def period(od, oh, cd, ch, om=0, cm=0):
    return {"open": {"day": od, "hour": oh, "minute": om}, "close": {"day": cd, "hour": ch, "minute": cm}}


def weekdays(oh=9, ch=19, days=range(1, 7)):
    return {"periods": [period(d, oh, d, ch) for d in days]}


ANCHOR_RESPONSE = {"places": [{"displayName": {"text": "Testpark"}, "formattedAddress": "Testpark, Testtown",
                               "location": {"latitude": ANCHOR["lat"], "longitude": ANCHOR["lng"]},
                               "viewport": {"low": {"latitude": 45.599, "longitude": 9.269},
                                            "high": {"latitude": 45.601, "longitude": 9.271}},
                               "types": ["park"]}]}


class Fake:
    """Answers the anchor request, then search pages in order; records every call."""

    def __init__(self, pages, anchor=ANCHOR_RESPONSE, errors=()):
        self.pages, self.anchor, self.errors, self.calls = list(pages), anchor, list(errors), []

    def __call__(self, url, body, mask, key):
        self.calls.append({"url": url, "body": json.loads(json.dumps(body)), "mask": mask, "key": key})
        if self.errors:
            raise self.errors.pop(0)
        if body.get("pageSize") == 1:
            return self.anchor
        return self.pages.pop(0) if self.pages else {}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old_env = {k: os.environ.get(k) for k in ("PLACEFINDER_HOME", pf.KEY_ENV)}
        os.environ["PLACEFINDER_HOME"] = str(self.tmp / "home")
        os.environ[pf.KEY_ENV] = FAKE_KEY

    def tearDown(self):
        pf.TRANSPORT = None
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *argv, fake=None):
        pf.TRANSPORT = fake
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pf.main(list(argv))
        self.assertNotIn(FAKE_KEY, out.getvalue() + err.getvalue(), "the API key was printed")
        return code, out.getvalue(), err.getvalue()

    def search(self, params, fake, *extra):
        code, out, err = self.run_cli("search", json.dumps(params), *extra, fake=fake)
        self.assertEqual(code, 0, err)
        return json.loads(out)


BASIC = {"query": "barber", "type": "barber_shop", "anchor": "Testpark, Testtown"}


class Geometry(unittest.TestCase):
    def test_haversine_one_degree_latitude(self):
        self.assertAlmostEqual(pf.haversine_km({"lat": 45, "lng": 9}, {"lat": 46, "lng": 9}), 111.2, delta=0.3)

    def test_distance_to_area_is_zero_inside_and_to_edge_outside(self):
        area = {"low": {"lat": 45.0, "lng": 9.0}, "high": {"lat": 45.1, "lng": 9.1}}
        self.assertEqual(pf.distance_to_area_km({"lat": 45.05, "lng": 9.05}, area), 0)
        self.assertAlmostEqual(pf.distance_to_area_km({"lat": 45.11, "lng": 9.05}, area), 1.11, delta=0.02)

    def test_expand_area_by_radius(self):
        area = pf.expand_area(pf.point_area(ANCHOR), 1.0)
        self.assertAlmostEqual(pf.haversine_km(area["low"], {"lat": ANCHOR["lat"], "lng": area["low"]["lng"]}),
                               1.0, delta=0.01)
        self.assertAlmostEqual(area["high"]["lat"] - ANCHOR["lat"], 1 / 111.32, places=6)


class Hours(unittest.TestCase):
    SAT, SUN, FRI, MON = 6, 0, 5, 1

    def test_normal_day(self):
        h = weekdays()
        self.assertTrue(pf.open_at(h, self.SAT, 10 * 60))
        self.assertFalse(pf.open_at(h, self.SAT, 20 * 60))
        self.assertFalse(pf.open_at(h, self.SUN, 10 * 60))  # closed day: no period at all

    def test_closing_time_is_exclusive(self):
        self.assertFalse(pf.open_at(weekdays(), self.MON, 19 * 60))

    def test_closing_after_midnight(self):
        h = {"periods": [period(self.FRI, 22, self.SAT, 2)]}
        self.assertTrue(pf.open_at(h, self.SAT, 60))
        self.assertTrue(pf.open_at(h, self.FRI, 23 * 60))
        self.assertFalse(pf.open_at(h, self.SAT, 3 * 60))

    def test_saturday_night_into_sunday_wraps_the_week(self):
        h = {"periods": [period(self.SAT, 21, self.SUN, 1)]}
        self.assertTrue(pf.open_at(h, self.SUN, 30))
        self.assertTrue(pf.open_at(h, self.SAT, 22 * 60))
        self.assertFalse(pf.open_at(h, self.SUN, 2 * 60))

    def test_open_around_the_clock(self):
        h = {"periods": [{"open": {"day": 0, "hour": 0, "minute": 0}}]}
        self.assertTrue(pf.open_at(h, self.MON, 3 * 60))

    def test_lunch_break(self):
        h = {"periods": [period(self.SAT, 9, self.SAT, 12, cm=30), period(self.SAT, 15, self.SAT, 19)]}
        self.assertFalse(pf.open_at(h, self.SAT, 13 * 60))
        self.assertTrue(pf.open_at(h, self.SAT, 12 * 60 + 15))

    def test_unknown(self):
        self.assertIsNone(pf.open_at(None, 1, 600))
        self.assertIsNone(pf.open_at({"weekdayDescriptions": ["Monday: 9-19"]}, 1, 600))


class Params(unittest.TestCase):
    def test_italian_day_and_time_formats(self):
        p = pf.normalize_params({**BASIC, "open_at": {"day": "Sabato", "time": "9.30"}})
        self.assertEqual(p["open_at"], {"day": 6, "minute": 570})

    def test_prices(self):
        p = pf.normalize_params({**BASIC, "price": ["€", "cheap", "PRICE_LEVEL_MODERATE", "€€"]})
        self.assertEqual(p["price"], ["inexpensive", "moderate"])
        with self.assertRaises(pf.ParamError):
            pf.normalize_params({**BASIC, "price": "€€€€€"})

    def test_weights_are_normalised(self):
        p = pf.normalize_params({**BASIC, "weights": {"quality": 3, "distance": 1, "price": 0}})
        self.assertEqual(p["weights"], {"quality": 0.75, "distance": 0.25, "price": 0.0})
        p = pf.normalize_params({**BASIC, "weights": {"quality": 0.7, "distance": 0.2}})  # price keeps 0.1
        self.assertAlmostEqual(p["weights"]["price"], 0.1)

    def test_defaults(self):
        p = pf.normalize_params(BASIC)
        self.assertEqual((p["radius_km"], p["weights"]["quality"], p["max_results"], p["top"]), (1.5, 0.6, 60, 10))

    def test_errors_name_the_parameter(self):
        for bad, word in [({"anchor": "x"}, "query"), ({"query": "x"}, "anchor"),
                          ({**BASIC, "radius_km": 99}, "radius_km"),
                          ({**BASIC, "open_at": {"day": "someday", "time": "10"}}, "day"),
                          ({**BASIC, "open_at": {"day": "mon", "time": "25:00"}}, "time"),
                          ({**BASIC, "open_at": {"day": "mon", "time": "10"}, "open_now": True}, "open_now")]:
            with self.assertRaises(pf.ParamError) as cm:
                pf.normalize_params(bad)
            self.assertIn(word, str(cm.exception))


class Masks(unittest.TestCase):
    def test_search_is_enterprise_anchor_is_pro(self):
        self.assertEqual(pf.field_tier(pf.SEARCH_MASK), "enterprise")
        self.assertEqual(pf.field_tier(pf.ANCHOR_MASK), "pro")

    def test_atmosphere_fields_are_refused(self):
        for f in ("places.reviews", "places.outdoorSeating", "places.goodForChildren"):
            with self.assertRaises(ValueError):
                pf.field_tier(pf.SEARCH_MASK + [f])


class Ranking(unittest.TestCase):
    def params(self, **kw):
        return pf.normalize_params({**BASIC, **kw})

    def test_many_reviews_beat_a_perfect_score_from_few(self):
        cands = [pf.from_api(place("a", "Tiny", 5.0, 3, km=0.5)), pf.from_api(place("b", "Big", 4.7, 800, km=0.5)),
                 pf.from_api(place("c", "Mid", 4.2, 200, km=0.5))]
        out = pf.rank(cands, self.params(), pf.point_area(ANCHOR))
        self.assertEqual([r["name"] for r in out["results"]][:2], ["Big", "Tiny"])
        self.assertIn("few reviews", out["results"][1]["flags"])

    def test_distance_weight_flips_the_order(self):
        cands = [pf.from_api(place("a", "Far", 4.8, 500, km=1.4)), pf.from_api(place("b", "Near", 4.4, 500, km=0.1))]
        area = pf.point_area(ANCHOR)
        self.assertEqual(pf.rank(cands, self.params(), area)["results"][0]["name"], "Far")
        closest = self.params(weights={"quality": 0.3, "distance": 0.7})
        self.assertEqual(pf.rank(cands, closest, area)["results"][0]["name"], "Near")

    def test_filters_and_reasons(self):
        sat10 = {"day": "saturday", "time": "10:00"}
        cands = [pf.from_api(x) for x in [
            place("1", "Good", 4.6, 300, km=0.3, price="inexpensive", hours=weekdays()),
            place("2", "NoPrice", 4.6, 300, km=0.3, hours=weekdays()),
            place("3", "NoHours", 4.6, 300, km=0.3, price="inexpensive"),
            place("4", "Pricey", 4.9, 300, km=0.3, price="expensive", hours=weekdays()),
            place("5", "Far", 4.9, 300, km=3.0, price="inexpensive", hours=weekdays()),
            place("6", "Low", 4.1, 300, km=0.3, price="inexpensive", hours=weekdays()),
            place("7", "ClosedSat", 4.9, 300, km=0.3, price="inexpensive", hours=weekdays(days=range(1, 6))),
            place("8", "Unrated", None, None, km=0.3),
            place("9", "Shut", 4.9, 300, km=0.3, status="CLOSED_PERMANENTLY"),
            place("10", "Unknown", 4.9, 4, km=0.3, price="inexpensive", hours=weekdays()),
        ]]
        out = pf.rank(cands, self.params(min_rating=4.3, min_reviews=5, price=["cheap"], open_at=sat10),
                      pf.point_area(ANCHOR))
        names = {r["name"]: r for r in out["results"]}
        self.assertEqual(set(names), {"Good", "NoPrice", "NoHours"})
        self.assertIn("price unknown", names["NoPrice"]["flags"])
        self.assertIn("opening hours unknown", names["NoHours"]["flags"])
        self.assertIsNone(names["NoHours"]["open"])
        self.assertTrue(names["Good"]["open"])
        d = {k: v["count"] for k, v in out["dropped"].items()}
        self.assertEqual(d, {"price level not wanted": 1, "farther than 1.5 km": 1, "rating below 4.3": 1,
                             "closed at Saturday 10:00": 1, "no rating": 1,
                             "closed down (permanently or temporarily)": 1, "fewer than 5 reviews": 1})


class SearchFlow(Base):
    def test_full_search_pages_body_and_usage(self):
        pages = [{"places": [place(f"p{i}", f"Shop {i}", 4.0 + i / 50, 50 + i) for i in range(20)],
                  "nextPageToken": "T1"},
                 {"places": [place(f"q{i}", f"Shop q{i}", 4.3, 80) for i in range(20)], "nextPageToken": "T2"},
                 {"places": [place("r1", "Last", 4.9, 900)], "nextPageToken": "T3"}]
        fake = Fake(pages)
        out = self.search({**BASIC, "min_rating": 4.3, "language": "it", "region": "IT"}, fake)
        self.assertEqual(len(fake.calls), 4)  # anchor + 3 pages, and no fourth page past 60 results
        anchor_call, first, second, third = fake.calls
        self.assertEqual(anchor_call["body"]["textQuery"], "Testpark, Testtown")
        self.assertNotIn("places.rating", anchor_call["mask"])
        self.assertNotIn(" ", first["mask"])
        self.assertEqual(first["key"], FAKE_KEY)
        self.assertEqual(first["body"]["minRating"], 4.0)  # 4.3 floored to the API's 0.5 steps
        self.assertEqual(first["body"]["includedType"], "barber_shop")
        self.assertIn("locationRestriction", first["body"])
        self.assertNotIn("Testpark", first["body"]["textQuery"])
        self.assertNotIn("pageToken", first["body"])
        for later, token in ((second, "T1"), (third, "T2")):
            rest = dict(later["body"])
            self.assertEqual(rest.pop("pageToken"), token)
            self.assertEqual(rest, first["body"])  # every other parameter identical
        self.assertEqual(out["candidates"], 41)
        self.assertEqual(out["results"][0]["name"], "Last")
        self.assertTrue(all(r["rating"] >= 4.3 for r in out["results"]))
        self.assertEqual(out["anchor"]["measured_from"], "area")
        self.assertEqual((out["usage"]["pro"]["requests"], out["usage"]["enterprise"]["requests"]), (1, 3))

    def test_duplicates_across_pages_are_merged(self):
        fake = Fake([{"places": [place("a", "A")], "nextPageToken": "T"}, {"places": [place("a", "A")]}])
        self.assertEqual(self.search(BASIC, fake)["candidates"], 1)

    def test_falls_back_to_bias_when_restriction_is_refused(self):
        fake = Fake([{"places": [place("a", "A")]}])
        calls = {"n": 0}

        def transport(url, body, mask, key):
            if body.get("pageSize") != 1 and "locationRestriction" in body:
                calls["n"] += 1
                raise pf.ApiError("INVALID_ARGUMENT: locationRestriction is not supported for this query")
            return fake(url, body, mask, key)

        out = self.search(BASIC, transport)
        self.assertEqual(calls["n"], 1)
        self.assertIn("locationBias", fake.calls[-1]["body"])
        self.assertTrue(any("biased" in w for w in out["warnings"]))
        self.assertEqual(out["usage"]["enterprise"]["requests"], 1)  # the refused call isn't counted

    def test_large_anchor_warns(self):
        big = json.loads(json.dumps(ANCHOR_RESPONSE))
        big["places"][0]["viewport"] = {"low": {"latitude": 45.4, "longitude": 9.0},
                                        "high": {"latitude": 45.7, "longitude": 9.4}}
        out = self.search(BASIC, Fake([{"places": []}], anchor=big))
        self.assertTrue(any("large area" in w for w in out["warnings"]))

    def test_anchor_not_found(self):
        code, _, err = self.run_cli("search", json.dumps(BASIC), fake=Fake([], anchor={}))
        self.assertEqual(code, 5)
        self.assertIn("anchor", err)

    def test_anchor_location_skips_the_anchor_request(self):
        fake = Fake([{"places": [place("a", "A")]}])
        params = {"query": "barber", "anchor_location": ANCHOR}
        out = self.search(params, fake)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(out["anchor"]["measured_from"], "point")

    def test_no_key(self):
        os.environ[pf.KEY_ENV] = ""
        fake = Fake([])
        code, _, err = self.run_cli("search", json.dumps(BASIC), fake=fake)
        self.assertEqual(code, 3)
        self.assertIn("browser fallback", err)
        self.assertEqual(fake.calls, [])

    def test_dry_run_sends_nothing(self):
        fake = Fake([])
        code, out, _ = self.run_cli("search", json.dumps(BASIC), "--dry-run", fake=fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls, [])
        self.assertEqual(json.loads(out)["planned_requests"]["enterprise (search), at most"], 3)

    def test_free_cap_stops_unless_allowed(self):
        pf.add_usage("enterprise", 998)
        code, _, err = self.run_cli("search", json.dumps(BASIC), fake=Fake([{"places": []}]))
        self.assertEqual(code, 4)
        self.assertIn("--allow-paid", err)
        out = self.search(BASIC, Fake([{"places": []}]), "--allow-paid")
        self.assertIn("warning", out["usage"])

    def test_api_error_is_reported_without_the_key(self):
        def transport(url, body, mask, key):
            raise pf.ApiError("PERMISSION_DENIED: API key not valid")
        code, _, err = self.run_cli("search", json.dumps(BASIC), fake=transport)
        self.assertEqual(code, 5)
        self.assertIn("PERMISSION_DENIED", err)

    def test_bad_params_exit_2(self):
        code, _, err = self.run_cli("search", '{"query": "x"}', fake=Fake([]))
        self.assertEqual(code, 2)
        self.assertIn("anchor", err)

    def test_params_from_file(self):
        f = self.tmp / "p.json"
        f.write_text(json.dumps(BASIC), encoding="utf-8")
        code, out, err = self.run_cli("search", str(f), fake=Fake([{"places": [place("a", "A")]}]))
        self.assertEqual(code, 0, err)


class BrowserRank(Base):
    def rank_cli(self, params, cands):
        f = self.tmp / "c.json"
        f.write_text(json.dumps(cands), encoding="utf-8")
        code, out, err = self.run_cli("rank", json.dumps(params), "--candidates", str(f))
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_coordinates_from_maps_links_and_open_flags(self):
        near = "https://www.google.com/maps/place/A/data=!4m7!3m6!1s0x0:0x1!8m2!3d45.6010!4d9.2700!16s"
        far = "https://www.google.com/maps/place/B/@45.6500,9.2700,17z"
        params = {**BASIC, "anchor_location": ANCHOR, "open_at": {"day": "sabato", "time": "10:00"}}
        out = self.rank_cli(params, [
            {"name": "A", "rating": "4,6", "reviews": "1.234", "price": "€", "maps_url": near, "open": True},
            {"name": "B", "rating": 4.9, "reviews": 50, "maps_url": far, "open": True},
            {"name": "C", "rating": 4.9, "reviews": 50, "open": False},
            {"name": "D", "rating": 4.5, "reviews": 40, "open": None}])
        names = [r["name"] for r in out["results"]]
        self.assertEqual(names[0], "A")
        self.assertNotIn("B", names)  # 5.5 km away, from the @ coordinates
        self.assertNotIn("C", names)
        a = out["results"][0]
        self.assertEqual((a["rating"], a["reviews"]), (4.6, 1234))
        self.assertAlmostEqual(a["distance_km"], 0.11, delta=0.01)
        d = {r["name"]: r for r in out["results"]}["D"]
        self.assertIn("distance unknown", d["flags"])
        self.assertIn("opening hours unknown", d["flags"])
        self.assertEqual(out["source"], "browser")
        self.assertTrue(any("approximate" in w for w in out["warnings"]))

    def test_without_anchor_location_distances_are_unknown(self):
        out = self.rank_cli(BASIC, [{"name": "A", "rating": 4.5, "reviews": 10}])
        self.assertIsNone(out["results"][0]["distance_km"])
        self.assertTrue(any("distances are unknown" in w for w in out["warnings"]))

    def test_bad_candidate(self):
        f = self.tmp / "c.json"
        f.write_text(json.dumps([{"rating": 4}]), encoding="utf-8")
        code, _, err = self.run_cli("rank", json.dumps(BASIC), "--candidates", str(f))
        self.assertEqual(code, 2)
        self.assertIn("name", err)


class ReviewFixes(Base):
    """Cases found in review: each one failed before its fix."""

    def test_saturday_midnight_wraps_to_sunday_and_bad_24(self):
        h = {"periods": [period(0, 0, 0, 2)]}
        self.assertTrue(pf.open_at(h, 6, pf.parse_time("24:00")))
        with self.assertRaises(pf.ParamError):
            pf.parse_time("24:30")

    def test_closing_exactly_at_midnight(self):
        h = {"periods": [period(6, 18, 0, 0)]}
        self.assertTrue(pf.open_at(h, 6, 23 * 60 + 59))
        self.assertFalse(pf.open_at(h, 0, 0))

    def test_open_on_a_day_without_a_time(self):
        p = pf.normalize_params({**BASIC, "open_at": {"day": "domenica"}})
        self.assertEqual(p["open_at"], {"day": 0, "minute": None})
        self.assertTrue(pf.open_at({"periods": [period(0, 17, 0, 19)]}, 0, None))
        self.assertFalse(pf.open_at(weekdays(), 0, None))

    def test_open_now_uses_current_hours_flag(self):
        cands = [pf.from_api({**place("a", "Holiday", km=0.1, hours=weekdays(0, 24, range(7))),
                              "currentOpeningHours": {"openNow": False}}),
                 pf.from_api({**place("b", "Open", km=0.1), "currentOpeningHours": {"openNow": True}})]
        out = pf.rank(cands, pf.normalize_params({**BASIC, "open_now": True}), pf.point_area(ANCHOR))
        self.assertEqual([r["name"] for r in out["results"]], ["Open"])

    def test_open_now_from_periods_uses_the_place_utc_offset(self):
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=600)
        g_day = (now.weekday() + 1) % 7
        start = now.hour * 60 + now.minute - 30
        if start < 0 or start + 60 >= 1440:
            self.skipTest("too close to midnight at UTC+10 for this check")
        h = {"periods": [{"open": {"day": g_day, "hour": start // 60, "minute": start % 60},
                          "close": {"day": g_day, "hour": (start + 60) // 60, "minute": (start + 60) % 60}}]}
        c = pf.from_api({**place("a", "Far east", km=0.1, hours=h), "utcOffsetMinutes": 600})
        out = pf.rank([c], pf.normalize_params({**BASIC, "open_now": True}), pf.point_area(ANCHOR))
        self.assertEqual(out["matched"], 1)

    def test_unrated_kept_and_flagged_unless_a_rating_filter_is_set(self):
        cands = [pf.from_api(place("a", "New", None, None, km=0.0)), pf.from_api(place("b", "Old", 4.5, 300))]
        out = pf.rank(cands, pf.normalize_params(BASIC), pf.point_area(ANCHOR))
        new = {r["name"]: r for r in out["results"]}["New"]
        self.assertIn("no rating", new["flags"])
        out = pf.rank(cands, pf.normalize_params({**BASIC, "min_rating": 4}), pf.point_area(ANCHOR))
        self.assertEqual(out["dropped"]["no rating"]["count"], 1)

    def test_browser_numbers_prices_and_status(self):
        cases = [(812.0, 812), ("1.234", 1234), ("1,234", 1234), ("1.2K", 1200), ("1,2 mila", 1200), ("(56)", 56)]
        for raw, want in cases:
            self.assertEqual(pf.browser_count({"name": "x", "reviews": raw}), want, raw)
        c = pf.from_browser({"name": "R", "rating": 4.5, "reviews": 30, "price": "€10–20"})
        self.assertIsNone(c["price"])
        out = pf.rank([c, pf.from_browser({"name": "Shut", "rating": 5, "reviews": 99, "status": "Chiuso definitivamente"}),
                       pf.from_browser({"name": "NoCount", "rating": 4.8})],
                      pf.normalize_params({**BASIC, "price": "cheap", "min_reviews": 20}), None)
        names = {r["name"]: r for r in out["results"]}
        self.assertIn("price unknown (€10–20)", names["R"]["flags"])
        self.assertIn("review count unknown", names["NoCount"]["flags"])
        self.assertNotIn("Shut", names)

    def test_browser_round2_inputs(self):
        for status in ("Closed · Opens 9 AM", "Chiuso ⋅ Apre alle 9", "Open", "Chiuso", "closed"):
            c = pf.from_browser({"name": "x", "rating": 4.5, "reviews": 30, "status": status})
            self.assertEqual(pf.rank([c], pf.normalize_params(BASIC), None)["matched"], 1, status)
        for status in ("Permanently closed", "Temporarily closed", "Chiuso definitivamente",
                       "Chiuso temporaneamente"):
            c = pf.from_browser({"name": "x", "rating": 4.5, "reviews": 30, "status": status})
            self.assertEqual(pf.rank([c], pf.normalize_params(BASIC), None)["matched"], 0, status)
        self.assertEqual(pf.browser_count({"name": "x", "reviews": "812 reviews"}), 812)
        self.assertEqual(pf.browser_count({"name": "x", "reviews": "1.234 recensioni"}), 1234)
        self.assertEqual(pf.browser_rating({"name": "x", "rating": "4,6★"}), 4.6)
        for bad in ({"reviews": 1.234}, {"rating": 46}):
            with self.assertRaises(pf.ParamError):
                pf.from_browser({"name": "x", **bad})
        with self.assertRaises(pf.ParamError):
            pf.normalize_params({**BASIC, "open_at": {"day": None, "time": None}})

    def test_town_anchor_gets_no_large_area_warning(self):
        town = json.loads(json.dumps(ANCHOR_RESPONSE))
        town["places"][0]["viewport"] = {"low": {"latitude": 45.5, "longitude": 9.1},
                                         "high": {"latitude": 45.6, "longitude": 9.3}}
        town["places"][0]["types"] = ["locality", "political"]
        out = self.search(BASIC, Fake([{"places": []}], anchor=town))
        self.assertFalse(any("large area" in w for w in out["warnings"]))

    def test_browser_anchor_extra_km_measures_from_near_the_edge(self):
        f = self.tmp / "c.json"
        f.write_text(json.dumps([{"name": "Edge", "rating": 4.5, "reviews": 50, "lat": ANCHOR["lat"] + 2.0 * KM_LAT,
                                  "lng": ANCHOR["lng"]}]), encoding="utf-8")
        base = {**BASIC, "anchor_location": ANCHOR}
        _, out, _ = self.run_cli("rank", json.dumps(base), "--candidates", str(f))
        self.assertEqual(json.loads(out)["matched"], 0)
        _, out, _ = self.run_cli("rank", json.dumps({**base, "anchor_extra_km": 1.0}), "--candidates", str(f))
        self.assertEqual(json.loads(out)["matched"], 1)

    def test_utf16_params_file_and_stdin_bytes(self):
        f = self.tmp / "p16.json"
        f.write_bytes(json.dumps({**BASIC, "price": "€"}, ensure_ascii=False).encode("utf-16"))
        code, out, err = self.run_cli("search", str(f), "--dry-run")
        self.assertEqual(code, 0, err)

        class FakeStdin:
            buffer = io.BytesIO(json.dumps({**BASIC, "price": "€"}, ensure_ascii=False).encode("utf-8"))
        old, sys.stdin = sys.stdin, FakeStdin()
        try:
            code, out, err = self.run_cli("search", "-", "--dry-run")
        finally:
            sys.stdin = old
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["params"]["price"], ["inexpensive"])

    def test_corrupt_usage_file_fails_closed(self):
        folder = Path(os.environ["PLACEFINDER_HOME"])
        folder.mkdir(parents=True)
        (folder / "usage.json").write_text('{"2026-12": {"enterprise": 999', encoding="utf-8")
        fake = Fake([{"places": []}])
        code, _, err = self.run_cli("search", json.dumps(BASIC), fake=fake)
        self.assertEqual(code, 4)
        self.assertIn("can't be read", err)
        self.assertEqual(fake.calls, [])
        out = self.search(BASIC, Fake([{"places": []}]), "--allow-paid")
        self.assertTrue(list(folder.glob("usage.broken-*.json")))
        self.assertIn("assumed used up", out["usage"]["warning"])
        code, _, _ = self.run_cli("search", json.dumps(BASIC), fake=Fake([{"places": []}]))
        self.assertEqual(code, 4)  # one paid search doesn't switch the cap off for the month

    def test_anchor_command_respects_the_cap(self):
        pf.add_usage("pro", 5000)
        code, _, err = self.run_cli("anchor", "Testpark", fake=Fake([]))
        self.assertEqual(code, 4)

    def test_unparsable_200_is_counted_and_reported(self):
        def transport(url, body, mask, key):
            return "<html>captive portal</html>"
        code, _, err = self.run_cli("search", json.dumps(BASIC), fake=transport)
        self.assertEqual(code, 5)
        self.assertIn("not JSON", err)
        self.assertEqual(pf.month_usage()["pro"], 1)

    def test_real_http_transport_redacts_the_key(self):
        import urllib.error
        import urllib.request
        captured = {}

        def fake_urlopen(req, timeout):
            captured["headers"] = dict(req.header_items())
            captured["url"] = req.full_url
            body = json.dumps({"error": {"status": "PERMISSION_DENIED", "message": f"key {FAKE_KEY} invalid"}})
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(body.encode()))
        old = urllib.request.urlopen
        urllib.request.urlopen = fake_urlopen
        try:
            code, _, err = self.run_cli("search", json.dumps(BASIC))  # TRANSPORT None: the real one
        finally:
            urllib.request.urlopen = old
        self.assertEqual(code, 5)
        self.assertIn("<key>", err)
        self.assertEqual(captured["headers"].get("X-goog-api-key"), FAKE_KEY)
        self.assertNotIn(FAKE_KEY, captured["url"])


# ---------------------------------------------------------------- price weight and fuel mode

import datetime as _dt  # noqa: E402

TODAY = _dt.date.today()


def ago(days):
    return (TODAY - _dt.timedelta(days=days)).strftime("%d/%m/%Y 08:30:00")


def at(km):
    g = north(km)
    return g["latitude"], g["longitude"]


# Invented stations around ANCHOR: (id, brand, km north, [(fuel, price, self, days ago)])
STATIONS = [
    ("101", "Brand A", 0.5, [("Benzina", "1.850", "1", 1), ("Benzina", "2.000", "0", 1), ("Gasolio", "2.100", "1", 1)]),
    ("102", "Brand B", 1.0, [("Benzina", "1.800", "1", 10)]),          # cheapest, but stale
    ("103", "Brand C", 0.3, [("Benzina", "1.900", "0", 0)]),           # full service only
    ("104", "Brand D", 5.0, [("Benzina", "1.700", "1", 0)]),           # outside the radius
    ("105", "Brand E", None, [("Benzina", "1.600", "1", 0)]),          # no coordinates
    ("106", "Brand F", 1.2, [("Benzina", "1.820", "1", 0), ("GPL", "0.750", "0", 0)]),
]


def fuel_files(sep="|", stations=STATIONS, header=True):
    st = ["Estrazione del " + TODAY.isoformat()]
    if header:
        st.append(sep.join(["idImpianto", "Gestore", "Bandiera", "Tipo Impianto", "Nome Impianto", "Indirizzo",
                            "Comune", "Provincia", "Latitudine", "Longitudine"]))
    pr = ["Estrazione del " + TODAY.isoformat(), sep.join(["idImpianto", "descCarburante", "prezzo", "isSelf", "dtComu"])]
    for sid, brand, km, prices in stations:
        lat, lng = at(km) if km is not None else (0.0, 0.0)
        st.append(sep.join([sid, "Gestore srl", brand, "Stradale", f"Impianto {sid}", f"Via Prova {sid}",
                            "TESTTOWN", "TT", str(lat), str(lng)]))
        for fuel, price, is_self, days in prices:
            pr.append(sep.join([sid, fuel, price, is_self, ago(days)]))
    return {pf.FUEL_STATIONS_URL: "\n".join(st).encode("utf-8"), pf.FUEL_PRICES_URL: "\n".join(pr).encode("utf-8")}


class FakeFuel:
    def __init__(self, files):
        self.files, self.calls = files, []

    def __call__(self, url):
        self.calls.append(url)
        return self.files[url]


def gas_place(pid, name, km, rating=4.5, reviews=200, types=("gas_station",)):
    p = place(pid, name, rating=rating, reviews=reviews, km=km)
    p["types"] = list(types)
    return p


FUEL = {"fuel": "benzina", "anchor": "Testpark, Testtown"}


class PriceWeight(Base):
    def test_price_band_breaks_a_tie(self):
        out = self.search(BASIC, Fake([{"places": [place("a", "Pricey", price="expensive"),
                                                      place("b", "Thrifty", price="inexpensive")]}]))
        self.assertEqual([r["name"] for r in out["results"]], ["Thrifty", "Pricey"])

    def test_price_weight_small_by_default(self):
        # a much better rating still beats a cheaper place at the default weights
        out = self.search(BASIC, Fake([{"places": [place("a", "Great", rating=4.9, reviews=400, price="expensive"),
                                                      place("b", "Cheap", rating=4.0, reviews=400, price="inexpensive")]}]))
        self.assertEqual(out["results"][0]["name"], "Great")
        out = self.search({**BASIC, "weights": {"quality": 0.2, "distance": 0.1, "price": 0.7}},
                          Fake([{"places": [place("a", "Great", rating=4.9, reviews=400, price="expensive"),
                                            place("b", "Cheap", rating=4.0, reviews=400, price="inexpensive")]}]))
        self.assertEqual(out["results"][0]["name"], "Cheap")

    def test_price_unknown_flagged_only_when_price_matters(self):
        page = {"places": [place("a", "NoPrice")]}
        out = self.search(BASIC, Fake([page]))
        self.assertNotIn("price unknown", out["results"][0]["flags"])
        out = self.search({**BASIC, "weights": {"quality": 0.4, "distance": 0.2, "price": 0.4}},
                          Fake([{"places": [place("a", "NoPrice")]}]))
        self.assertIn("price unknown", out["results"][0]["flags"])

    def test_bad_weights(self):
        for bad in ({"quality": -1}, {"speed": 1}, "fast", {"quality": 0, "distance": 0, "price": 0}):
            with self.assertRaises(pf.ParamError):
                pf.normalize_params({**BASIC, "weights": bad})


class Fuel(Base):
    def setUp(self):
        super().setUp()
        self.fuel = FakeFuel(fuel_files())
        pf.FUEL_TRANSPORT = self.fuel

    def tearDown(self):
        pf.FUEL_TRANSPORT = None
        super().tearDown()

    def test_params(self):
        p = pf.normalize_params(FUEL)
        self.assertEqual((p["fuel"], p["type"], p["query"]), ("Benzina", "gas_station", pf.FUEL_DEFAULT_QUERY))
        self.assertAlmostEqual(p["weights"]["price"], 0.5)
        self.assertEqual(pf.normalize_params({**FUEL, "fuel": "Diesel"})["fuel"], "Gasolio")
        with self.assertRaises(pf.ParamError):
            pf.normalize_params({**FUEL, "fuel": "kerosene"})

    def test_self_service_prices_ranked_with_stale_flag(self):
        google = {"places": [gas_place("g1", "Google Station A", 0.5 + 0.03),       # 30 m from Brand A
                             gas_place("g2", "Supermarket", 1.2, types=("supermarket",))]}
        fake = Fake([google])
        out = self.search(FUEL, fake)
        names = [r["name"] for r in out["results"]]
        self.assertEqual(sorted(names), ["Brand B", "Brand F", "Google Station A"])
        self.assertTrue(all(r["self_service"] and r["fuel"] == "Benzina" for r in out["results"]))
        a = next(r for r in out["results"] if r["name"] == "Google Station A")
        self.assertEqual((a["fuel_price_eur"], a["rating"], a["reviews"]), (1.85, 4.5, 200))
        b = next(r for r in out["results"] if r["name"] == "Brand B")
        self.assertTrue(any(f.startswith("price from") for f in b["flags"]))
        f = next(r for r in out["results"] if r["name"] == "Brand F")
        self.assertIsNone(f["rating"], "a supermarket must not lend its rating to a station")
        self.assertEqual(out["dropped"]["no self-service benzina price"]["count"], 1)
        self.assertEqual(out["google_matched"], 1)
        self.assertEqual([c["body"].get("includedType") for c in fake.calls[1:]], ["gas_station"])

    def test_no_key_works_with_anchor_location(self):
        os.environ.pop(pf.KEY_ENV)
        code, _, err = self.run_cli("search", json.dumps(FUEL), fake=Fake([]))
        self.assertEqual(code, 3)
        self.assertIn("anchor_location", err)
        fake = Fake([])
        out = self.search({**FUEL, "anchor_location": ANCHOR}, fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(len(out["results"]), 3)
        self.assertTrue(any("no Google ratings" in w for w in out["warnings"]))
        self.assertFalse(any("no rating" in r["flags"] for r in out["results"]))
        self.assertEqual(out["usage"]["pro"]["requests"] + out["usage"]["enterprise"]["requests"], 0)

    def test_ratings_false_spends_only_the_anchor(self):
        fake = Fake([])
        self.search({**FUEL, "ratings": False}, fake)
        self.assertEqual(len(fake.calls), 1)

    def test_downloaded_at_most_once_a_day(self):
        first = self.search({**FUEL, "anchor_location": ANCHOR, "ratings": False}, Fake([]))
        second = self.search({**FUEL, "anchor_location": ANCHOR, "ratings": False}, Fake([]))
        self.assertEqual(len(self.fuel.calls), 2)
        self.assertTrue(first["fuel_data"]["downloaded_now"])
        self.assertFalse(second["fuel_data"]["downloaded_now"])
        self.assertEqual(first["fuel_data"]["extracted"], TODAY.isoformat())

    def test_other_fuels_and_separator(self):
        pf.FUEL_TRANSPORT = FakeFuel(fuel_files(sep=";"))
        out = self.search({**FUEL, "fuel": "gasolio", "anchor_location": ANCHOR, "ratings": False}, Fake([]))
        self.assertEqual([(r["name"], r["fuel_price_eur"]) for r in out["results"]], [("Brand A", 2.1)])
        out = self.search({**FUEL, "fuel": "gpl", "anchor_location": ANCHOR, "ratings": False}, Fake([]))
        self.assertEqual(out["results"][0]["name"], "Brand F")
        self.assertIn("full-service price", out["results"][0]["flags"])

    def test_broken_file_is_an_error_and_not_cached(self):
        pf.FUEL_TRANSPORT = FakeFuel(fuel_files(header=False))
        code, _, err = self.run_cli("search", json.dumps({**FUEL, "anchor_location": ANCHOR, "ratings": False}),
                                    fake=Fake([]))
        self.assertEqual(code, 5)
        self.assertIn("fuel price data", err)
        self.assertFalse(list((self.tmp / "home").glob("fuel/*.csv")))

    def test_download_failure_is_an_error(self):
        def boom(url):
            raise pf.FuelDataError(f"can't download {url}: offline")
        pf.FUEL_TRANSPORT = boom
        code, _, err = self.run_cli("search", json.dumps({**FUEL, "anchor_location": ANCHOR}), fake=Fake([]))
        self.assertEqual(code, 5)
        self.assertIn("offline", err)

    def test_dry_run_sends_and_downloads_nothing(self):
        fake = Fake([])
        out = self.search(FUEL, fake, "--dry-run")
        self.assertTrue(out["dry_run"])
        self.assertEqual((fake.calls, self.fuel.calls), ([], []))

    def test_stale_price_scores_lower(self):
        cands = [{"extra": {"fuel_price_eur": 1.8}, "stale": True}, {"extra": {"fuel_price_eur": 1.8}, "stale": False}]
        pf.fuel_price_scores(cands)
        self.assertAlmostEqual(cands[0]["price_score"], pf.FUEL_STALE_FACTOR * cands[1]["price_score"])

    def test_separator_in_name_trailing_separators_crlf_and_comma_decimals(self):
        files = fuel_files(sep=";")
        st = files[pf.FUEL_STATIONS_URL].decode()
        st = st.replace("Impianto 101", '"Impianto; 101" | x')  # literal quotes, separator in the name
        st = "\n".join(line + ";" if line.startswith("106;") else line for line in st.split("\n"))
        st += "\n999;broken row"
        pr = files[pf.FUEL_PRICES_URL].decode().replace("1.850", "1,850")
        pf.FUEL_TRANSPORT = FakeFuel({pf.FUEL_STATIONS_URL: st.replace("\n", "\r\n").encode(),
                                      pf.FUEL_PRICES_URL: pr.replace("\n", "\r\n").encode()})
        out = self.search({**FUEL, "anchor_location": ANCHOR, "ratings": False}, Fake([]))
        got = {r["name"]: r for r in out["results"]}
        self.assertEqual(sorted(got), ["Brand A", "Brand B", "Brand F"])
        self.assertEqual(got["Brand A"]["fuel_price_eur"], 1.85)
        self.assertEqual(got["Brand A"]["address"], "Via Prova 101, Testtown")
        self.assertTrue(any("1 rows" in w for w in out["warnings"]), out["warnings"])

    def test_failed_download_sends_no_billed_request(self):
        def boom(url):
            raise pf.FuelDataError("offline")
        pf.FUEL_TRANSPORT = boom
        fake = Fake([])
        code, _, _ = self.run_cli("search", json.dumps(FUEL), fake=fake)
        self.assertEqual((code, fake.calls), (5, []))

    def test_offline_uses_the_saved_copy(self):
        self.search({**FUEL, "anchor_location": ANCHOR, "ratings": False}, Fake([]))
        for f in (self.tmp / "home" / "fuel").glob("*.csv"):
            os.utime(f, (0, 0))  # saved long ago
        def boom(url):
            raise pf.FuelDataError("offline")
        pf.FUEL_TRANSPORT = boom
        stations, prices, info = pf.fuel_data(_dt.datetime.combine(TODAY + _dt.timedelta(days=1), _dt.time(12)))
        self.assertIn("saved copy", info["warning"])
        self.assertTrue(stations and prices)

    def test_refreshed_once_the_new_file_is_out(self):
        self.search({**FUEL, "anchor_location": ANCHOR, "ratings": False}, Fake([]))
        for f in (self.tmp / "home" / "fuel").glob("*.csv"):
            os.utime(f, (0, 0))
        tomorrow = TODAY + _dt.timedelta(days=1)
        pf.fuel_data(_dt.datetime.combine(tomorrow, _dt.time(7)))   # before 9: yesterday's file is current
        self.assertEqual(len(self.fuel.calls), 2)
        pf.fuel_data(_dt.datetime.combine(tomorrow, _dt.time(10)))  # after 9: fetch the new one
        self.assertEqual(len(self.fuel.calls), 4)

    def test_free_search_ignores_a_broken_counter(self):
        os.environ.pop(pf.KEY_ENV)
        home = self.tmp / "home"
        home.mkdir(parents=True, exist_ok=True)
        (home / "usage.json").write_text("{garbage", encoding="utf-8")
        code, _, err = self.run_cli("search", json.dumps({**FUEL, "anchor_location": ANCHOR}), fake=Fake([]))
        self.assertEqual(code, 0, err)

    def test_cap_stops_a_billed_fuel_search(self):
        home = self.tmp / "home"
        home.mkdir(parents=True, exist_ok=True)
        month = _dt.date.today().strftime("%Y-%m")
        (home / "usage.json").write_text(json.dumps({month: {"pro": 4999, "enterprise": 999}}), encoding="utf-8")
        fake = Fake([])
        code, _, _ = self.run_cli("search", json.dumps(FUEL), fake=fake)
        self.assertEqual((code, fake.calls, self.fuel.calls), (4, [], []))

    def test_price_filter_and_rating_filters_in_fuel_mode(self):
        self.assertIsNone(pf.normalize_params({**FUEL, "price": "cheap"})["price"])
        with self.assertRaises(pf.ParamError):
            pf.normalize_params({**FUEL, "ratings": "false"})
        self.assertNotIn("gas", pf.FUEL_KINDS)
        out = self.search({**FUEL, "anchor_location": ANCHOR, "ratings": False, "min_rating": 4}, Fake([]))
        self.assertEqual(len(out["results"]), 3)
        self.assertTrue(any("rating filters were ignored" in w for w in out["warnings"]))

    def test_small_price_gaps_count_less(self):
        cands = [{"extra": {"fuel_price_eur": 1.850}, "stale": False},
                 {"extra": {"fuel_price_eur": 1.860}, "stale": False}]
        pf.fuel_price_scores(cands)
        self.assertAlmostEqual(cands[1]["price_score"], 0.9)  # one cent of a 10-cent minimum spread


if __name__ == "__main__":
    unittest.main(verbosity=1)
