"""Offline evidence checks. No agent initialization or network access."""
import csv
import io
import re
import unicodedata
import urllib.parse
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from html.parser import HTMLParser

BLOCK_DOMAINS = {
    "ainvest.com", "msn.com", "news.google.com", "newsbreak.com", "biztoc.com", "ground.news", "inkl.com",
    "flipboard.com", "headtopics.com", "newsnow.co.uk", "opentools.ai", "marketbeat.com", "tipranks.com",
    "gurufocus.com", "simplywall.st", "investorsobserver.com", "zacks.com", "benzinga.com", "stocktitan.net",
    "seekingalpha.com", "fool.com", "investing.com", "tradingview.com", "marketscreener.com", "finviz.com",
    "binance.com", "bitget.com", "gate.io", "gate.com", "mexc.com", "kucoin.com", "coinpedia.org", "coingape.com",
    "cryptopolitan.com", "thecoinrepublic.com", "blockchain.news", "u.today", "coinmarketcap.com", "coingecko.com",
    "medium.com", "substack.com", "blogspot.com", "wordpress.com", "quora.com", "reddit.com", "x.com",
    "twitter.com", "weex.com", "facebook.com", "youtube.com", "tiktok.com", "wonderwall.com", "newsonjapan.com",
    "dailyhunt.in", "latestly.com", "economictimes.indiatimes.com", "timesofindia.indiatimes.com",
    "devdiscourse.com", "menafn.com", "cryptobriefing.com", "cointelegraph.com", "coindesk.com", "decrypt.co", "crypto.news", "cryptoslate.com", "bitcoinist.com", "newsbtc.com", "zycrypto.com", "einpresswire.com", "openpr.com", "theglobalrecruiter.com",
}

