"""Primary weather and water-level data for Delphi markets (added 2026-12-23).

Covers the market types that paid the largest settlement rewards in the 2026-12 competition:
  - METAR air temperature at an airport (aviationweather.gov)          -> metar()
  - NWS hourly point forecast for a US airport, in deg C (api.weather.gov) -> nws_forecast()
  - NWS Daily Climate Report (CLI) max/min temperature (api.weather.gov)  -> nws_cli()
  - German river gauges, WSV PEGELONLINE water level W + WSV forecast WV  -> pegel()
  - US river gauges, NWS NWPS observed + official forecast stage          -> nwps()
  - USGS instantaneous gauge height (waterservices.usgs.gov)              -> usgs()
  - NOAA CO-OPS tide-gauge water level + tide predictions                 -> coops()

Same contract as primary.py: each fetcher returns data blocks {"title","url","text","csv","retrieved","page"}.
`text` states only raw values that appear at `url` or in the attached `csv` (no threshold gaps, no
unit conversions, no averages). `page` (optional) is the raw text the link itself shows, so quotes
from it can be checked. Free keyless public endpoints only; every failure returns [] silently.
Not covered (no clean public API found): INA Alerta (Argentina) river series.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timedelta, timezone

import httpx

UA = "xiangbobo-evidence/2.1 (research agent; xiangbobo131419@gmail.com)"
MON = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _get(url: str, tries: int = 2, **kw):
    """GET with one retry (api.weather.gov and NWPS return sporadic 5xx)."""
    for i in range(tries):
        try:
            with httpx.Client(headers={"User-Agent": UA, "Accept": "application/json, text/plain, */*"},
                              timeout=20, follow_redirects=True) as c:
                r = c.get(url, **kw)
            if r.status_code < 400:
                return r
            if r.status_code < 500:
                return None
        except Exception:
            pass
        if i + 1 < tries:
            import time
            time.sleep(2)
    return None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _iso(s: str) -> datetime | None:
    try:
        d = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except Exception:
        return None


def _all(m: dict) -> str:
    return " ".join([m.get("question", ""), m.get("resolutionCriteria", "") or "", " ".join(m.get("dataSources") or [])])


def target_time(m: dict) -> datetime | None:
    """The UTC observation time a market asks about, e.g. 'at 12:00 UTC on Dec 13, 2026',
    'timed 03:00 UTC on Dec 13, 2026', '12:00 UTC on 2026-12-08', 'for 2026-12-09 12:00 UTC'."""
    t = m.get("question", "") + " " + (m.get("resolutionCriteria") or "")
    pats = [
        (r"(\d{1,2}):(\d{2}) UTC on (\w{3})\w* (\d{1,2}),? (20\d\d)", "hmMdY"),
        (r"(\d{1,2}):(\d{2}) UTC on (20\d\d)-(\d\d)-(\d\d)", "hmYMD"),
        (r"(20\d\d)-(\d\d)-(\d\d)[ T](\d{1,2}):(\d{2})(?::00)? UTC", "YMDhm"),
        (r"(\d{2})(\d{2})Z on (20\d\d)-(\d\d)-(\d\d)", "hmYMD"),
        (r"(\d{1,2}):(\d{2}) UTC (?:hour |METAR |observation |reading )[^.]{0,80}? on (\w{3})\w* (\d{1,2}),? (20\d\d)", "hmMdY"),
        (r"(\d{1,2}):(\d{2}) UTC (?:hour |METAR |observation |reading )[^.]{0,80}? on (20\d\d)-(\d\d)-(\d\d)", "hmYMD"),
    ]
    for p, order in pats:
        mm = re.search(p, t)
        if not mm:
            continue
        g = dict(zip(order, mm.groups()))
        try:
            mon = MON[g["M"].lower()[:3]] if not g["M"].isdigit() else int(g["M"])
            day = int(g.get("d") or g.get("D"))
            return datetime(int(g["Y"]), mon, day, int(g["h"]), int(g["m"]), tzinfo=timezone.utc)
        except Exception:
            continue
    return None


def _rows_csv(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def _same_hour_rows(rows: list[tuple[datetime, str]], tgt: datetime | None, days: int = 6, tol_min: int = 30):
    """For each of the last `days` days, the row closest to the target's UTC clock time (within tol)."""
    if not tgt or not rows:
        return []
    out = []
    last = rows[-1][0]
    for k in range(days, -1, -1):
        ref = datetime(last.year, last.month, last.day, tgt.hour, tgt.minute, tzinfo=timezone.utc) - timedelta(days=k)
        best = min(rows, key=lambda r: abs((r[0] - ref).total_seconds()))
        if abs((best[0] - ref).total_seconds()) <= tol_min * 60 and best not in out:
            out.append(best)
    return out


