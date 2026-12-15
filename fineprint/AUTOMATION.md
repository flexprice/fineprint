# Model catalog and ranking automation

Model discovery is handled by an external scheduled Devin bot, not by a GitHub Actions workflow. The bot should run once per day, inspect models.dev for newly released general-purpose chat models, refresh `web/lib/market-data.json`, validate the result, and open a pull request. The bot only opens the pull request. It does not merge, deploy, or send notifications.

## Recommended bot behavior

Use one scheduled Devin session with a prompt equivalent to:

```text
In the FinePrint repository, check models.dev for newly released general-purpose chat models. Run python3 -m fineprint.market_data to refresh fineprint/web/lib/market-data.json. Compare the refreshed snapshot with the committed snapshot and identify newly ranked rows that contain models.dev metadata. If there are no new models, stop without creating a branch or pull request. If new models exist, run python3 -m unittest fineprint.tests.test_modelsdev fineprint.tests.test_market_data, then run npm ci and npm run build in fineprint/web. If validation passes, create a branch named bot/modelsdev-daily, commit only the generated market data snapshot, and open or update a pull request against main. Do not merge the pull request, deploy the site, send notifications, or push directly to main.
```

The refresh requires no model-provider API key and makes no inference calls. OpenRouter's catalog and website rankings feed are public; its authenticated Data API is not used. The undocumented website feed can change, so the refresh checks source coverage and keeps the last good snapshot if a required source fails. Arena is optional because its public dataset can lag new releases. Every distinct model receives capability, preference, adoption, and an Index from the fixed scoring formula. Moving aliases and routers remain out of the ranking.

The PDF playground's `/extract` endpoint remains separate: it calls a model only when a user submits a scan. The retired `/eval` and `/watch` server routes reject requests; the legacy runner files remain only as code history and for resolving model metadata needed by the scan.

Run one refresh locally:

```sh
python3 -m fineprint.market_data
```

Build a deterministic UI fixture:

```sh
python3 -m fineprint.market_data --offline
```