def domain(url: str) -> str:
    h = (urllib.parse.urlparse(url or "").hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def blocked(url: str) -> bool:
    h = domain(url).rstrip(".")
    return any(h == d or h.endswith("." + d) for d in BLOCK_DOMAINS)


SCALE = dict(k=3, m=6, b=9, t=12, thousand=3, million=6, billion=9, trillion=12, 万=4, 亿=8, 兆=12)
TOKEN = re.compile(
    r"(?:(?P<sign>[+-])\s*)?(?:(?P<currency>[$€£¥]|\b(?:USD|EUR|GBP)(?=\s*\d))\s*(?P<inner>[+-])?)?"
    r"(?P<value>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:\s*(?P<scale>thousand\b|million\b|billion\b|trillion\b|(?-i:[KMBT])\b|万|亿|兆))?"
    r"(?:\s*(?P<unit>%|percentage points?\b|percent\b|USD\b|EUR\b|GBP\b|"
    r"°[CF]|lbs?\b|欧元|英镑|km\b|kg\b|cm\b|mm\b|m\b|ft\b|bps\b|元|美元|票|人))?", re.I)


ONE_IN = re.compile(r"1[ \t]+in[ \t]+([1-9][0-9]{0,17})", re.I)


def numbers(text):
    text = unicodedata.normalize("NFKC", text).replace("−", "-")
    # Separate numeric date components without dropping unary signs.
    text = re.sub(r"(?<=\d)-(?=\d)", " ", text)
    result = []
    matches = list(TOKEN.finditer(text))
    i = 0
    while i < len(matches):
        left = matches[i]
        token = left[0].strip()
        i += 1
        if i < len(matches):
            right = matches[i]
            pair = text[left.start():right.end()]
            gap = text[left.end():right.start()].strip()
            if ONE_IN.fullmatch(pair):
                # Keep the ratio atomic so neither count supports a standalone claim.
                token = pair
                i += 1
            elif (gap in {"到", "至"} and not any(
                    m[k] for m in (left, right) for k in ("currency", "scale"))
                    and not left["unit"] and (right["unit"] or "").lower() in {"%", "percent"}):
                token += "%"
        result.append(token)
    return result


UNITS = {"percent": "%", "美元": "usd", "欧元": "eur", "英镑": "gbp",
         "$": "usd", "€": "eur", "£": "gbp", "lbs": "lb"}


def value_key(token, column_scale=""):
    token = unicodedata.normalize("NFKC", token).replace("−", "-").strip()
    ratio = ONE_IN.fullmatch(token)
    if ratio:
        return ("", Fraction(100, int(ratio[1])), "%")
    m = TOKEN.fullmatch(token)
    if not m:
        return None
    value = Decimal(m["value"].replace(",", ""))
    exponent = SCALE.get((m["scale"] or column_scale).lower(), 0)
    # Construct from digits to avoid rounding through the Decimal context.
    _, digits, power = value.as_tuple()
    value = Decimal((0, digits, power + exponent))
    unit = (m["unit"] or "").lower()
    unit = UNITS.get(unit, unit)
    prefix = (m["currency"] or "").lower()
    prefix = UNITS.get(prefix, prefix)
    return (m["sign"] or m["inner"] or "", value, prefix if prefix == unit else prefix + unit)


def source_values(text):
    return {value_key(n) for n in numbers(text)}


def number_in(token, values):
    key = value_key(token)
    if not key:
        return False
    sign, value, unit = key
    # Only currency labels may be implicit. Scale and sign are already exact.
    return key in values or (unit in {"usd", "eur", "gbp"} and (sign, value, "") in values)


def csv_values(rows):
    values = set()
    for column, header in enumerate(rows[0]):
        labels = re.findall(r"(?<![a-z])(?:usd|eur|gbp|kg|lbs?|percent)(?![a-z])|美元|欧元|英镑|[$€£%]",
                            unicodedata.normalize("NFKC", header).lower())
        units = {UNITS.get(x, x) for x in labels}
        rate = re.search(r"(?<![a-z])(?:rates?\d*|pct|percentage)(?![a-z])|比率|利率|百分比",
                         header.lower())
        scales = re.findall(r"(?<![a-z])(?:thousand|million|billion|trillion)(?![a-z])|万|亿|兆", header.lower())
        scale = scales[0] if len(scales) == 1 else ""
        for row in rows[1:]:
            for n in numbers(row[column]):
                sign, value, unit = value_key(n, scale)
                # PMMS rate30 stores percentage points without a percent sign.
                if rate and not units and not scales and not unit:
                    values.add((sign, value, "%"))
                if not unit and units:
                    unit = next(iter(units)) if len(units) == 1 else "ambiguous"
                values.add((sign, value, unit))
    return values


def quotes_in(text):
    pairs = [('“', '”'), ('‘', '’'), ('"', '"'), ('「', '」'), ('『', '』'), ('«', '»')]
    result = [q for a, b in pairs for q in re.findall(a + '(.+?)' + b, text, re.S)]
    return result + re.findall(r"(?<!\w)'(.+?)'(?!\w)", text, re.S)


def policy_errors(url, note, attachment=False, question="", source=""):
    errors = []
    host = domain(url).rstrip(".")
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    if blocked(url):
        errors.append("blocked domain")
    if not attachment and (
        (host == "forbes.com" and path == "/real-time-billionaires")
        or (host == "huggingface.co" and re.fullmatch(r"/(?:datasets/[^/]+/)?[^/]+", path))):
        errors.append("landing page without primary records")
    if re.search(r"creator\s+stats", note + " " + source, re.I) and re.search(
            r"platform|delphi.{0,60}volume", note + " " + question, re.I):
        errors.append("creator statistics cannot prove platform volume")
    if re.search(r"\b(?:probability|odds) of winning\b", note, re.I):
        errors.append("win probability inference")
    if re.search(r"""['”"]\s*\(\s*["“'][ぁ-鿿]""", note):
        errors.append("quoted translation paired with original")
    if re.search(r"republished from|originally (?:published|appeared) (?:on|in|by)|"
                 r"syndicated (?:content|from)|AI[- ](?:generated|compiled|written)|"
                 r"generated (?:using|by|with) (?:an? )?AI|转载自|AI汇编", source, re.I):
        errors.append("syndication or AI compilation")
    return errors


FACT_DATE = re.compile(
    r"(?<!\d)20\d\d-\d\d-\d\d(?!\d)|"
    r"(?<!\d)(?:\d{4}년[ \t]*)?\d{1,2}월[ \t]*\d{1,2}일|"
    r"(?<!\d)(?:\d{4}年[ \t]*)?\d{1,2}月[ \t]*\d{1,2}日|"
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w* \d{1,2}, 20\d\d\b",
    re.I)


def date_key(raw):
    if not raw[0].isdigit():
        return raw.lower()
    parts = tuple(map(int, re.findall(r"\d+", raw)))
    # A yearless February 29 is possible in a leap year.
    try:
        datetime(*(parts if len(parts) == 3 else (2000, *parts)))
    except ValueError:
        return None
    return parts


def retrieval_date(sub, src):
    if not (sub.get("kind") == "DATA" or src.get("retrieved") or src.get("via") == "listed"
            or sub.get("via_detail") == "listed"):
        return None
    _, sep, footer = sub["note"].rpartition("\n\nSource: ")
    if not sep:
        return None
    match = re.fullmatch(re.escape(sub["url"]) + r" \(retrieved (\d{4}-\d\d-\d\d \d\d:\d\d) UTC\)\."
                         r"(?: Attached data\.csv: the raw series as fetched\.)?", footer)
    if match:
        try:
            return datetime.strptime(match[1], "%Y-%m-%d %H:%M").date()
        except ValueError:
            return None
    return None


def dates_located(body, spans):
    # Never assemble a date from unrelated numbers or across review spans.
    dates = set()
    dated_days = set()
    for span in spans:
        for raw in FACT_DATE.findall(span):
            key = date_key(raw)
            if key is None:
                continue
            dates.add(key)
            if isinstance(key, tuple) and len(key) == 3:
                dated_days.add(key[1:])
    for raw in FACT_DATE.findall(body):
        key = date_key(raw)
        if key in dates:
            continue
        if not isinstance(key, tuple):
            return False
        if len(key) == 2:
            if key not in dated_days:
                return False
        elif key[1:] not in dates or key[1:] in dated_days:
            return False
    return True


def claim_numbers(body):
    # Date validation handles the year. Keep standalone years in numeric checks.
    def omit_year(match):
        raw = match[0]
        key = date_key(raw)
        if isinstance(key, tuple) and len(key) == 3:
            return " " + raw[5:]
        return raw
    return numbers(FACT_DATE.sub(omit_year, body))


def material_errors(sub, text):
    body = sub["note"].rsplit("\n\nSource:", 1)[0]
    attached = bool(sub.get("csv"))
    errors = policy_errors(sub["url"], body, attached, sub.get("question", ""), text)
    if not text.strip():
        return errors + ["missing evidence"]
    if attached:
        try:
            rows = list(csv.reader(io.StringIO(text), strict=True))
        except csv.Error:
            return errors + ["invalid CSV"]
        if len(rows) < 2 or len(rows[0]) < 2 or any(len(r) != len(rows[0]) for r in rows):
            return errors + ["missing CSV records"]
        values = csv_values(rows)
    else:
        values = source_values(text)
    if not dates_located(body, [text]):
        errors.append("unsupported fact date")
    missing = [n for n in claim_numbers(body) if not number_in(n, values)]
    if missing:
        errors.append(f"unsupported numbers: {missing[:6]}")
    if body.count('"') % 2 or any(body.count(a) != body.count(b) for a, b in
                                  [("“", "”"), ("「", "」"), ("『", "』"), ("«", "»")]):
        errors.append("unbalanced quotes")
    quotes = quotes_in(body)
    if sub["kind"] == "PAGE" and not quotes:
        errors.append("missing quote")
    normalized = " ".join(text.split())
    if any(not q.strip() or " ".join(q.split()) not in normalized for q in quotes):
        errors.append("unmatched quote")
    return errors


def claims(note):
    return re.split(r"(?<=[.!?。！？])\s+|\n+", note.rsplit("\n\nSource:", 1)[0].strip())


def csv_rate_aliases(text, spans):
    # Keep column context even when a citation omits the header.
    reader = csv.reader(io.StringIO(text), strict=True)
    lines = text.splitlines(keepends=True)
    try:
        header = next(reader, [])
        start = reader.line_num
        for row in reader:
            record = "".join(lines[start:reader.line_num]).rstrip("\r\n")
            start = reader.line_num
            if len(row) != len(header):
                continue
            for span in spans:
                if record and (record in span or span in record):
                    values = csv_values([header, row])
                    for sign, value, unit in source_values(min(span, record, key=len)):
                        key = (sign, value, "%")
                        if not unit and key in values:
                            yield key
    except csv.Error:
        return


def review_errors(review, note, text, attached=False):
    if (not isinstance(review, dict) or review.get("ok") is not True
            or review.get("original") is not True or review.get("problems") != []):
        return ["unverified facts or provenance"]
    origin = review.get("origin")
    if not isinstance(origin, str) or not origin.strip() or origin not in text:
        return ["missing primary attribution"]
    checks = review.get("checks")
    parts = claims(note)
    if not isinstance(checks, list) or len(checks) != len(parts):
        return ["incomplete review"]
    for index, check in enumerate(checks):
        if not isinstance(check, dict) or check.get("index") != index or any(
                check.get(k) is not True for k in ("subject", "metric", "date", "unit", "value", "complete")):
            return [f"unsupported claim {index}"]
        spans = check.get("spans")
        if not isinstance(spans, list) or not spans or any(
                not isinstance(s, str) or not s.strip() or s not in text for s in spans):
            return [f"missing source location {index}"]
        # A review excerpt may have omitted a conflicting year.
        if not dates_located(parts[index], spans) or not dates_located(parts[index], [text]):
            return [f"unlocated date {index}"]
        values = set().union(*(source_values(span) for span in spans))
        if attached:
            values.update(csv_rate_aliases(text, spans))
        if any(not number_in(n, values) for n in claim_numbers(parts[index])):
            return [f"unlocated number {index}"]
        if any(not any(q in s for s in spans) for q in quotes_in(parts[index])):
            return [f"unlocated quote {index}"]
    return []


class BodyParser(HTMLParser):
    skip = set("head title script style noscript template svg header footer nav iframe".split())
    void = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.void:
            return
        if self.hidden or tag in self.skip or "hidden" in attrs or attrs.get("aria-hidden") == "true" or re.search(
                r"display\s*:\s*none|visibility\s*:\s*hidden", attrs.get("style") or "", re.I):
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def visible_body(html):
    parser = BodyParser()
    parser.feed(html)
    parser.close()
    body = " ".join(" ".join(parser.parts).split())
    if re.search(r"access denied|just a moment\.\.\.|verify you are human|enable javascript to continue", body, re.I):
        return ""
    return body
