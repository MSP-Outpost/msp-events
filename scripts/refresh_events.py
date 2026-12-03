"""Refresh the public calendar from MSP Outpost's published event pages (stdlib only)."""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://mspoutpost.com"
HUB = ORIGIN + "/community/events"
EDITION = re.compile(re.escape(HUB) + r"/[a-z0-9-]+")
SERIES = re.compile(re.escape(HUB) + r"/series/[a-z0-9-]+")
FEED_URL = "https://raw.githubusercontent.com/MSP-Outpost/msp-events/main/events.ics"
FEED_TRACKING_QUERY = urlencode({
    "utm_source": "msp_events_calendar",
    "utm_medium": "referral",
    "utm_campaign": "event_subscription",
})
MAX_EDITION_DAYS = 7
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.canonical = None
        self.links = set()
        self.graph = []
        self.json_text = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        href = attr.get("href")
        if tag == "a" and href:
            self.links.add(urljoin(ORIGIN, href))
        if tag == "link" and attr.get("rel") == "canonical" and href:
            self.canonical = urljoin(ORIGIN, href)
        if tag == "script" and attr.get("type") == "application/ld+json":
            self.json_text = []

    def handle_data(self, text):
        if self.json_text is not None:
            self.json_text.append(text)

    def handle_endtag(self, tag):
        if tag == "script" and self.json_text is not None:
            obj = json.loads("".join(self.json_text))
            self.graph.extend(obj.get("@graph", [obj]) if isinstance(obj, dict) else obj)
            self.json_text = None


def get(url):
    for attempt in range(3):
        try:
            request = Request(url, headers={"User-Agent": "MSP-Outpost-Events/1.0 (+https://github.com/MSP-Outpost/msp-events)"})
            with urlopen(request, timeout=45) as response:
                return response.read().decode("utf-8")
        except HTTPError as error:
            if error.code in (404, 410):
                return None
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (TimeoutError, URLError):
            if attempt == 2:
                raise
        time.sleep(2 ** (attempt + 1))


def parse_stamp(value):
    """Keep all-day dates and the venue's published UTC offset distinct."""
    if "T" not in value:
        return date.fromisoformat(value)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError(f"Event time has no UTC offset: {value}")
    return parsed


def display_date(start, end):
    a, b = date.fromisoformat(start[:10]), date.fromisoformat((end or start)[:10])
    label = lambda d: f"{MONTHS[d.month - 1]} {d.day}"
    if a == b:
        return f"{label(a)}, {a.year}"
    if a.year != b.year:
        return f"{label(a)}, {a.year} to {label(b)}, {b.year}"
    return f"{label(a)} to {b.day if a.month == b.month else label(b)}, {b.year}"


def event(url, html):
    page = Page(html)
    nodes = [n for n in page.graph if n.get("@type") == "Event"]
    if len(nodes) != 1 or not EDITION.fullmatch(page.canonical or ""):
        raise ValueError("Missing published canonical Event on " + url)
    obj = nodes[0]
    if obj.get("url") != page.canonical or not obj.get("name"):
        raise ValueError("Event identity disagrees with its page: " + url)
    start, end = obj["startDate"], obj.get("endDate")
    parse_stamp(start)
    if end:
        parse_stamp(end)
    status = obj["eventStatus"].rsplit("/", 1)[-1].removeprefix("Event")
    attendance = obj["eventAttendanceMode"].rsplit("/", 1)[-1].removesuffix("EventAttendanceMode")
    places = obj["location"] if isinstance(obj["location"], list) else [obj["location"]]
    physical = next((p for p in places if p.get("@type") == "Place"), {})
    address = physical.get("address", {})
    location = ", ".join(filter(None, [address.get(k) for k in ("addressLocality", "addressRegion", "addressCountry")]))
    row = {"name": obj["name"], "date": display_date(start, end), "start": start, "end": end,
           "location": location or ("Online" if attendance == "Online" else physical.get("name")),
           "venue": physical.get("name"), "attendance": attendance, "status": status, "url": page.canonical}
    series = sorted(h for h in page.links if SERIES.fullmatch(h))
    if len(series) > 1:
        raise ValueError("Ambiguous series on " + url)
    if series:
        row["series_url"] = series[0]
    return row


def period(row, now):
    if row["status"] in ("Cancelled", "Postponed"):
        return row["status"]
    start = parse_stamp(row["start"])
    end = parse_stamp(row["end"]) if row["end"] else None
    if isinstance(end, datetime) and now >= end:
        return "Past"
    if not isinstance(end, datetime):
        # Without a published end time, keep the last listed calendar day.
        day = (end or start).isoformat()[:10]
        today = now.astimezone(start.tzinfo).date() if isinstance(start, datetime) else now.date()
        if day < today.isoformat():
            return "Past"
    if isinstance(start, datetime):
        started = start <= now
    else:
        started = start <= now.date()
    return "In progress" if started else "Upcoming"


