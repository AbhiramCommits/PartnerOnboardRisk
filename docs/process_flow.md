# Process flow: as-is versus to-be

The lifecycle is the same in both pictures: a partner is onboarded, orders
devices, is invoiced, and either pays or enters collections. What changes is
where the risk checks sit and who performs them.

## As-is (manual sampling)

A reviewer looks at a 20% sample of partners, checks documents and access by
hand, and rarely has time to revisit the whole population. Failures outside the
sample are invisible until a payment, audit or dispute surfaces them.

```mermaid
flowchart TD
    A[Partner submits onboarding pack] --> B[Analyst checks documents manually]
    B --> C{Document pack complete?}
    C -- No --> C1[Email partner for missing documents]
    C1 --> A
    C -- Yes --> D[Manual duplicate and watchlist search]
    D --> E[Order created in ORDER_PORTAL]
    E --> F[Manager approves order]
    F --> G[Invoice raised in INVOICE_HUB]
    G --> H{Invoice paid within terms?}
    H -- Yes --> I[Account current]
    H -- No --> J[Collections follow-up]
    I --> K[Ad-hoc access review, if time]
    J --> K
    K --> L[Sample-based spot check of 20% of partners]
    L --> M[Findings handled out of band]
```

## To-be (automated controls with a human exception loop)

Every partner is checked at every lifecycle stage. Deterministic checks run in
SQL against the warehouse; fuzzy checks (sanctions, name agreement) run in
Python. Any item that cannot be auto-accepted, and every high-risk signal, goes
to a reviewer with cited evidence. The reviewer's decision is appended to the
same audit log as the automated decision.

```mermaid
flowchart TD
    subgraph Onboarding
        A[Partner submits five onboarding documents] --> B[LLM or stub extraction]
        B --> C1[CTRL_DOC_MISSING and CTRL_DOC_EXPIRED]
        B --> C2[CTRL_NAME_MISMATCH]
        C1 --> C3[CTRL_DUPLICATE_ENTITY]
        C2 --> C3
        C3 --> C4[CTRL_SANCTIONS]
    end

    subgraph Ordering
        E[Order created in ORDER_PORTAL] --> C5[CTRL_SOD_CONFLICT]
        C5 --> C6[CTRL_DORMANT_ACCESS]
    end

    subgraph Invoicing
        F[Invoice raised in INVOICE_HUB] --> G{Paid within terms?}
    end

    subgraph Collections
        G -- No --> C7[CTRL_COLLECTIONS_RISK]
        G -- Yes --> H[Account current]
    end

    C4 --> R{All checks pass with confidence?}
    C5 --> R
    C6 --> R
    C7 --> R
    R -- Yes --> AUTO[AUTO_ACCEPT recorded in audit log]
    R -- No --> Q[Human-review exception queue with evidence]
    Q --> HR[Reviewer decision: accept, reject or escalate]
    HR --> LOG[Append-only audit log]
    AUTO --> LOG
    LOG --> REG[Risk register and findings pack]
    HR --> REG

    X[Seeded ground truth] --> IMPACT[Baseline vs automated impact]
    REG --> IMPACT
    IMPACT --> REVIEW[Executive review and control tuning]
    REVIEW -. threshold and rule updates .-> R
```

## Where each control sits

| Lifecycle stage | Control | Check type |
|---|---|---|
| Onboarding | CTRL_DOC_MISSING | Automated + human review |
| Onboarding | CTRL_DOC_EXPIRED | Automated |
| Onboarding | CTRL_NAME_MISMATCH | Automated + human review |
| Onboarding | CTRL_DUPLICATE_ENTITY | Automated + human review |
| Onboarding | CTRL_SANCTIONS | Automated + human review |
| Ordering | CTRL_SOD_CONFLICT | Automated |
| Ordering | CTRL_DORMANT_ACCESS | Automated |
| Collections | CTRL_COLLECTIONS_RISK | Automated |

The visual diagram is embedded above in Mermaid; GitHub and most Markdown
renderers display it without extra tooling.
