# PartnerOnboardRisk

A telecom dealer moves through four stages: it is **onboarded**, it **orders**
devices, it is **invoiced**, and it either **pays or enters collections**. Risk
and compliance failures hide at every one of those hand-offs — a missing
document, a duplicate vendor record, a sanctioned name, one person creating and
approving the same order, dormant system access, or an overdue balance nobody is
watching.

PartnerOnboardRisk simulates that lifecycle with a synthetic partner population,
plants a known set of control failures, and then runs automated checks over 100%
of partners. High-risk and ambiguous cases go to a human-review queue with cited
evidence, every automated and human decision lands in an append-only audit log,
and the project quantifies what changes versus the current 20% manual sample: how
many failures are caught, how many reviewer minutes are saved, and how much the
cycle time falls.

Everything runs offline. The default document extractor is a deterministic
rule-based `StubExtractor`; an OpenAI-compatible LLM is optional and always falls
back to the stub.

![Reviewer dashboard](docs/screenshots/dashboard.png)

## Architecture

```
src/partnerrisk/
  config.py        frozen settings: seed, failure rates, risk weights, stated assumptions
  datagen.py       synthetic lifecycle + seeded_failures ground truth
  db.py            SQLite warehouse build and query helpers
  textutil.py      name normalisation and SequenceMatcher similarity
  screening.py     sanctions screening and duplicate-entity pairs
  extract.py       StubExtractor / optional LLMExtractor with fallback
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

The control job has a serverless boundary: `partnerrisk.lambda_handler.lambda_handler`
takes `{"control_ids": [...], "partner_ids": [...]}` (both optional), opens the
warehouse, runs the requested controls, appends audit entries, and returns
`{"statusCode": 200, "findings": N, "by_control": {...}, "duration_ms": X}`. It
imports no AWS SDK at module load; `scripts/invoke_lambda_local.py` invokes the
same function locally.

Further reading: [process flow](docs/process_flow.md) (as-is vs to-be Mermaid
diagram with the exception loop), [control narrative](docs/control_narrative.md)
(each control in business language), [assumptions](docs/assumptions.md) (every
rate and minute value, marked measured or stated).

## How to run

Requires Python 3.11.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# The one command a reviewer runs: everything through the impact report
python scripts/run_pipeline.py --fresh

# Reviewer findings pack: control matrix, Excel workbook, PowerPoint
python scripts/build_findings_pack.py

# Reviewer dashboard (loads out/*.csv and out/*.json, never regenerates data)
streamlit run app/dashboard.py

# Quality gate
ruff check .
pytest -q
pytest -q --cov=src/partnerrisk --cov-report=term-missing
```

`bash scripts/run_all.sh` (or `make all`) runs lint, tests, the pipeline and the
findings pack in order. `bash scripts/reproduce.sh` goes from a clean checkout to
every artifact and prints the headline metrics.

**Offline by default.** `--extractor stub` needs no network or API key. To use an
OpenAI-compatible model:

```bash
export OPENAI_API_KEY=...
# optional: export OPENAI_BASE_URL=... and OPENAI_MODEL=...
python scripts/run_pipeline.py --fresh --extractor llm
```

Any LLM error, timeout or malformed JSON falls back to the stub after retries, so
the pipeline still completes. CI runs with no API key.

## Controls implemented

Each control writes a finding with structured evidence and a human-readable
evidence sentence. Findings counts below are from this run (240 partners).

| Control | Title | Domain | Stage | Check type | Findings |
|---|---|---|---|---:|
| CTRL_DOC_MISSING | Required onboarding documents present | Documentation | Onboarding | Automated + human review | 142 |
| CTRL_DOC_EXPIRED | Onboarding documents unexpired | Documentation | Onboarding | Automated | 55 |
| CTRL_NAME_MISMATCH | Document legal name agrees with partner master | Vendor Integrity | Onboarding | Automated + human review | 24 |
| CTRL_DUPLICATE_ENTITY | No duplicate partner entity | Vendor Integrity | Onboarding | Automated + human review | 32 |
| CTRL_SANCTIONS | Sanctions and watchlist screening | Vendor Integrity | Onboarding | Automated + human review | 14 |
| CTRL_SOD_CONFLICT | Segregation of duties in ordering | Access | Ordering | Automated | 49 |
| CTRL_DORMANT_ACCESS | No dormant active access | Access | Ordering | Automated | 18 |
| CTRL_COLLECTIONS_RISK | Concentrated overdue receivables | Financial | Collections | Automated | 24 |

Risk tiers partition the population as **Critical 15, High 18, Medium 164, Low
43**. The full control matrix with objectives, frequency, data source and owner
role is written to `out/control_matrix.xlsx` and `out/control_matrix.md`, and is
also a tab in `out/findings_pack.xlsx`.

## Results

I produced every figure below by running the pipeline. Recall and precision are
measured against the failures I seeded into the data.

**Scope processed:** 240 partners, 1,200 onboarding documents, 820 orders, 820
invoices and 415 access grants. **358 seeded failure records** collapse to
**304 distinct (partner, failure type) pairs**; multiple missing documents on one
partner are one control failure, which is the level a control either catches or
does not.

### Seeded control failures