def collect(previous, now, fetch=get):
    xml = ElementTree.fromstring(fetch(ORIGIN + "/sitemap.xml"))
    if xml.tag.rsplit("}", 1)[-1] != "urlset":
        raise ValueError("Expected the published URL sitemap")
    listed = {node.text for node in xml.findall("{*}url/{*}loc") if EDITION.fullmatch(node.text or "")}
    hub = Page(fetch(HUB))
    hub_events = {href for href in hub.links if EDITION.fullmatch(href) and href != HUB + "/new"}
    if not listed or not hub_events or hub.canonical != HUB:
        raise ValueError("Incomplete public calendar discovery; keeping previous exports")
    sources = listed | hub_events
    old = {r["url"]: r for r in previous}
    urls = sorted(sources | old.keys())
    if any(not EDITION.fullmatch(url) for url in urls):
        raise ValueError("Unexpected source URL")
    rows, missing = {}, {}
    def read(url):
        return url, fetch(url)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for url, html in pool.map(read, urls):
            if html is None:
                if url in sources:
                    raise ValueError("Advertised event is unavailable: " + url)
                missing[url] = old[url]
                continue
            row = event(url, html)
            canonical = row["url"]
            if canonical in rows and rows[canonical] != row:
                raise ValueError("Conflicting editions at " + canonical)
            rows[canonical] = row
    active, archive = [], []
    for row in rows.values():
        category = period(row, now)
        if category in ("Upcoming", "In progress"):
            active.append(row)
        else:
            archive.append(dict(row, archive_reason=category))
    for url, row in missing.items():
        if url not in rows:
            archive.append(dict(row, archive_reason="No current public listing"))
    def sort_key(row, field):
        value = row.get(field) or row["start"]
        stamp = parse_stamp(value)
        within_day = stamp.timestamp() if isinstance(stamp, datetime) else float("-inf")
        return value[:10], within_day, row["name"].casefold(), row["url"]
    active.sort(key=lambda row: sort_key(row, "start"))
    archive.sort(key=lambda row: sort_key(row, "end"), reverse=True)
    return active, archive


def cell(value):
    return escape(str(value or "Location to be announced"), quote=False).replace("|", r"\|").replace("[", r"\[").replace("]", r"\]").replace("\n", " ")


def table(rows):
    lines = ["| Event | Date | Location | Series |", "| --- | --- | --- | --- |"]
    for row in rows:
        series = f"[All dates]({row['series_url']})" if row.get("series_url") else ""
        lines.append(f"| [{cell(row['name'])}]({row['url']}) | {row['date']} | {cell(row['location'])} | {series} |")
    return "\n".join(lines)


def calendar_text(value):
    value = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", r"\n")


def fold_calendar_line(line):
    # Fold before a complete UTF-8 character, counting the continuation space.
    parts, part = [], bytearray()
    for character in line:
        encoded = character.encode("utf-8")
        if len(part) + len(encoded) > 75:
            parts.append(bytes(part))
            part = bytearray(b" ")
        part.extend(encoded)
    parts.append(bytes(part))
    return b"\r\n".join(parts)


def calendar_stamp(stamp):
    return stamp.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def calendar_feed(active, now):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MSP Outpost//Events//EN",
             "CALSCALE:GREGORIAN", "NAME:MSP Outpost Events", "X-WR-CALNAME:MSP Outpost Events"]
    omitted = []
    for row in active:
        start = parse_stamp(row["start"])
        end = parse_stamp(row["end"]) if row["end"] else None
        date_span = date.fromisoformat((row["end"] or row["start"])[:10]) - date.fromisoformat(row["start"][:10])
        if not 0 <= date_span.days < MAX_EDITION_DAYS:
            # The source can list only the first and last dates of a session series.
            omitted.append(row)
            continue

        canonical = row["url"]
        # collect() only supplies verified bare canonical edition URLs.
        url = f"{canonical}?{FEED_TRACKING_QUERY}"
        lines.extend(["BEGIN:VEVENT", f"UID:{uuid5(NAMESPACE_URL, canonical)}", f"DTSTAMP:{calendar_stamp(now)}"])
        notes = []
        if isinstance(start, datetime):
            lines.append(f"DTSTART:{calendar_stamp(start)}")
            if isinstance(end, datetime) and end > start:
                lines.append(f"DTEND:{calendar_stamp(end)}")
            else:
                notes.append("End time unavailable. Check the organizer's schedule.")
        else:
            last = end.date() if isinstance(end, datetime) else end or start
            lines.extend([f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
                          f"DTEND;VALUE=DATE:{last + timedelta(days=1):%Y%m%d}"])
            notes.append("Date only. Check the organizer's schedule for times.")

        venue, location = row["venue"], row["location"]
        if venue and location:
            same_place = location.casefold() == venue.casefold()
            within_place = location.casefold().startswith(venue.casefold() + ", ")
            if same_place or within_place:
                venue = None
        location = ", ".join(filter(None, [venue, location]))
        notes.append(f"Event details and registration: {url}")
        lines.extend(["TRANSP:TRANSPARENT", f"SUMMARY:{calendar_text(row['name'])}", f"URL:{url}"])
        if location:
            lines.append(f"LOCATION:{calendar_text(location)}")
        lines.extend(["DESCRIPTION:" + calendar_text("\n".join(notes)), "END:VEVENT"])
    lines.append("END:VCALENDAR")
    return b"\r\n".join(map(fold_calendar_line, lines)) + b"\r\n", omitted


