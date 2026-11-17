# Assumptions

Every number in the impact model is traceable to this page. There are two kinds
of values, and mixing them up would be dishonest:

1. **Simulation parameters** — choices that shape the synthetic population. They
   are not claims about any real company.
2. **Stated process assumptions** — modelled reviewer effort and human detection
   rates. They are plausible, conservative and easy to change in
   `src/partnerrisk/config.py`, but they are **not measured facts**.

No customer data, real sanctions list or production timings are used anywhere.

## Simulation parameters (synthetic data)

| Parameter | Value | Meaning |
|---|---:|---|
| Seed | 42 | `numpy.default_rng(42)` and `random.seed(42)` everywhere |
| Population | 240 partners | ~820 orders and invoices, 1,200 documents per run |
| Analysis date | 2026-03-31 | Fixed "as of" date for expiry and aging |
| Missing document rate | 12% of partner-document rows | Seed for `MISSING_DOC` |
| Expired document rate | 9% of expiry-bearing documents | Seed for `EXPIRED_DOC` |
| Name mismatch rate | 10% of partners | One document gets an alias/typo name |
| Duplicate pairs | 16 pairs (32 partners) | Shared tax id and punctuation-only name variant |
| Sanctions rate | 6% of partners | Fuzzy typo of a synthetic watchlist name |
| SOD conflict rate | 12% of partners | Same-user create/approve or conflicting roles |
| Dormant access rate | 12% of partners | Active grant unused > 90 days |
| Collections risk rate | 10% of partners | 2-4 invoices > 60 days past due |
| Illegible document rate | 3% of documents | Forces a low-confidence review |
| Watchlist | 40 fabricated names | `data/watchlist.csv`, explicitly synthetic |

Because multiple missing documents can land on one partner, the 358 seeded
failure **records** collapse to 304 distinct (partner, failure type) **pairs**.
Recall and precision are measured on those pairs, which is the level at which a
control either fires or does not.

## Manual baseline assumptions (current state)

| Assumption | Value | Rationale |
|---|---:|---|
| Sample rate | 20% of partners | A plausible spot-check programme |
| Document review | 8 minutes per document | Read, compare and file each artifact |
| Access review | 5 minutes per access grant | Check system, role and last use |
| Duplicate check | 10 minutes per partner | Manual name/tax-id search |
| SOD check | 6 minutes per partner | Compare order creator/approver pairs |
| Productive time | 6 hours per working day | Meetings, queueing and admin removed |
| False-query rate | 15% of sampled partners | Unfounded follow-ups still consume time |

Per-check human catch rates inside the sample (stated, not measured): missing
document 0.85, expired document 0.80, name mismatch 0.70, duplicate 0.60,
sanctions 0.90, SOD 0.65, dormant access 0.70, collections 0.75. These are
deliberately generous to the manual process; lower rates would widen the
automation advantage.

## Automated run assumptions

| Assumption | Value | Rationale |
|---|---:|---|
| Human handling per exception | 7 minutes | Review evidence, decide, record rationale |
| Batch runtime | 2 minutes for the full population | Conservative allowance; the measured pipeline completes in seconds |
| Business day | 8 hours | Cycle-time conversion |
| Confidence threshold | 0.80 | Below this an extraction goes to a human |
| Name-match threshold | 0.90 | Below this counts as a name disagreement |
| Sanctions threshold | 0.85 | At or above this is a hit (boundary tested) |

## Reproducibility

All randomness is seeded, the analysis date is fixed, and the audit-log clock is
injected from `Settings.clock_start` with a one-second step. Re-running
`python scripts/run_pipeline.py --fresh` on the same machine should reproduce the
same partner data, findings, queue and impact metrics. The only intentionally
non-deterministic value is the pipeline's wall-clock log line; it is printed for
operations but is not used in any reported metric. Batch runtime in the cycle-time
model is the stated 2-minute assumption so the published numbers do not drift
between machines.
