---
name: placefinder
description: Find and rank the best places of a kind near a location from Google Maps data (restaurants, hairdressers, cinemas, gyms, pharmacies, mechanics...), filtered and scored by the user's own criteria such as minimum rating, number of reviews, distance, price level and opening day and time; in Italy, also petrol stations ranked by today's official self-service fuel prices. Use when the user asks for the best, a good, or the closest place of some kind near a named place ("a good bike repair shop near Porta Nuova in Turin", "la miglior libreria vicino a piazza della Signoria aperta stasera"). Not for directions or routes, and not for one place the user already named.
---

# placefinder: the best places near somewhere, by the user's criteria

You turn the request into parameters; `scripts/placefinder.py` fetches places from the Google Places
API, filters them, scores them and prints JSON; you present the ranking. `<skill>` below is this
skill's folder (the "Base directory" shown when it loads).

## 1. Turn the request into parameters

Write a JSON object. Only `query` and `anchor` are required (for petrol stations, `fuel` and `anchor`). Add a filter only when the user asked for
it (in words or clearly in meaning); leave everything else at its default.

| Key | Meaning | How to fill it |
|---|---|---|
| `query` | what to look for, **without the place** | the kind of place, in the language of the country searched (`"ciclofficina"`, `"libreria"` in Italy). Keep the location out: a place in the query overrides the search area. |
| `type` | a Google place type | when one fits (list below); leave it out if unsure, since a wrong type hides good results |
| `anchor` | where to search around | a place Google can find, plus its town. See "Anchors". |
| `anchor_location` | `{"lat": .., "lng": ..}` instead of resolving `anchor` | browser fallback, or when the user gives coordinates |
| `radius_km` | how far from the anchor | default 1.5. "near", "vicino", "nearby" → 1.5; "walking distance", "a piedi", "sotto casa" → 0.8; "around the area", "in zona" → 3; "I don't mind going further" → 2.5-3; a number the user gives → that number. Distances are measured from the anchor's edge (a district's or park's edge, not its middle). |
| `min_rating` | minimum stars | only when the user gives one ("at least 4.5", "almeno 4 stelle") |
| `min_reviews` | minimum number of reviews | only when the user asks: a number they give, or any wording that asks for a much-reviewed or well-known place → 50 |
| `price` | list of `inexpensive`, `moderate`, `expensive`, `very_expensive` (or `€`..`€€€€`) | "cheap", "economico" → `["inexpensive"]`; "not too expensive", "prezzi onesti" → `["inexpensive", "moderate"]`; "upscale", "di lusso" → `["expensive", "very_expensive"]` |
| `open_at` | `{"day": "saturday", "time": "10:00"}` | when the user names a day or a time. Day names in English or Italian, or `today`/`tomorrow`. Leave out `time` when only a day is given ("open on Thursdays": any time that day); leave out `day` when only a time is given ("open at 18:30": today). Parts of the day, on any day: morning → 10:00, lunch → 12:30, afternoon → 15:00, evening, tonight, stasera → 20:00 (today, unless a day is named), late → 22:30. |
| `open_now` | `true` | "open now", "aperto adesso" (not together with `open_at`) |
| `weights` | `{"quality": .., "distance": .., "price": ..}` | default 0.6 / 0.3 / 0.1 (quality first, price a small factor). "closest", "il più vicino" → 0.25 / 0.65 / 0.1; "highest rated", "the very best, distance doesn't matter" → 0.85 / 0.05 / 0.1; "cheap", "economico", "spending little", "not too expensive" → 0.4 / 0.2 / 0.4; "sort by price", "cheapest first", "ordina per prezzo" → 0.2 / 0.1 / 0.7; "a good one not too far" → default. Always give all three: a weight left out keeps its default. Fuel searches have their own default (below). |
| `fuel` | `benzina`, `gasolio`, `gpl` or `metano` | **petrol stations in Italy only**: see "Petrol stations" below |
| `ratings` | `false` | fuel searches only: skip the Google ratings (saves up to 3 requests) when the user wants prices only |
| `language` | the language of the **reply's** place names and addresses | the user's language: `"en"`, `"it"` (it doesn't have to match `query`) |
| `region` | the country searched, two letters | `"IT"`, `"FR"`, ... |
| `top` | how many to show | default 10; "the best one", "just one" → 3 (the winner plus two runners-up) |

A price filter (`price`) removes places; a price weight only reorders them. Use the filter for "only cheap
places", the weight for "cheap ones first" or "good and cheap". A plain "cheap X" / "un X economico" gets
both: the filter and the cheap weights.

When a time is ambiguous ("at 8"), take the reading that fits the kind of place (a bakery or a
newsagent at 8 is 08:00, a restaurant at 8 is 20:00) and say which you assumed.

Common types: `barber_shop`, `hair_salon`, `beauty_salon`, `movie_theater`, `restaurant`,
`pizza_restaurant`, `italian_restaurant`, `sushi_restaurant`, `cafe`, `bar`, `bakery`, `ice_cream_shop`,
`gym`, `pharmacy`, `supermarket`, `dentist`, `doctor`, `veterinary_care`, `car_repair`, `hotel`,
`book_store`, `florist`, `laundry`, `park`, `museum`. For anything else, leave `type` out.

### Petrol stations (Italy)

For a petrol station, fuel or "benzinaio"/"distributore" request in Italy, set `fuel` and leave `query`
and `type` out (the script fills them in). Prices come from the Ministry's official daily data
(Osservaprezzi carburanti): the price each station reported, in €/litre.
- `fuel`: `"benzina"` unless the user names another (diesel/gasolio, GPL, metano). Petrol and diesel use
  **self-service prices only**; a station with no self-service price for that fuel is left out.
- Weights default to price 0.5, distance 0.3, quality 0.2. "the closest" →
  `{"quality": 0.2, "distance": 0.6, "price": 0.2}`; "the cheapest, I don't mind driving" →
  `{"quality": 0.1, "distance": 0.1, "price": 0.8}`.
- No `price` filter for fuel (the script ignores it): the litre price is already in the score.
- "cheapest", "più economico" alone keeps these fuel weights (price already counts most); go to 0.8 only
  when the user also says distance doesn't matter.
- A town ("near Seregno") keeps the default radius here (not the 0.5 of the town rule above: by car a
  little further is fine); for "around"/"in zona" use 3.
- If the place can't be searched (section "Anchors"), ask only for the place; default the fuel to benzina.
- Outside Italy there is no fuel data: say so, and search without `fuel` (ratings and distance only).

### Anchors

The anchor must be something Google can find by name. Keep what the user meant, as precisely as they
said it:
- A **landmark, square, street, station or address**: use it with its town:
  `"Porta Nuova station, Torino"`, `"Piazza della Signoria, Firenze"`, `"Via Garibaldi 12, Genova"`. A long
  street is fine; distances are measured from any point of it.
- A **district or neighbourhood** ("Trastevere", "the old town", "Città Vecchia"): use the district's
  own name with its town (`"Trastevere, Roma"`), not a landmark inside it. Its outline is the area the
  user meant.
- **Only a town** ("a bookshop in Padova"): use the town (`"Padova"`) and a small radius such as 0.5,
  since distances are measured from the town's edge. For "in the centre of" a town, use its main square
  (`"Piazza dei Signori, Padova"`), with the default radius.
- A **vague place** ("by the river in Turin", "near the harbour"): rewrite it as the named place it
  points to (`"Murazzi del Po, Torino"`) and say so in the reply.

**Ask before searching only when the request can't be searched**: no place at all, a place only the user
knows ("near my house", "vicino all'ufficio"), or a place found in many towns with no town given ("near
the station"). Never guess where the user lives or is. Otherwise fill in the defaults and search; say in
the reply which defaults and assumptions you used, so the user can change them.

## 2. Search

```
python "<skill>/scripts/placefinder.py" search PARAMS
```

`PARAMS` is the JSON text itself (in single quotes in bash), a file path, or `-` for stdin. In
PowerShell, write the JSON to a file in the scratchpad and pass its path, to avoid quoting trouble.
Add `--dry-run` to see the planned requests without sending anything.
`placefinder.py anchor "Trastevere, Roma" --language it --region IT` checks only what an anchor resolves
to, with one cheap request.

Exit codes:
- `0`: success; JSON on stdout.
- `2`: bad parameters; the message says which one. Fix it and re-run.
- `3`: no API key. Use the browser fallback (section 4), and tell the user the API path needs a key
  (section 5).
- `4`: this search would go past the free monthly requests, or the request counter file can't be read.
  Tell the user what the message says; re-run with `--allow-paid` only if they say yes.
- `5`: the API returned an error. Show the message. "PERMISSION_DENIED" or "API key not valid" usually
  means Places API (New) isn't enabled for the key (section 5). "fuel price data: ..." means the
  Ministry's files couldn't be downloaded or read: say so; don't make prices up.

A fuel search with no API key still works if you give `anchor_location` (from the browser, section 4
step 6): it then shows prices and distances without ratings. Without `anchor_location` it exits with 3.

**Check the anchor in the output first.** If `anchor.name` or `anchor.address` is not the place the user
meant (another town, a shop with the same name), re-run with a more specific anchor before presenting
anything. If `warnings` says the anchor is a large area, consider a more specific one (towns don't get
this warning: a town anchor is meant to cover the whole town).

## 3. Present the results

A short line on what was searched (the anchor as resolved, the radius, the filters, and any defaults or
assumptions you chose), then a table of `results` in order:

| # | Place | Rating | Distance | Open Sun | Price | Why |
|---|---|---|---|---|---|---|
| 1 | [Name](maps_url) | 4.7★ (812) | 0.4 km | yes | € | many strong reviews, very close |

- Show `rating` and `reviews` as they are ("4.7★ (812)"), never the score. The score only orders the
  list. `adjusted_rating` is the rating weighed by its number of reviews (few reviews pull it toward the
  average): it is why a 5.0★ with 3 reviews ranks below a 4.7★ with 800.
- Leave out the open and price columns when the user didn't filter on them.
- **Why**: one short reason from the data (rating, number of reviews, distance, flags). Don't invent
  qualities the data doesn't show ("friendly staff", "great food").
- **Flags** go in the Why column: "no rating", "review count unknown", "price unknown", "opening hours
  unknown", "few reviews", "distance approximate". A place with unknown data was kept without being
  checked; say so.
- After the table, one line on what was left out, from `dropped` (for example "Left out: 6 farther than
  1.5 km, 3 closed on Sunday, 2 below 4.5★"). If the user asks about a place that isn't listed, look for
  it in `dropped`'s examples.
- If `matched` is 0, say so, say which filter removed the most, and suggest loosening it.
- End with the usage line if `usage.warning` is present.

**Fuel results** get their own table, in the script's order (price counts most by default):

| # | Station | Petrol self | Reported | Distance | Rating | Why |
|---|---|---|---|---|---|---|
| 1 | [Name](maps_url) | 1.839 €/l | 7 Dec | 1.4 km | 4.4★ (355) | cheapest nearby, many reviews |

- Show `fuel_price_eur` with three decimals and `price_reported` as a date. A flag "price from DD/MM,
  may have changed" goes in Why: that station hasn't reported for over 3 days.
- Rating: show it when the station matched a Google place; otherwise "–" (`no rating` is not a fault).
- Say where prices come from (the Ministry's data, `fuel_data.extracted`) and that each is what the
  station last reported. Name the cheapest and, if it differs, the best compromise of price and distance.

Ratings, hours and prices come from Google and can be out of date. For opening hours on a given day,
suggest checking the place's page before going.

## 4. Browser fallback (no API key, or the user asks for it)

Use the built-in browser to read Google Maps the way a person would. It is slower and rougher, so keep
it small and say so.

1. Open `https://www.google.com/maps/search/<query>+near+<anchor>?hl=<language>` (URL-encoded, e.g.
   `ciclofficina+vicino+Porta+Nuova+Torino`).
2. If a cookie consent page appears, choose the option that rejects non-essential cookies ("Reject all",
   "Rifiuta tutto"). Don't sign in to anything.
3. **If Google shows a CAPTCHA or an "unusual traffic" page, stop.** Don't try to solve or get around
   it. Tell the user, and give whatever you have collected so far, if anything.
4. Read the results list (page text, or the accessibility tree for the links). For up to **10** places,
   note the name, rating, number of reviews (as shown: `812`, `1.234`, `1,2K` all work), price as shown
   (`€€`, or a range such as `€10–20`, which counts as unknown), address, and the place's link
   (`https://www.google.com/maps/place/...`). The script takes each place's coordinates from the
   `!3d..!4d..` part of that link. In the list, the rating and count are in one label such as "4,7 stelle
   230 recensioni" or "4.7 stars 230 Reviews". If a listing says it is **permanently or temporarily**
   closed ("Chiuso definitivamente", "Temporarily closed"), copy that text into `"status"`. A plain
   "Chiuso"/"Closed" or "Chiude tra poco" only means closed right now: leave `status` out.
5. Only if the user asked for a day or time: open each of those places' pages (at most 10) and read the
   opening hours for that day. Set `open` to `true`, `false`, or `null` when the page doesn't say.
6. For distances, open `https://www.google.com/maps/search/<anchor>` and take the anchor's coordinates
   from the `!3d..!4d..` part of its place link (or, failing that, from the `@lat,lng` in the page's
   URL) into `anchor_location`. The browser gives only the anchor's centre: for a large anchor (a park,
   a district, a town), add `"anchor_extra_km"` with about half its width, so distance is measured from
   near its edge, and say so.
7. Write the places as a JSON list in a scratchpad file, then rank them:

```
[{"name": "Ciclofficina Bianchi", "rating": 4.7, "reviews": "1.234", "price": "€€",
  "address": "Via Example 1, Torino", "maps_url": "https://www.google.com/maps/place/...", "open": true}]
```
```
python "<skill>/scripts/placefinder.py" rank PARAMS --candidates FILE
```

**Petrol stations:** don't read the Maps list. Do only step 6 (the anchor's coordinates), then run
`search` with `fuel` and `anchor_location`: prices come from the Ministry either way, only ratings are
missing.

Present the results as in section 3, labelled approximate. Name the limits: at most 10 places were
checked, and distances come from the map links. Mention that an API key gives fuller and more exact
results.

## 5. Setting up the API key (the user does this; you can't)

Only the user can create the Google account, billing account and key. Never type payment details or
keys for them. Tell them:

1. In the Google Cloud console, create a project, add a billing account, and enable **Places API (New)**
   (not the old "Places API").
2. Create an API key, and restrict it to Places API (New).
3. Optional, recommended: in the console, set a daily request quota for Places API (New) and a budget
   alert, so a mistake can't run up a bill.
4. Put the key in an environment variable called `GOOGLE_PLACES_API_KEY`, by running in their own
   terminal (Command Prompt or PowerShell) `setx GOOGLE_PLACES_API_KEY "THE_KEY"`, with the key
   copied from the console's **Show key** (it starts with `AIza`). Then restart Claude Code so the new
   variable is picked up.

The key is read only from that variable. Never write it into a file in a project, a decision log, a
command line you show, or your reply.

**Cost.** Each search costs up to 4 requests: 1 to find the anchor, then up to 3 for the places (20 per
page, 60 at most). Google gives 5,000 free anchor requests and 1,000 free place requests a month, so about
330 full searches. `placefinder.py usage` shows this month's count, kept in `~/.placefinder/usage.json`
on this computer only. Before a search would go past the free requests, the script stops (exit code 4).
A fuel search costs the same Google requests (anchor plus ratings), or none with `anchor_location` and
`"ratings": false`; the Ministry's data is free and downloaded at most once a day.
