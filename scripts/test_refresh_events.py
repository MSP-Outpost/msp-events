import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from refresh_events import HUB, ORIGIN, collect, display_date, period, readme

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

    def test_rejects_empty_source(self):
        with self.assertRaisesRegex(ValueError, "Incomplete public calendar"):
            collect([], NOW, Mock(side_effect=["<urlset/>", "<main></main>"]))


if __name__ == "__main__":
    unittest.main()
