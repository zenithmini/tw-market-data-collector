# Taiwan market data collector — validation pilot

Standalone public-source downloader for TWSE and TPEx daily close reports. No trading strategy, private repository history, Cloudflare account credentials, or private endpoints are included. The trial reports only aggregate date/count/checksum results; it does not publish raw prices, upload workflow artifacts, write KV, or deploy anything.

- Python standard library only (3.10+).
- Three attempts per transient request with timeout and bounded backoff; TPEx historical report first, official OpenAPI fallback only for the requested date.
- Taipei trading calendar, completed session cutoff at 18:00, explicit holiday override (`DATA_CENTER_CLOSED_DATES`), both markets/date validation, 1,000 TWSE / 700 TPEx minimum distinct valid records, OHLC and duplicate checks.
- Optional local-only output: normalized snapshot, version 2 manifest, compatible TPEx import file. The output directory should be excluded from version control and never copied into the public repository.
- GitHub Actions validates both markets on weekdays at 20:17 Taipei time, or on manual dispatch / push to main. This observation period does not upload quotes or write to the production data center. The trading calendar resolves holidays to the latest completed session. A private ingestion integration with independent write-only authorization can follow separately after validation.

```sh
python3 -m unittest discover -s tests -v
python3 collector.py
python3 collector.py --date 2026-12-18 --output-dir output
```

Exchange calendars are based on the official TWSE schedules for 2026 and 2027; check exceptional closures and refresh annually. This is a data integrity check, not financial advice. Review exchange terms before any redistribution.
