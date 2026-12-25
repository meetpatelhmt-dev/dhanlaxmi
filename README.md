# Dhanlaxmi Sales & Collection · V60 staging

This directory contains the Hostinger app and its separate Windows office connector. The existing Buy/Sell application remains at repository root. Keep this branch private. Deploy only this directory to an isolated test location.

- For cloud setup and migration checks, read [Cloud.txt](Cloud.txt). The staging entry point is [cloud_start.py](app/cloud_start.py). Use a separate test database and credentials.
- For the Windows connector, read [Office.txt](Office.txt). Use Open_Connector.bat on the office server. Only an authorised Admin starts Sync Latest Data manually. Tally access is read-only.
- For business rules, see [PERFORMANCE.txt](PERFORMANCE.txt). The V59 README.txt and launcher.py are historical local references.
- Run the offline checks from this directory with `python -B -m unittest discover -s tests` using Python 3.11 or later.

This private source includes company-specific reconciliation rules and reference matches. Keep credentials, pairing keys, database files, photos, backups and generated reports outside source control. Live financial reconciliation, deployment, device testing and store submissions remain pending.
# dhanlaxmi
# dhanlaxmi
