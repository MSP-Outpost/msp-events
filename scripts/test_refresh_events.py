import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
from uuid import NAMESPACE_URL, uuid5

from refresh_events import FEED_URL, HUB, ORIGIN, calendar_feed, collect, display_date, period, readme

NOW = datetime(2026, 12, 3, 20, tzinfo=timezone.utc)
OLD, NEW, ALIAS = [HUB + "/" + name for name in ("old", "new", "old-spelling")]
SERIES = HUB + "/series/example"


def page(url, start, end, status="Scheduled", series=None):
    obj = {"@type": "Event", "name": "Example edition", "url": url, "startDate": start,
           "endDate": end, "eventStatus": "https://schema.org/Event" + status,
           "eventAttendanceMode": "https://schema.org/OnlineEventAttendanceMode",
           "location": {"@type": "VirtualLocation"}}
    return (f'<link rel="canonical" href="{url}"><script type="application/ld+json">'
            + json.dumps({"@graph": [obj]}) + "</script>"
            + (f'<a href="{series}">All dates</a>' if series else ""))


class Calendar(unittest.TestCase):
    def test_local_dates_and_precise_end(self):
        def category(start, end):
            return period({"start": start, "end": end, "status": "Scheduled"}, NOW)
        self.assertEqual(category("2026-12-03T09:00:00+01:00", "2026-12-03T19:00:00+01:00"), "Past")
        self.assertEqual(category("2026-12-01T09:00:00-05:00", "2026-12-03T22:00:00-05:00"), "In progress")
        self.assertEqual(category("2026-12-03", "2026-12-03"), "In progress")
        self.assertEqual(category("2026-12-04", None), "Upcoming")
        self.assertEqual(category("2026-12-03T10:00:00-08:00", None), "In progress")
        self.assertEqual(period({"start": "2026-12-03T09:00:00-08:00", "end": None, "status": "Scheduled"},
                                datetime(2026, 12, 4, 4, tzinfo=timezone.utc)), "In progress")
        self.assertEqual(display_date("2026-12-31", "2027-01-01"), "Dec 31, 2026 to Jan 1, 2027")

    def test_discovery_archive_and_redirect(self):
        missing = HUB + "/withdrawn"
        previous = [{"url": OLD}, {"url": ALIAS}, {"url": missing, "name": "Withdrawn",
                     "start": "2027-05-01", "end": None}]
        sources = {ORIGIN + "/sitemap.xml":
                   f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{OLD}</loc></url><url><loc>{NEW}</loc></url></urlset>',
                   HUB: f'<link rel="canonical" href="{HUB}"><a href="{OLD}">Old</a>',
                   OLD: page(OLD, "2026-12-01", "2026-12-02"),
                   NEW: page(NEW, "2027-01-10", "2027-01-12", series=SERIES), missing: None}
        sources[ALIAS] = sources[NEW]
        active, history = collect(previous, NOW, sources.__getitem__)
        self.assertEqual([r["url"] for r in active], [NEW])
        self.assertEqual(active[0]["series_url"], SERIES)
        self.assertEqual(active[0]["location"], "Online")
        self.assertEqual({r["url"]: r["archive_reason"] for r in history},
                         {OLD: "Past", missing: "No current public listing"})
        self.assertIn(f"[All dates]({SERIES})", readme(active, history, NOW))
        self.assertNotIn("old-spelling", str(active + history))
        sources[NEW] = page(NEW, "2027-01-10", None, status="Postponed")
        sources[ALIAS] = sources[NEW]
        active, history = collect(previous, NOW, sources.__getitem__)
        self.assertEqual(active, [])
        self.assertIn("Postponed", {r["archive_reason"] for r in history})
        sources[NEW] = None
        with self.assertRaisesRegex(ValueError, "Advertised event is unavailable"):
            collect(previous, NOW, sources.__getitem__)

    def test_calendar_feed(self):
        def row(url, start, end=None, name="Edition"):
            return {"url": url, "start": start, "end": end, "name": name, "venue": None,
                    "location": "São Paulo, BR", "status": "Scheduled", "date": display_date(start, end)}

        name = "É" * 80 + " café, ticket; track\\name\r\nnext"
        timed = row(NEW, "2027-02-02T08:00:00-08:00", "2027-02-02T10:00:00-08:00", name)
        dated = row(HUB + "/dated", "2026-12-31", "2027-01-01")
        mixed = row(HUB + "/mixed", "2027-02-03T12:00:00+01:00", "2027-02-03")
        timed["venue"] = "São Paulo"
        dated["venue"] = "SÃO PAULO, BR"
        mixed["venue"] = "São Paulo Convention Center"
        series = row(HUB + "/series-edition", "2027-02-05", "2027-06-05")
        rows = [timed, dated, mixed, series]
        feed, omitted = calendar_feed(rows, NOW)
        self.assertEqual(omitted, [series])
        self.assertTrue(feed.endswith(b"END:VCALENDAR\r\n"))
        for line in feed.split(b"\r\n"):
            self.assertLessEqual(len(line), 75)
            line.decode("utf-8")
        self.assertNotIn(b"\n", feed.replace(b"\r\n", b""))
        unfolded = feed.replace(b"\r\n ", b"").decode("utf-8")
        self.assertIn(r" café\, ticket\; track\\name\nnext", unfolded)
        self.assertEqual(unfolded.count("LOCATION:São Paulo\\, BR\r\n"), 2)
        self.assertIn(r"LOCATION:São Paulo Convention Center\, São Paulo\, BR", unfolded)
        self.assertIn("DTSTART:20270202T160000Z\r\nDTEND:20270202T180000Z", unfolded)
        self.assertIn("DTSTART;VALUE=DATE:20261231\r\nDTEND;VALUE=DATE:20270102", unfolded)
        self.assertIn("DTSTART:20270203T110000Z\r\nTRANSP:TRANSPARENT", unfolded)
        self.assertNotIn(series["url"], unfolded)
        first_url = next(line.removeprefix("URL:") for line in unfolded.splitlines() if line.startswith("URL:"))
        parsed = urlsplit(first_url)
        self.assertEqual(parsed._replace(query="").geturl(), NEW)
        self.assertEqual(parse_qs(parsed.query), {
            "utm_source": ["msp_events_calendar"],
            "utm_medium": ["referral"],
            "utm_campaign": ["event_subscription"],
        })
        self.assertIn(f"UID:{uuid5(NAMESPACE_URL, NEW)}", unfolded)
        self.assertIn(f"Event details and registration: {first_url}", unfolded)
        self.assertNotIn("utm_", readme(rows, [], NOW, omitted))
        uids = [line for line in feed.splitlines() if line.startswith(b"UID:")]
        refreshed, _ = calendar_feed([dict(timed, name="Renamed"), dated, mixed], NOW + timedelta(days=7))
        self.assertEqual(uids, [line for line in refreshed.splitlines() if line.startswith(b"UID:")])
        self.assertEqual(len(set(uids)), 3)
        self.assertIn(FEED_URL, readme(rows, [], NOW, omitted))
        self.assertIn(series["url"], readme(rows, [], NOW, omitted).split("## Upcoming events")[0])

    def test_rejects_empty_source(self):
        with self.assertRaisesRegex(ValueError, "Incomplete public calendar"):
            collect([], NOW, Mock(side_effect=["<urlset/>", "<main></main>"]))


if __name__ == "__main__":
    unittest.main()
