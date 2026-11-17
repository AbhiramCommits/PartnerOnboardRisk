# Contributing

This is a self-contained simulation, so changes must keep it runnable offline
with no API key.

## Setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -q
ruff check .
```

## Adding or changing a control

1. Add metadata to `CONTROL_REGISTRY` in `src/partnerrisk/controls.py`.
2. Put deterministic logic in `sql/controls_<name>.sql`; use Python only for
   fuzzy matching, and document the similarity threshold.
3. Seed a matching ground-truth failure in `src/partnerrisk/datagen.py` and map
   the control to a failure type in `src/partnerrisk/config.py`.
4. Add a positive and a clean fixture test in `tests/test_controls.py`.
5. Re-run the pipeline, rebuild the findings pack, and make sure the README's
   measured numbers still match `out/impact_metrics.json`.

## Ground rules

- Keep every random process seeded (42) and every audit timestamp deterministic.
- Do not put `print()` in library code; use `logging` and the script CLIs.
- Do not send real partner data, real sanctions lists or API keys into the repo.
- Update `docs/assumptions.md` whenever an effort or rate assumption changes.
