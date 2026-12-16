# Model catalog and ranking refresh

`python3 -m fineprint.market_data` discovers current general-purpose chat models on models.dev, combines them with the public ranking sources, and updates `web/lib/market-data.json`. It only writes that file. It does not commit, deploy, or send notifications.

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