# ---------------------------------------------------------------- METAR (aviationweather.gov)
NOT_ICAO = {"METAR", "SPECI", "NOAA", "USGS", "NWPS", "UTC", "WSV", "CET", "CEST", "EST", "EDT", "TAF", "THE", "WILL",
            "HIGH", "WITH", "FROM", "RHEIN", "KAUB", "NYC"}


def _icaos(m: dict) -> list[str]:
    t = _all(m)
    c = re.findall(r"\(([A-Z]{4})\)", t)
    c += re.findall(r"\b([A-Z]{4}) METAR", t) + re.findall(r"METAR (?:for |from )?([A-Z]{4})\b", t)
    c += re.findall(r"ICAO:? ?([A-Z]{4})\b", t)
    for u in m.get("dataSources") or []:
        mm = re.search(r"[?&]ids=([A-Za-z0-9+,%]+)", u)
        if mm:
            c += [x.upper() for x in re.split(r"[+,]|%2C|%20", mm.group(1)) if len(x) == 4]
    return [x for x in dict.fromkeys(c) if x not in NOT_ICAO][:2]


def _temp_group(raw: str):
    mm = re.search(r" (M?\d{2})/(M?\d{2})? ", raw + " ")
    if not mm:
        return None, None
    g = mm.group(1)
    return g, -int(g[1:]) if g.startswith("M") else int(g)


def metar(m: dict) -> list[dict]:
    if not re.search(r"metar|temperature|°c|aviationweather", _all(m), re.I):
        return []
    out = []
    tgt = target_time(m)
    for icao in _icaos(m):
        r = _get("https://aviationweather.gov/api/data/metar", params={"ids": icao, "format": "json", "hours": 168})
        try:
            obs = r.json() if r else []
        except Exception:
            obs = []
        if not obs:
            continue
        name = obs[0].get("name", icao)
        rows = []
        for o in sorted(obs, key=lambda o: o.get("obsTime") or 0):
            raw = o.get("rawOb") or ""
            g, tc = _temp_group(raw)
            t = datetime.fromtimestamp(int(o.get("obsTime") or 0), timezone.utc)
            rows.append((t, raw, g, tc, o.get("temp"), o.get("metarType", "")))
        if not rows:
            continue
        csv_text = _rows_csv(["obs_time_utc", "type", "temp_group", "temp_c_body", "temp_c_tenths", "raw_metar"],
                             [[t.strftime("%Y-%m-%d %H:%MZ"), ty, g, tc, tt, raw] for t, raw, g, tc, tt, ty in rows])
        lt, lraw, lg, ltc, _, _ = rows[-1]
        lines = [f"aviationweather.gov METAR reports for {icao} ({name}), retrieved {_now()}: {len(rows)} reports "
                 f"from {rows[0][0]:%Y-%m-%d %H:%MZ} to {lt:%Y-%m-%d %H:%MZ}.",
                 f"Latest report ({lt:%Y-%m-%d %H:%MZ}): '{lraw}'; temperature group {lg} = {ltc} deg C."]
        if tgt:
            exact = [x for x in rows if abs((x[0] - tgt).total_seconds()) <= 15 * 60]
            if exact:
                x = exact[-1]
                lines.append(f"Report closest to {tgt:%Y-%m-%d %H:%M} UTC: '{x[1]}' (observation {x[0]:%Y-%m-%d %H:%MZ}); "
                             f"temperature group {x[2]} = {x[3]} deg C.")
            same = _same_hour_rows([(x[0], x) for x in rows], tgt, tol_min=20)
            if same:
                lines.append(f"Reports nearest {tgt:%H:%M} UTC on recent days: " + "; ".join(
                    f"{x[0]:%Y-%m-%d %H:%MZ} {x[2]} ({x[3]} deg C)" for _, x in same) + ".")
        hi = max(rows, key=lambda x: x[3] if x[3] is not None else -999)
        lo = min(rows, key=lambda x: x[3] if x[3] is not None else 999)
        lines.append(f"Highest temperature group in these reports: {hi[2]} ({hi[3]} deg C) at {hi[0]:%Y-%m-%d %H:%MZ}; "
                     f"lowest: {lo[2]} ({lo[3]} deg C) at {lo[0]:%Y-%m-%d %H:%MZ}.")
        out.append({"title": f"{icao} METAR reports, aviationweather.gov (official data server)",
                    "url": f"https://aviationweather.gov/api/data/metar?ids={icao}&format=raw&hours=168",
                    "text": " ".join(lines), "csv": csv_text, "retrieved": _now(),
                    "page": "\n".join(x[1] for x in rows), "meta": {"lat": obs[0].get("lat"), "lon": obs[0].get("lon"), "icao": icao}})
    return out


