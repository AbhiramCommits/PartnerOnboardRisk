"""Streamlit reviewer dashboard.

Run with ``streamlit run app/dashboard.py`` after the pipeline and findings pack.
The app is deliberately read-only over ``out/`` artifacts, except for a reviewer
decision, which appends to the same audit log the automation writes to.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from partnerrisk.config import get_settings  # noqa: E402
from partnerrisk.review import record_review_decision  # noqa: E402

st.set_page_config(
    page_title="PartnerOnboardRisk",
    page_icon="🛡️",
    layout="wide",
)

settings = get_settings()
requirements = {
    "impact metrics": settings.impact_json_path,
    "risk register": settings.risk_register_path,
    "findings": settings.findings_path,
    "exception queue": settings.exception_queue_path,
    "partner master": settings.data_dir / "partners.csv",
}
missing = [name for name, path in requirements.items() if not path.exists()]
if missing:
    st.error(
        "Missing artifacts: "
        + ", ".join(missing)
        + ". Run `python scripts/run_pipeline.py --fresh` and "
        "`python scripts/build_findings_pack.py` first."
    )
    st.stop()

metrics = json.loads(settings.impact_json_path.read_text(encoding="utf-8"))
register = pd.read_csv(settings.risk_register_path)
findings = pd.read_csv(settings.findings_path)
queue = pd.read_csv(settings.exception_queue_path)
partners = pd.read_csv(settings.data_dir / "partners.csv")

register = register.merge(partners[["partner_id", "region"]], on="partner_id", how="left")
if "region" in queue.columns:
    queue = queue.drop(columns=["region"])
queue = queue.merge(register[["partner_id", "region", "risk_tier"]], on="partner_id", how="left")

st.title("PartnerOnboardRisk")
st.caption(
    "Synthetic telecom dealer lifecycle: onboarding, ordering, invoicing, collections. "
    f"Analysis date {metrics.get('analysis_date')} · seed {metrics.get('seed')}."
)

# ---------------------------------------------------------------- sidebar
st.sidebar.header("Filters")
channels = sorted(register["channel"].dropna().unique())
regions = sorted(register["region"].dropna().unique())
tiers = ["Critical", "High", "Medium", "Low"]

selected_channels = st.sidebar.multiselect("Channel", channels, default=channels)
selected_regions = st.sidebar.multiselect("Region", regions, default=regions)
selected_tiers = st.sidebar.multiselect("Risk tier", tiers, default=tiers)

mask = (
    register["channel"].isin(selected_channels)
    & register["region"].isin(selected_regions)
    & register["risk_tier"].isin(selected_tiers)
)
filtered_register = register[mask].copy()
filtered_queue = queue[queue["partner_id"].isin(filtered_register["partner_id"])].copy()

st.sidebar.metric("Partners shown", len(filtered_register))
st.sidebar.metric("Queue items shown", len(filtered_queue))
st.sidebar.caption(
    "Artifacts are read from out/. The dashboard never regenerates data; "
    "run the pipeline to refresh."
)

tab_exec, tab_register, tab_queue, tab_matrix = st.tabs(
    ["Executive summary", "Risk register", "Exception queue", "Control matrix"]
)

# ---------------------------------------------------------------- executive
with tab_exec:
    baseline = metrics["baseline"]
    automated = metrics["automated"]

    first_row = st.columns(4)
    first_row[0].metric(
        "Automated recall",
        f"{automated['recall'] * 100:.1f}%",
        f"+{metrics['recall_gain_pct_points']:.1f} pts vs manual",
    )
    first_row[1].metric("Automated precision", f"{automated['precision'] * 100:.1f}%")
    first_row[2].metric("Failures sample missed", f"{metrics['exceptions_caught_manual_missed']:,}")
    first_row[3].metric("Reviewer minutes saved", f"{metrics['manual_review_minutes_saved']:,.0f}")

    second_row = st.columns(4)
    second_row[0].metric("Minutes saved %", f"{metrics['manual_review_minutes_saved_pct']:.1f}%")
    second_row[1].metric("Cycle-time reduction", f"{metrics['cycle_time_reduction_pct']:.1f}%")
    second_row[2].metric(
        "Queue items",
        f"{metrics['exception_queue_size']:,}",
        f"{metrics['exception_queue_pct_of_population']:.1f}% of partners",
    )
    second_row[3].metric("Audit log entries", f"{metrics.get('audit_entries', 0):,}")

    st.subheader("Baseline versus automated")
    comparison = pd.DataFrame(
        {
            "Metric": [
                "Recall",
                "Precision",
                "Detected failures",
                "False positives",
                "Reviewer minutes",
                "Minutes per partner",
                "Cycle days per partner",
            ],
            "Manual 20% sample": [
                f"{baseline['recall'] * 100:.1f}%",
                f"{baseline['precision'] * 100:.1f}%",
                str(baseline["detected"]),
                str(baseline["false_positives"]),
                f"{baseline['total_minutes']:,.0f}",
                f"{baseline['minutes_per_partner']:.2f}",
                f"{baseline['cycle_days_per_partner']:.3f}",
            ],
            "Automated + human queue": [
                f"{automated['recall'] * 100:.1f}%",
                f"{automated['precision'] * 100:.1f}%",
                str(automated["detected"]),
                str(automated["false_positives"]),
                f"{automated['total_minutes']:,.0f}",
                f"{automated['minutes_per_partner']:.2f}",
                f"{automated['cycle_days_per_partner']:.3f}",
            ],
        }
    )
    st.dataframe(comparison, use_container_width=True, hide_index=True)
    st.caption(
        "Recall is measured against seeded ground truth collapsed to distinct "
        "(partner, failure type) pairs. Minute assumptions are stated process "
        "assumptions, not measured facts — see docs/assumptions.md."
    )

# ---------------------------------------------------------------- register
with tab_register:
    st.subheader("Ranked risk register")
    st.caption(
        f"{len(filtered_register)} of {len(register)} partners after filters. "
        "Click a partner below for its findings and cited evidence."
    )
    display_columns = [
        "partner_id",
        "legal_name",
        "channel",
        "region",
        "risk_score",
        "risk_tier",
        "finding_count",
        "top_control_ids",
    ]
    available = [column for column in display_columns if column in filtered_register.columns]
    st.dataframe(
        filtered_register[available],
        use_container_width=True,
        hide_index=True,
        height=360,
    )

    if filtered_register.empty:
        st.info("No partners match the current filters.")
    else:
        options = filtered_register["partner_id"].tolist()
        partner_id = st.selectbox(
            "Drill into a partner",
            options,
            format_func=lambda pid: (
                f"{pid} — "
                + str(
                    filtered_register.loc[
                        filtered_register["partner_id"] == pid, "legal_name"
                    ].iloc[0]
                )
            ),
        )
        row = filtered_register[filtered_register["partner_id"] == partner_id].iloc[0]
        left, middle, right = st.columns(3)
        left.metric("Risk score", f"{row['risk_score']:.1f}", row["risk_tier"])
        middle.metric("Findings", int(row["finding_count"]))
        right.metric("Annual contract value", f"${row['annual_contract_value']:,.0f}")
        st.write("**Cited evidence**")
        st.write(row["cited_evidence"])

        partner_findings = findings[findings["partner_id"] == partner_id]
        st.write(f"**Findings for {partner_id}**")
        st.dataframe(
            partner_findings[["control_id", "severity", "risk_domain", "evidence", "detected_at"]],
            use_container_width=True,
            hide_index=True,
        )

# ---------------------------------------------------------------- queue
with tab_queue:
    st.subheader("Human-review exception queue")
    st.caption(
        "Only items the automation could not clear. Recording a decision appends "
        "to out/audit_log.jsonl and updates the queue CSV."
    )
    queue_columns = [
        "priority",
        "partner_id",
        "doc_id",
        "issue",
        "evidence",
        "confidence",
        "suggested_action",
    ]
    available_queue = [column for column in queue_columns if column in filtered_queue.columns]
    st.dataframe(
        filtered_queue[available_queue],
        use_container_width=True,
        hide_index=True,
        height=320,
    )

    if filtered_queue.empty:
        st.info("No queue items match the current filters.")
    else:
        labels = [
            f"{row.doc_id} · {row.partner_id} · {row.issue}" for row in filtered_queue.itertuples()
        ]
        selection = st.selectbox(
            "Select an exception",
            range(len(filtered_queue)),
            format_func=lambda index: labels[index],
        )
        item = filtered_queue.iloc[selection]
        st.info(
            f"**Suggested action:** {item['suggested_action']}\n\n**Evidence:** {item['evidence']}"
        )
        decision = st.radio("Reviewer decision", ["ACCEPT", "REJECT", "ESCALATE"], horizontal=True)
        notes = st.text_input("Reviewer notes", placeholder="Why did you decide this?")
        if st.button("Record decision", type="primary"):
            record_review_decision(
                settings,
                str(item["partner_id"]),
                str(item["doc_id"]),
                str(item["issue"]),
                decision,
                notes,
            )
            st.success(f"Recorded {decision} for {item['doc_id']} in the audit log.")
            st.rerun()

# ---------------------------------------------------------------- matrix
with tab_matrix:
    st.subheader("Control matrix")
    matrix_md_path = settings.out_dir / "control_matrix.md"
    if matrix_md_path.exists():
        st.markdown(matrix_md_path.read_text(encoding="utf-8"))
    else:
        st.info("Run `python scripts/build_findings_pack.py` to generate the control matrix.")
