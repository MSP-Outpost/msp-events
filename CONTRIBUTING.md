# Contributing

The [MSP Outpost event calendar](https://mspoutpost.com/community/events) is the source for this directory. For a missing or incorrect edition, open a repository issue with its name, location, dates and the organizer’s event page.

## Refreshing the mirror

The weekly GitHub Actions workflow runs Mondays at 14:17 UTC. A repository maintainer can also run **Refresh the MSP events calendar** from the Actions tab after a correction goes live on MSP Outpost.

The refresh discovers editions on the public sitemap and calendar, follows each public event page, and keeps its canonical link. It also rechecks previously exported editions to handle changes of address and withdrawn listings. Changes to the README and JSON should come from the refresh.

To check a change to the generator locally, run `python3 -B -m unittest discover -s scripts`. To rebuild the exported files from the current public calendar, run `python3 -B scripts/refresh_events.py`. Both commands use Python 3.10 or newer and its standard library.

By contributing, you agree to the [Code of Conduct](CODE_OF_CONDUCT.md) and to license your contribution under [CC BY 4.0](LICENSE).