# ---------------------------------------------------------------- NWS hourly forecast (US stations)
def nws_forecast(m: dict) -> list[dict]:
    tgt = target_time(m)
    now = datetime.now(timezone.utc)
    if not tgt or tgt < now or tgt - now > timedelta(days=6, hours=12):
        return []
    if not re.search(r"temperature|°|metar|degrees", _all(m), re.I):
        return []
    out = []
    for icao in _icaos(m):
        if not icao.startswith(("K", "P")):
            continue
        r = _get("https://aviationweather.gov/api/data/stationinfo", params={"ids": icao, "format": "json"})
        try:
            s = r.json()[0]
            lat, lon = round(float(s["lat"]), 4), round(float(s["lon"]), 4)
        except Exception:
            continue
        p = _get(f"https://api.weather.gov/points/{lat},{lon}")
        try:
            hourly = p.json()["properties"]["forecastHourly"]
        except Exception:
            continue
        f = _get(hourly, params={"units": "si"})
        try:
            prop = f.json()["properties"]
            periods = prop["periods"]
        except Exception:
            continue
        rows = []
        for per in periods:
            a = _iso(per.get("startTime"))
            if a:
                rows.append((a, per.get("startTime"), per.get("temperature"), per.get("temperatureUnit"), per.get("shortForecast", "")))
        hit = [x for x in rows if x[0] <= tgt < x[0] + timedelta(hours=1)]
        if not hit:
            continue
        x = hit[0]
        near = [y for y in rows if abs((y[0] - tgt).total_seconds()) <= 3 * 3600]
        txt = (f"US National Weather Service hourly forecast for the grid point of {icao} ({lat},{lon}), forecast "
               f"updated {prop.get('updateTime') or prop.get('generatedAt')}, retrieved {_now()}: period starting {x[1]} "
               f"({x[0]:%Y-%m-%d %H:%M} UTC): temperature {x[2]} {x[3]}, '{x[4]}'. Neighbouring hours: "
               + "; ".join(f"{y[1]} ({y[0]:%H:%M} UTC) {y[2]} {y[3]}" for y in near) + ".")
        out.append({"title": f"NWS official hourly forecast near {icao} (api.weather.gov, deg C)",
                    "url": hourly + "?units=si", "text": txt, "retrieved": _now(),
                    "csv": _rows_csv(["period_start", "period_start_utc", "temperature", "unit", "short_forecast"],
                                     [[y[1], f"{y[0]:%Y-%m-%d %H:%M} UTC", y[2], y[3], y[4]] for y in rows[:72]])})
    return out


