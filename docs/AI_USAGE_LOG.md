# AI Usage Log

Documents mistakes or edge-case oversights caught during testing and how they were fixed generally in `src/`.

## Iteration 1 Fixes
- **Mistake 1 (Mock pricing fallback)**: `PricingConfig.compute_cost()` applied default live LLM pricing to custom `mock-*` provider names not explicitly listed in `config/pricing.yaml`, masking token-limit testing behind premature cost-limit triggers. Fixed by routing unconfigured `mock*` model names to `models.mock` ($0.0) while preserving explicit `pricing.yaml` overrides.
- **Mistake 2 (Static scan false-positive in comments)**: Mentioned `labels.json` and a specific document ID in module docstrings/comments, which violated the static anti-hardcoding scanner. Fixed by keeping comments/docstrings generic.
- **Mistake 3 (Test fixture encoding assumption)**: While authoring `E28` before freeze, `.encode("latin-1")` was called on `DOC-001.txt` text containing en-dash `\u2013`. Documented in `docs/TEST_DISPUTES.md` per Rule 3 & Rule 6 without modifying the frozen test.