def readme(active, archive, now, omitted=()):
    day = now.strftime("%B %d, %Y").replace(" 0", " ")
    when = now.strftime("%H:%M UTC")
    ongoing = [r for r in active if period(r, now) == "In progress"]
    upcoming = [r for r in active if period(r, now) == "Upcoming"]
    sections = ["# MSP Events", f"Conferences, vendor events and meetups for managed service providers from the [MSP Outpost events calendar]({HUB}).",
                f"Updated {day} at {when}. {len(ongoing)} in progress and {len(upcoming)} upcoming. Each edition links to dates, venue and registration details on MSP Outpost.",
                "[Download upcoming and in-progress events as JSON](events.json) · [Download the dated archive](archive.json)",
                "[Download the curated seven-event Q1 2027 planning shortlist as CSV](q1-2027-shortlist.csv). Organizer sources checked December 3, 2026; confirm current details before booking. This selection is maintained separately from the automatic calendar refresh."]
    sections.extend(["## Subscribe to MSP Outpost Events",
                     f'Copy this URL into your calendar’s subscription settings: `{FEED_URL}`',
                     "In Apple Calendar, use **File → New Calendar Subscription**. In Google Calendar on the web, use **Other calendars → From URL**. In Outlook on the web, use **Add calendar → Subscribe from web**.",
                     "The feed refreshes weekly. Your calendar app controls when updates appear. For a one-time import, open [events.ics](events.ics), choose **Download raw file**, and import it into your calendar.",
                     "The feed includes upcoming and ongoing editions. Entries with only a date appear in the all-day row. Check the event page for the organizer’s schedule. Feed entries leave your availability free."])
    if omitted:
        editions = ", ".join(f"[{cell(row['name'])}]({row['url']})" for row in omitted)
        sections.append(f"Listings with reversed dates or spans longer than a week stay in the tables below. Current omissions from the feed: {editions}.")
    if ongoing:
        sections.extend(["## In progress", table(ongoing)])
    sections.append("## Upcoming events")
    for month in dict.fromkeys(r["start"][:7] for r in upcoming):
        sections.extend(["### " + date.fromisoformat(month + "-01").strftime("%B %Y"),
                         table(r for r in upcoming if r["start"].startswith(month))])
    if not upcoming:
        sections.append("The public calendar currently has no future editions with a published date.")
    recent = [r for r in archive if r["archive_reason"] == "Past"][:10]
    sections.extend(["## Archive", f"The [archive](archive.json) contains {len(archive)} entries, including past published dates and any editions marked postponed, cancelled or no longer listed."])
    if recent:
        sections.extend(["### Most recent past dates", table(recent)])
    sections.extend(["## Data and corrections",
                     "The weekly refresh reads each edition’s public structured data. Timed events use the published UTC offset. An end date without a time stays active through that calendar day. Fully date-only entries use the UTC calendar day. A canonical event URL identifies each edition. A series link appears when the edition publishes one.",
                     "Check the organizer’s current details before booking travel. See [CONTRIBUTING.md](CONTRIBUTING.md) for corrections.",
                     "## License", "Calendar data is available under [CC BY 4.0](LICENSE). Credit [MSP Outpost](https://mspoutpost.com)."])
    return "\n\n".join(sections) + "\n"


def main():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    previous = []
    for name in ("events.json", "archive.json"):
        path = ROOT / name
        if path.exists():
            previous.extend(json.loads(path.read_text(encoding="utf-8")))
    active, archive = collect(previous, now)
    feed, omitted = calendar_feed(active, now)
    for name, rows in (("events.json", active), ("archive.json", archive)):
        (ROOT / name).write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (ROOT / "events.ics").write_bytes(feed)
    (ROOT / "README.md").write_text(readme(active, archive, now, omitted), encoding="utf-8")
    print(f"Published sources yielded {len(active)} active and {len(archive)} archived editions.")


if __name__ == "__main__":
    main()