# ---------------------------------------------------------------- NWS Daily Climate Report (CLI)
def nws_cli(m: dict) -> list[dict]:
    t = _all(m)
    if not re.search(r"\bCLI\b|climat", t, re.I):
        return []
    codes = re.findall(r"issuedby=([A-Za-z]{3})", t) + re.findall(r"CLI([A-Z]{3})\b", t)
    out = []
    for code in list(dict.fromkeys(c.upper() for c in codes))[:1]:
        r = _get(f"https://api.weather.gov/products/types/CLI/locations/{code}")
        try:
            items = r.json()["@graph"][:4]
        except Exception:
            continue
        for it in items[:3]:
            pr = _get(f"https://api.weather.gov/products/{it['id']}")
            try:
                txt = pr.json()["productText"]
            except Exception:
                continue
            head = re.search(r"\.\.\.THE (.+?) CLIMATE SUMMARY FOR (.+?)\.\.\.", txt)
            mx = re.search(r"^\s*MAXIMUM\s+(-?\d+|M)\s*(\d{3,4} [AP]M)?", txt, re.M)
            mn = re.search(r"^\s*MINIMUM\s+(-?\d+|M)\s*(\d{3,4} [AP]M)?", txt, re.M)
            if not head or not (mx or mn):
                continue
            issued = re.search(r"^\d{3,4} [AP]M [A-Z]{3} \w{3} \w{3} \d{1,2} 20\d\d", txt, re.M)
            line = (f"NWS Daily Climate Report (CLI{code}), issued '{issued.group(0) if issued else it.get('issuanceTime')}', "
                    f"'{head.group(1)} CLIMATE SUMMARY FOR {head.group(2)}': "
                    + (f"temperature MAXIMUM {mx.group(1)} F" + (f" at {mx.group(2)}" if mx.group(2) else "") if mx else "")
                    + ("; " if mx and mn else "")
                    + (f"MINIMUM {mn.group(1)} F" + (f" at {mn.group(2)}" if mn.group(2) else "") if mn else "") + ".")
            out.append({"title": f"NWS Daily Climate Report CLI{code} for {head.group(2).title()} (api.weather.gov product text)",
                        "url": f"https://api.weather.gov/products/{it['id']}", "text": line, "retrieved": _now(),
                        "page": txt})
            break   # newest complete report only
    return out


