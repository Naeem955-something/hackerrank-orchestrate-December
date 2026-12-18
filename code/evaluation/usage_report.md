# Usage report — LLM/API usage

| Item | Value |
|---|---|
| Design | Fully deterministic agent — **no LLM/API is called** (chosen as the best free-cost option; $0 spend, byte-identical reruns) |
| Providers / models used | none |
| LLM calls (total) | 0 |
| Input tokens | 0 |
| Output tokens | 0 |
| Estimated total cost | $0.00 |
| Scored requests processed | 500 |
| Average LLM cost per request | $0.00 |
| Offline cache | `code/cache/manifest.json` records the zero-call run; reruns replay deterministically with no network or API key (`python code/main.py --offline`) |
| Vision | Not used. Creative evidence is text-only: `ads.ad_copy`/`cta` plus `video_segment_metrics` timestamps (the local `dataset/media/` folder is empty, so image inspection is not possible in this checkout regardless of provider) |

Prose (rationales, evidence details, creative references) is generated from deterministic
templates filled with record values — never by a model — so no pending value can be invented
and no figure can drift between runs.
