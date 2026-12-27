# PartnerOnboardRisk

PartnerOnboardRisk checks telecom dealers for risk, from their first documents to unpaid invoices. It runs eight controls on
every dealer, such as missing documents, sanctioned names and duplicate records, and sends unclear cases to a person.
Each decision goes into an audit log.

All dealers, documents and the watchlist are made up. The document model runs on DeepSeek's API, the rest on a laptop.

![Reviewer dashboard](docs/screenshots/dashboard.png)

## Results

### Reading documents: rules and model

Both extractors read the same 1,200 documents (1,032 readable). I ran them on two versions: as my generator writes them,
and with the same facts in a different wording, such as "Valid through March 9, 2028" for "Expiry date: 2028-03-09".

| | Rules, generated | Model, generated | Rules, reworded | Model, reworded |
|---|---:|---:|---:|---:|
| Legal name right | 100.0% | 100.0% | 0.0% | 100.0% |
| Tax ID right | 100.0% | 100.0% | 0.0% | 100.0% |
| Expiry date right | 100.0% | 100.0% | 0.0% | 100.0% |
| Signature right | 100.0% | 100.0% | 9.6% | 99.5% |
| Name mismatches found | 24 of 24 | 24 of 24 | 0 of 24 | 24 of 24 |
| False name alarms | 0 | 0 | 0 | 0 |
| Documents sent to review | 93 | 101 | 1058 | 246 |

The rules were written for the generator's own templates, so 100% there proves little. On the other wording they read
nothing. They fail safely, though: those documents go to a person instead of being accepted. The model read both
versions. Its 2 signature errors were signed agreements that it marked as unsigned.

The model (`deepseek-flash`) took 0.6 s per document (median) and cost $0.06 per 1,000 documents. The run counts how often the model
fails and the rules step in, and that was 0 times. Neither extractor invented a value for the 26 unreadable scans.

Only one of the eight controls, the name check, uses the extracted text. The others use the database.

Source: `results/extraction.json`, and every model answer in `results/model_answers_*.csv`.

### All controls against a 20% sample

The generator plants 304 known problems (dealer and problem type) among 240 dealers. The sample is a simulated manual check
of 48 dealers.

| | Manual 20% sample (simulated) | All controls |
|---|---:|---:|
| Problems found | 44 of 304 | 304 of 304 |
| False alarms | 5 | 0 |
| Reviewer minutes | 3,108 | 653 |

**The minutes and the manual catch rates are assumptions**, listed in [docs/assumptions.md](docs/assumptions.md). I did
not time any reviewer. Finding every problem is also expected here, because I planted them with the same rules that the
controls check. It shows that the controls work, not how they would do on real dealers.

Source: `results/impact_metrics.json`. CI checks that a new run gives the same file.

## Validated and not validated

Validated:
- Both extractors on both document versions.
- All eight controls, the review rules and the audit log, on the generated data.

Not validated:
- Real dealers, real PDFs or scans. There is no OCR.
- A real sanctions list. `data/watchlist.csv` has 40 invented names.
- The Lambda function on AWS. I only ran it locally.
- Any time saved in practice.

## Controls

| Control | Title | Domain | Stage | Check type | Findings |
|---|---|---|---|---|---:|
| CTRL_DOC_MISSING | Required onboarding documents present | Documentation | Onboarding | Automated + human review | 142 |
| CTRL_DOC_EXPIRED | Onboarding documents unexpired | Documentation | Onboarding | Automated | 55 |
| CTRL_NAME_MISMATCH | Document legal name agrees with partner master | Vendor Integrity | Onboarding | Automated + human review | 24 |
| CTRL_DUPLICATE_ENTITY | No duplicate partner entity | Vendor Integrity | Onboarding | Automated + human review | 32 |
| CTRL_SANCTIONS | Sanctions and watchlist screening | Vendor Integrity | Onboarding | Automated + human review | 14 |
| CTRL_SOD_CONFLICT | Segregation of duties in ordering | Access | Ordering | Automated | 49 |
| CTRL_DORMANT_ACCESS | No dormant active access | Access | Ordering | Automated | 18 |
| CTRL_COLLECTIONS_RISK | Concentrated overdue receivables | Financial | Collections | Automated | 24 |

## How it works

```
src/partnerrisk/
  config.py        frozen settings: seed, failure rates, risk weights, stated assumptions
  datagen.py       synthetic lifecycle + seeded_failures ground truth
  db.py            SQLite warehouse build and query helpers
  textutil.py      name normalisation and SequenceMatcher similarity
  screening.py     sanctions screening and duplicate-entity pairs
  extract.py       rule-based extractor, and a model extractor that falls back to it
  reworded.py      the same documents in another wording, for the comparison
  review.py        disposition routing, exception queue, JSONL audit log
  controls.py      control registry, SQL controls, fuzzy Python checks
  scoring.py       composite 0-100 risk score, tiers, risk register
  impact.py        manual-sample baseline vs automated impact model
  pipeline.py      single orchestrator for every stage
  findings_pack.py control matrix, Excel workbook, executive slides
  lambda_handler.py plain lambda_handler(event, context), no boto3 at import
app/dashboard.py   Streamlit reviewer dashboard
sql/               schema.sql + one SQL file per deterministic control
scripts/           CLI entry points and run_all/reproduce helpers
tests/             unit, fixture, and end-to-end tests
```

```mermaid
flowchart LR
    A["datagen<br/>240 partners<br/>1,200 documents"] --> B[("SQLite warehouse<br/>sql/schema.sql")]
    B --> C["extraction<br/>stub or LLM + fallback"]
    C --> D["review routing<br/>auto-accept / auto-reject / human queue"]
    D --> AUD["append-only audit log<br/>1,558 decisions"]
    B --> E["SQL + Python controls<br/>8 checkpoints"]
    E --> AUD
    E --> F["risk scoring<br/>0-100 + tier"]
    F --> G["impact analysis<br/>recall, minutes, cycle time"]
    G --> H["findings pack<br/>control matrix, xlsx, pptx"]
    F --> I["Streamlit dashboard"]
    H --> I
```

More: [process flow](docs/process_flow.md), [control descriptions](docs/control_narrative.md).

## How to run

You need Python 3.11.

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python scripts/run_pipeline.py --fresh      # everything, offline, with the rules
python scripts/build_findings_pack.py       # Excel workbook and slides
streamlit run app/dashboard.py              # dashboard
ruff check . && pytest -q
```

To read the documents with a model:

```bash
export OPENAI_API_KEY=...
export OPENAI_BASE_URL=https://api.deepseek.com OPENAI_MODEL=deepseek-flash
python scripts/run_pipeline.py --fresh --extractor llm
python scripts/compare_extractors.py        # the first table, about $0.15
```

## Limitations

- I wrote the reworded documents too: one other layout per document type. Real ones vary much more.
- The model gives its own confidence, and I did not check how well it matches its errors.
- The model sends more documents to review than the rules do on the generated set (101 and 93), without finding more.
- One SQLite file and local files. There is no login on the dashboard.

## What I learned

- TODO
- TODO
- TODO