# ---------------------------------------------------------------- WSV PEGELONLINE (German rivers)
def _pegel_station(m: dict):
    t = _all(m)
    mm = re.search(r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b", t)
    if mm:
        return mm.group(1)
    mm = re.search(r"pegelnr=(\d{6,9})|station number (\d{6,9})", t)
    if mm:
        return mm.group(1) or mm.group(2)
    if not re.search(r"pegel|wsv|rhine|rhein|elbe|danube|donau|mosel|main river|oder", t, re.I):
        return None
    r = _get("https://pegelonline.wsv.de/webservices/rest-api/v2/stations.json")
    try:
        st = r.json()
    except Exception:
        return None
    q = m.get("question", "")
    for s in st:
        sn = s.get("shortname", "")
        if len(sn) >= 4 and re.search(r"\b" + re.escape(sn.title()) + r"\b", q, re.I):
            return s["uuid"]
    return None


def pegel(m: dict) -> list[dict]:
    sid = _pegel_station(m)
    if not sid:
        return []
    base = f"https://pegelonline.wsv.de/webservices/rest-api/v2/stations/{sid}"
    info = _get(base + ".json")
    try:
        info = info.json()
    except Exception:
        return []
    name = f"{info.get('longname', '')} ({info.get('water', {}).get('longname', '')}, no. {info.get('number')})"
    tgt = target_time(m)
    out = []
    r = _get(base + "/W/measurements.json", params={"start": "P7D"})
    try:
        meas = [(_iso(x["timestamp"]), x["timestamp"], x["value"]) for x in r.json()]
        meas = [x for x in meas if x[0]]
    except Exception:
        meas = []
    if meas:
        lines = [f"WSV PEGELONLINE water level W at {name}, retrieved {_now()}: {len(meas)} readings from {meas[0][1]} to {meas[-1][1]}.",
                 f"Latest reading: {meas[-1][2]:g} cm at {meas[-1][1]}."]
        same = _same_hour_rows([(x[0], x) for x in meas], tgt, tol_min=10)
        if same:
            lines.append(f"Readings at {tgt:%H:%M} UTC on recent days: " + "; ".join(f"{x[1]} {x[2]:g} cm" for _, x in same) + ".")
        hi, lo = max(meas, key=lambda x: x[2]), min(meas, key=lambda x: x[2])
        lines.append(f"Highest reading in these 7 days: {hi[2]:g} cm at {hi[1]}; lowest: {lo[2]:g} cm at {lo[1]}.")
        out.append({"title": f"PEGELONLINE (WSV, official) water level W, {name}",
                    "url": base + "/W/measurements.json?start=P7D", "text": " ".join(lines), "retrieved": _now(),
                    "csv": _rows_csv(["timestamp", "timestamp_utc", "W_cm"], [[x[1], f"{x[0]:%Y-%m-%d %H:%M} UTC", x[2]] for x in meas])})
    r = _get(base + "/WV/measurements.json")
    try:
        fc = [(_iso(x["timestamp"]), x["timestamp"], x["value"], x.get("initialized")) for x in r.json()]
        fc = [x for x in fc if x[0]]
    except Exception:
        fc = []
    if fc:
        lines = [f"WSV PEGELONLINE official water-level forecast WV for {name}, initialized {fc[0][3]}, retrieved {_now()}: "
                 + "; ".join(f"{x[1]} {x[2]:g} cm" for x in fc[:40]) + "."]
        if tgt:
            near = min(fc, key=lambda x: abs((x[0] - tgt).total_seconds()))
            if abs((near[0] - tgt).total_seconds()) <= 3 * 3600:
                lines.append(f"Forecast value nearest {tgt:%Y-%m-%d %H:%M} UTC: {near[2]:g} cm for {near[1]}.")
        out.append({"title": f"PEGELONLINE (WSV, official) water-level forecast WV, {name}",
                    "url": base + "/WV/measurements.json", "text": " ".join(lines), "retrieved": _now(),
                    "csv": _rows_csv(["timestamp", "timestamp_utc", "WV_forecast_cm", "initialized"], [[x[1], f"{x[0]:%Y-%m-%d %H:%M} UTC", x[2], x[3]] for x in fc])})
    return out


# ---------------------------------------------------------------- NWS NWPS river gauges (US)
def _nwps_lids(m: dict) -> list[str]:
    t = _all(m)
    c = re.findall(r"water\.noaa\.gov/gauges/([a-z0-9]{4,5})", t, re.I)
    c += re.findall(r"\(([A-Z]{4}\d)\)", t) + re.findall(r"gauge ([A-Z]{4}\d)\b", t)
    return [x.lower() for x in dict.fromkeys(x.upper() for x in c)][:2]


def nwps(m: dict) -> list[dict]:
    out = []
    tgt = target_time(m)
    for lid in _nwps_lids(m):
        g = _get(f"https://api.water.noaa.gov/nwps/v1/gauges/{lid}")
        try:
            gname = g.json().get("name", lid.upper())
        except Exception:
            gname = lid.upper()
        for kind in ("observed", "forecast"):
            r = _get(f"https://api.water.noaa.gov/nwps/v1/gauges/{lid}/stageflow/{kind}")
            try:
                d = r.json()
                rows = [(_iso(x["validTime"]), x["validTime"], x["primary"]) for x in d.get("data") or [] if x.get("primary") is not None and x["primary"] > -900]
                rows = [x for x in rows if x[0]]
            except Exception:
                continue
            if not rows:
                continue
            unit = d.get("primaryUnits", "ft")
            if kind == "observed":
                rows = [x for x in rows if x[0] >= rows[-1][0] - timedelta(days=7)]
                lines = [f"NWS NWPS observed stage, gauge {lid.upper()} ({gname}), retrieved {_now()}: latest {rows[-1][2]:g} {unit} at {rows[-1][1]}."]
                same = _same_hour_rows([(x[0], x) for x in rows], tgt, tol_min=10)
                if same:
                    lines.append(f"Observed at {tgt:%H:%M} UTC on recent days: " + "; ".join(f"{x[1]} {x[2]:g} {unit}" for _, x in same) + ".")
            else:
                lines = [f"NWS NWPS official river forecast, gauge {lid.upper()} ({gname}), issued {d.get('issuedTime')}, retrieved {_now()}: "
                         + "; ".join(f"{x[1]} {x[2]:g} {unit}" for x in rows[:24]) + "."]
                if tgt:
                    near = min(rows, key=lambda x: abs((x[0] - tgt).total_seconds()))
                    if abs((near[0] - tgt).total_seconds()) <= 6 * 3600:
                        lines.append(f"Forecast value nearest {tgt:%Y-%m-%d %H:%M} UTC: {near[2]:g} {unit} valid {near[1]}.")
            out.append({"title": f"NWS NWPS {kind} stage {lid.upper()} (official, api.water.noaa.gov)",
                        "url": f"https://api.water.noaa.gov/nwps/v1/gauges/{lid}/stageflow/{kind}", "text": " ".join(lines),
                        "retrieved": _now(), "csv": _rows_csv(["valid_time", f"stage_{unit}"], [[x[1], x[2]] for x in rows])})
    return out


# ---------------------------------------------------------------- USGS instantaneous values
def usgs(m: dict) -> list[dict]:
    t = _all(m)
    sites = re.findall(r"USGS[- ](?:site |gauge |gage )?(\d{8,15})", t) + re.findall(r"sites?=(\d{8,15})", t)
    out = []
    for site in list(dict.fromkeys(sites))[:1]:
        par = "00060" if re.search(r"discharge|streamflow|cfs|flow", m.get("question", ""), re.I) else "00065"
        url = f"https://waterservices.usgs.gov/nwis/iv/?format=rdb&sites={site}&parameterCd={par}&period=P7D&siteStatus=all"
        r = _get(url)
        if not r:
            continue
        rows = [ln.split("\t") for ln in r.text.splitlines() if ln.startswith("USGS\t")]
        rows = [x for x in rows if len(x) >= 5 and x[4]]
        if not rows:
            continue
        nm = re.search(r"#\s+USGS " + site + r" (.+)", r.text)
        unit = "ft" if par == "00065" else "ft3/s"
        txt = (f"USGS instantaneous values, site {site} ({nm.group(1).strip() if nm else ''}), parameter {par}, retrieved {_now()}: "
               f"latest {rows[-1][4]} {unit} at {rows[-1][2]} {rows[-1][3]}; first row in 7-day window {rows[0][4]} {unit} at {rows[0][2]} {rows[0][3]}.")
        out.append({"title": f"USGS gauge {site} instantaneous values (official)", "url": url, "text": txt, "retrieved": _now(),
                    "csv": _rows_csv(["datetime_local", "tz", "value", "qual"], [[x[2], x[3], x[4], x[5] if len(x) > 5 else ""] for x in rows])})
    return out


# ---------------------------------------------------------------- NOAA CO-OPS tide gauges
def coops(m: dict) -> list[dict]:
    t = _all(m)
    st = re.findall(r"tidesandcurrents\.noaa\.gov/\S*?(?:id=|stationhome\.html\?id=)(\d{7})", t) + re.findall(r"station (\d{7})\b", t)
    out = []
    for sid in list(dict.fromkeys(st))[:1]:
        datum = (re.search(r"\b(MLLW|MHHW|MSL|NAVD|STND|MLW|MHW)\b", t) or [None, "MLLW"])[1]
        units = "english" if re.search(r"\bft\b|feet", t) else "metric"
        u = "ft" if units == "english" else "m"
        for prod in ("water_level", "predictions"):
            params = f"station={sid}&product={prod}&datum={datum}&units={units}&time_zone=gmt&format=csv&application=xiangbobo-evidence"
            params += "&range=168" if prod == "water_level" else "&begin_date={}&range=96".format(datetime.now(timezone.utc).strftime("%Y%m%d"))
            url = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?" + params
            r = _get(url)
            if not r or "Error" in r.text[:200]:
                continue
            rows = list(csv.reader(io.StringIO(r.text)))[1:]
            rows = [x for x in rows if len(x) > 1 and x[1].strip()]
            if not rows:
                continue
            if prod == "water_level":
                txt = (f"NOAA CO-OPS station {sid} observed water level ({datum}, {u}, GMT), retrieved {_now()}: latest {rows[-1][1].strip()} {u} at {rows[-1][0]}.")
            else:
                txt = (f"NOAA CO-OPS station {sid} official tide predictions ({datum}, {u}, GMT), retrieved {_now()}: "
                       + "; ".join(f"{x[0]} {x[1].strip()}" for x in rows[::10][:20]) + ".")
            out.append({"title": f"NOAA CO-OPS {sid} {prod.replace('_', ' ')} (official)", "url": url, "text": txt,
                        "retrieved": _now(), "csv": r.text})
    return out


FETCHERS = [metar, nws_forecast, nws_cli, pegel, nwps, usgs, coops]
