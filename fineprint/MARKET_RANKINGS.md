# External model rankings and catalog refresh

The PDF scan stays available as a live extraction demo. Flexprice Model Intelligence presents capability, preference, adoption, and a Flexprice Index for current general-purpose chat models discovered on models.dev and matched with OpenRouter catalog entries. Moving aliases and routers do not have stable ranking entries. The playground picker remains limited to callable OpenRouter models.

## Local setup

Refresh the playground's model list or all ranking metrics from public pages; no OpenRouter API key or model inference is used:

```sh
python3 -m fineprint.market_data --catalog-only
```

Build a deterministic UI preview from the checked-in fixture:

```sh
python3 -m fineprint.market_data --offline
cd fineprint/web && npm run dev
```

For a complete local catalog with preview-only ranking values, refresh the catalog then join the local fixture:

```sh
python3 -m fineprint.market_data --catalog-only
python3 -m fineprint.market_data --offline --catalog fineprint/web/lib/market-data.json
```

Fetch the public ranking pages and catalog, then update `fineprint/web/lib/market-data.json`:

```sh
python3 -m fineprint.market_data
```

The catalog and monthly ranking feed are public. OpenRouter's separate documented Data API requires authentication, so the refresh reads the public rankings feed used by its website. The website feed is undocumented and may change. Arena ratings come from the official public Arena Leaderboard Dataset on Hugging Face. If required source coverage drops below the minimum expected size, the refresh stops and keeps the prior snapshot. Arena is optional because its public dataset can lag new releases; a refresh without Arena records the source warning rather than discarding otherwise complete data. The refresh does not call models or require `OPENROUTER_API_KEY`. models.dev rows immediately appear in the leaderboard with release metadata, while only callable OpenRouter models appear in the scan picker.

## Schedule

An external scheduled Devin bot runs daily, updates this snapshot, and opens or updates the `bot/modelsdev-daily` pull request only when a newly ranked models.dev model appears. It does not merge, deploy, or send notifications. It needs no provider or model-inference secret for public ranking data. Do not invoke `fineprint.watch` or `fineprint.eval` for catalog/ranking updates; they are retired from automatic ranking refreshes. The PDF scan may still use a model call when a user explicitly submits a document.

## Data interpretation

The Flexprice Index uses two formulas. Models with a matched local Flexprice task result use **30% capability + 25% preference + 20% adoption + 25% Flexprice tasks**. Models without a task result use the public-only fallback: **40% capability + 35% preference + 25% adoption**. Capability uses Artificial Analysis when available and otherwise a calibrated model-card feature score. Preference uses OpenRouter request volume and also Arena ratings where available. Adoption uses OpenRouter token volume. Activity is log-scaled; absent usage is zero. models.dev contributes canonical identity, release date, and the 30-day New badge. Model detail pages show the published Artificial Analysis, Arena, OpenRouter, and Flexprice task values beside the normalized inputs used in the composite metrics.

Local task results are read from `fineprint/data/flexprice-tasks.json`. The task composite is `0.35 × accuracy + 0.30 × extraction + 0.20 × convention + 0.15 × max(0, 100 − hallucination) − 0.20 × consistency`, clamped to 0–100 and rounded to one decimal. When at least two models have matched task results, their composites are min-max normalized to 0–100; equal composites normalize to 100. A single matched model keeps its composite. The Index uses this normalized value, not the raw composite. The JSON methodology records both weight sets and the selection rule; each model's `sources.flexprice_tasks` indicates whether task weights apply.

The Index is directional and is not a standalone measure of contract-extraction accuracy. Public ranking refreshes read saved task results without running evaluations. Local fixture metrics are deterministic preview data, not a live source refresh.