| Failure type | Seeded records |
|---|---:|
| MISSING_DOC | 142 |
| EXPIRED_DOC | 55 |
| SOD_CONFLICT | 49 |
| DUPLICATE_ENTITY | 32 |
| NAME_MISMATCH | 24 |
| COLLECTIONS_RISK | 24 |
| DORMANT_ACCESS | 18 |
| SANCTIONS_HIT | 14 |
| **Total** | **358** |

### Baseline versus automated

The baseline is a **20% manual sample (48 of 240 partners)**. Per-artifact
assumptions, stated not measured: **8 minutes per document**, **5 minutes per
access grant**, **10 minutes per duplicate check**, **6 minutes per SOD check**,
**6 productive hours per business day**, and a 15% chance per sampled partner of
an unfounded follow-up query. Human catch rates inside the sample range from 0.60
(duplicate) to 0.90 (sanctions). The automated path covers 100% of partners and
gives people only the **93-item exception queue at 7 minutes per item**, plus a
stated **2-minute batch runtime**. All values live in `src/partnerrisk/config.py`
and are documented in [docs/assumptions.md](docs/assumptions.md).

| Metric | Manual 20% sample | Automated + human queue |
|---|---:|---:|
| Detection recall | **14.5%** (44 / 304) | **100.0%** (304 / 304) |
| Precision | **89.8%** | **100.0%** |
| Failures detected | 44 | 304 |
| False positives | 5 | 0 |
| Reviewer minutes | 3,108 | 653 |
| Minutes per partner | 64.75 | 2.72 |
| Cycle days per partner | 0.180 | 0.006 |

**Headline numbers from this run**

- **260 seeded failures** caught by automation that the 20% sample missed, across
  **173 partners**.
- **2,455 manual review minutes saved**, a **79.0%** reduction (3,108 → 653).
- **96.8% cycle-time reduction** (0.180 → 0.006 business days per partner).
- **93 exception-queue items** — **38.8% of the partner population**, or
  **7.8% of all documents**. Reviewers handle 93 evidence-backed documents
  instead of manually reading 240 documents and 84 access grants.
- **1,558 audit-log entries**: 1,200 extraction decisions + 358 control findings,
  sequential and gap-free (`verify_audit_log`).
- **61 tests**, **94% statement coverage** on `src/partnerrisk` measured with
  `pytest --cov=src/partnerrisk --cov-report=term-missing`.

Real output files: `out/impact_metrics.json`, `out/impact_summary.md`,
`out/risk_register.csv`, `out/exception_queue.csv`, `out/audit_log.jsonl`,
`out/control_matrix.xlsx|md`, `out/findings_pack.xlsx`,
`out/executive_summary.pptx`.

## Recommendations

1. **Check every partner, not a sample.**
   *Problem:* sampling 48 of 240 partners found only 14.5% of seeded failures,
   leaving 260 undetected across 173 partners.
   *Recommendation:* run all eight controls daily on 100% of partners with the
   same evidence capture.
   *Expected impact:* recall rises to 100% (+85.5 points) and precision reaches
   100%.
2. **Route only exceptions to people.**
   *Problem:* manual artifact review consumed 3,108 minutes per cycle and still
   covered only a sample.
   *Recommendation:* send sanctions, duplicate, name-mismatch and unreadable
   documents to a queue with evidence and a suggested action, and auto-accept the
   rest.
   *Expected impact:* reviewer effort falls to 653 minutes, saving 2,455 minutes
   (79.0%), with a 93-item queue.
3. **Make the control run auditable and always-on.**
   *Problem:* manual sampling takes 0.180 business days per partner on average,
   so risk decisions lag the lifecycle.
   *Recommendation:* deploy the same control run as a scheduled Lambda-style job
   and record every automated and human decision in the append-only audit log.
   *Expected impact:* cycle time falls 96.8% to 0.006 business days per partner,
   with 1,558 auditable decisions in this run.

## Limitations and next steps

- **Synthetic data.** Partners, tax ids, documents, orders and invoices are
  fabricated. The failure rates are simulation choices, not observations of any
  telecom operator.
- **Fabricated watchlist.** `data/watchlist.csv` contains 40 invented names and
  is explicitly not a sanctions list. A real deployment must integrate a licensed
  screening provider and a real entity-resolution service.
- **Stated, not measured, effort assumptions.** The 8/5/10/6-minute review
  values, human catch rates and 7-minute exception handling are process models.
  They should be replaced with time-and-motion data before quoting a business
  case.
- **Optimistic precision.** Every planted failure is labelled, so the automated
  precision of 100% reflects a controlled simulation. Real data has unlabelled
  failures, duplicate noise and false positives; expect lower precision.
- **Text extraction is regex-first.** The stub handles the generated document
  templates. Real PDFs, scans and OCR would need a document pipeline; the
  illegible-document path currently routes to review rather than attempting OCR.
- **SQLite and local files.** The warehouse is a single SQLite file and the
  Lambda boundary reads local paths. A production deployment needs a cloud
  warehouse, object storage, secrets management, authentication and role-based
  access on the dashboard.
- **Next steps:** replay real onboarding documents, calibrate thresholds against
  reviewer decisions, add a reviewer-feedback loop that updates rule weights,
  add monitoring for control drift, and schedule the Lambda job with alerting on
  queue growth and sanctions hits.
