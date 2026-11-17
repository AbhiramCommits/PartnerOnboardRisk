"""Synthetic telecom partner-lifecycle data with deliberately seeded control failures.

The generator produces the five operational tables the warehouse needs and a
``seeded_failures`` ground-truth frame. That ground truth is what makes the
impact analysis honest: recall can only be measured if we know which failures we
planted. None of the names, tax identifiers or accounts refer to real entities.
"""

from __future__ import annotations

import logging
import random
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .config import (
    CHANNELS,
    DOC_TYPES_WITH_EXPIRY,
    REGIONS,
    REQUIRED_DOC_TYPES,
    Settings,
)
from .textutil import load_watchlist, normalize_name

logger = logging.getLogger(__name__)

_ADJECTIVES = (
    "Cobalt",
    "Juniper",
    "Copper",
    "Prairie",
    "Harbor",
    "Beacon",
    "Granite",
    "Willow",
    "Maple",
    "Summit",
    "Cedar",
    "Falcon",
    "Ridgeway",
    "Bluebird",
    "Ironwood",
    "Silverline",
    "Northgate",
    "Lakeside",
    "Redstone",
    "Oakfield",
)

_NOUNS = (
    "Ridge",
    "Field",
    "Creek",
    "Peak",
    "Junction",
    "Grove",
    "Point",
    "Valley",
    "Landing",
    "Hollow",
    "Crossing",
    "Bend",
    "Meadow",
    "Springs",
    "Bluff",
    "Prairie",
    "Station",
    "Commons",
    "Yard",
    "Terrace",
)

_SUFFIXES = ("Telecom LLC", "Communications Inc.", "Wireless Corp.", "Networks Ltd.")

_SYSTEM_ROLES: dict[str, tuple[str, ...]] = {
    "ORDER_PORTAL": ("sales_rep", "order_creator", "regional_manager"),
    "INVOICE_HUB": ("billing_clerk", "invoice_approver", "collections_manager"),
    "CREDIT_TOOL": ("credit_analyst", "credit_approver"),
    "ADMIN_CONSOLE": ("system_admin", "read_only"),
}

_CONFLICTING_ROLES: dict[str, set[str]] = {
    "ORDER_PORTAL": {"order_creator", "sales_rep"},
    "INVOICE_HUB": {"invoice_approver", "collections_manager"},
}

_SIGNERS = (
    "Dana Whitfield",
    "Marcus Lee",
    "Priya Raman",
    "Sofia Alvarez",
    "Ethan Cole",
    "Nadia Okafor",
    "Tomas Berg",
    "Ruth Kessler",
)


def _iso(value: date) -> str:
    """Return an ISO date string (the warehouse stores dates as TEXT)."""
    return value.isoformat()


def _build_partner_names(rng: np.random.Generator, count: int) -> list[str]:
    """Generate distinct fabricated base names from the local word pools.

    Uniqueness is enforced on the base name (adjective + noun) rather than the
    full name, so two suffix variants of the same base cannot masquerade as two
    independent partners. Only deliberately seeded pairs share a base.
    """
    names: set[str] = set()
    while len(names) < count:
        adjective = _ADJECTIVES[int(rng.integers(0, len(_ADJECTIVES)))]
        noun = _NOUNS[int(rng.integers(0, len(_NOUNS)))]
        names.add(f"{adjective} {noun}")
    return sorted(names)


def _document_text(
    doc_type: str,
    legal_name: str,
    dba_name: str,
    tax_id: str,
    submitted: date,
    expiry: date | None,
    signer: str,
) -> str:
    """Render a short synthetic document body the extractor can parse.

    Each field sits on its own line so both the rule-based stub and an LLM can
    pull exact substrings out for the evidence column.
    """
    expiry_line = f"\nExpiry date: {_iso(expiry)}" if expiry else ""
    if doc_type == "W9":
        return (
            "IRS Form W-9 (Rev. October 2024).\n"
            f"Taxpayer name: {legal_name}\n"
            f"Business name/disregarded entity: {dba_name}\n"
            f"Taxpayer identification number: {tax_id}\n"
            f"Signed by: {signer}\n"
            f"Date: {_iso(submitted)}\n"
            "Certification: under penalties of perjury."
        )
    if doc_type == "BUSINESS_LICENSE":
        license_number = sum(ord(ch) for ch in legal_name) % 100000
        return (
            "State business license.\n"
            f"Licensee legal name: {legal_name}\n"
            f"License number: BL-{license_number:05d}\n"
            f"Taxpayer identification number: {tax_id}\n"
            f"Issued: {_iso(submitted)}\n"
            f"Signed by: {signer}{expiry_line}"
        )
    if doc_type == "INSURANCE_COI":
        return (
            "Certificate of insurance.\n"
            f"Insured name: {legal_name}\n"
            f"Taxpayer identification number: {tax_id}\n"
            f"Policy effective: {_iso(submitted)}\n"
            f"Signed by: {signer}{expiry_line}"
        )
    if doc_type == "SIGNED_DEALER_AGREEMENT":
        return (
            "Dealer agreement.\n"
            f"Dealer legal name: {legal_name}\n"
            f"Taxpayer identification number: {tax_id}\n"
            f"Effective date: {_iso(submitted)}\n"
            f"Signed by: {signer}{expiry_line}"
        )
    return (
        "Bank verification letter.\n"
        f"Account holder: {legal_name}\n"
        f"Taxpayer identification number: {tax_id}\n"
        f"Dated: {_iso(submitted)}\n"
        f"Signed by: {signer}"
    )


def _illegible_text() -> str:
    """Return a deliberately unreadable scan body."""
    return "Scan quality: ILLEGIBLE. Document text could not be recovered."


def _sanctions_variant(name: str) -> str:
    """Return a plausible typo of a watchlist name (fuzzy, not exact, match)."""
    return name.replace("Group", "Grouppe").replace("Trading", "Tradinng")


def generate_dataset(settings: Settings) -> dict[str, pd.DataFrame]:
    """Generate the full synthetic lifecycle and its ground truth.

    Args:
        settings: Population size, seed and seeded failure rates.

    Returns:
        A mapping with keys ``partners``, ``onboarding_docs``, ``orders``,
        ``invoices``, ``access_grants`` and ``seeded_failures``.
    """
    rng = np.random.default_rng(settings.seed)
    random.seed(settings.seed)
    analysis = date.fromisoformat(settings.analysis_date)
    n = settings.n_partners

    base_names = _build_partner_names(rng, n)
    suffix_variants = ("Telecom LLC", "Communications Inc.", "Wireless Corp.", "Networks Ltd.")

    # Disjoint duplicate pairs. Both rows share a tax id and normalise to the
    # same name (the only difference is punctuation in the legal suffix), which
    # is exactly the pattern a real duplicate-vendor check has to catch.
    n_pairs = min(settings.duplicate_pair_count, n // 4)
    pair_indices = random.sample(range(n), k=n_pairs * 2)
    duplicate_pairs = [tuple(pair_indices[i : i + 2]) for i in range(0, len(pair_indices), 2)]
    duplicate_members = {idx for pair in duplicate_pairs for idx in pair}

    other_indices = [i for i in range(n) if i not in duplicate_members]
    n_sanctions = max(1, int(round(n * settings.sanctions_rate)))
    n_mismatch = max(1, int(round(n * settings.name_mismatch_rate)))
    n_sod = max(1, int(round(n * settings.sod_rate)))
    n_dormant = max(1, int(round(n * settings.dormant_rate)))
    n_collections = max(1, int(round(n * settings.collections_rate)))

    shuffled = list(other_indices)
    random.shuffle(shuffled)
    cursor = 0
    sanctions_indices = set(shuffled[cursor : cursor + n_sanctions])
    cursor += n_sanctions
    mismatch_indices = set(shuffled[cursor : cursor + n_mismatch])
    cursor += n_mismatch
    sod_indices = set(shuffled[cursor : cursor + n_sod])
    cursor += n_sod
    dormant_indices = set(shuffled[cursor : cursor + n_dormant])
    cursor += n_dormant
    collections_indices = set(shuffled[cursor : cursor + n_collections])

    watchlist = load_watchlist(settings.watchlist_path)
    watchlist_names = [row["name"] for row in watchlist]

    tax_ids: list[str] = []
    used_tax: set[str] = set()
    while len(tax_ids) < n:
        candidate = f"{int(rng.integers(10, 99))}-{int(rng.integers(1_000_000, 9_999_999))}"
        if candidate not in used_tax:
            used_tax.add(candidate)
            tax_ids.append(candidate)

    metrics = rng.lognormal(mean=10.6, sigma=0.65, size=n)
    annual_values = np.round(np.clip(metrics, 25_000, 4_000_000), 2)

    partner_rows: list[dict[str, object]] = []
    for i in range(n):
        onboarded = date(2024, 1, 1) + timedelta(days=int(rng.integers(0, 700)))
        legal_name = f"{base_names[i]} {suffix_variants[i % 4]}"
        dba = base_names[i] if rng.random() < 0.6 else legal_name
        tax_id = tax_ids[i]
        partner_rows.append(
            {
                "partner_id": f"P{i + 1:04d}",
                "legal_name": legal_name,
                "dba_name": dba,
                "tax_id": tax_id,
                "country": "US" if rng.random() > 0.05 else "CA",
                "region": REGIONS[int(rng.integers(0, len(REGIONS)))],
                "channel": CHANNELS[int(rng.integers(0, len(CHANNELS)))],
                "onboarded_date": _iso(onboarded),
                "status": "active" if rng.random() > 0.10 else "suspended",
                "annual_contract_value": float(annual_values[i]),
            }
        )

    partners = pd.DataFrame(partner_rows)
    seeded: list[dict[str, str]] = []

    # Duplicate pairs: align tax id and legal name punctuation.
    for a, b in duplicate_pairs:
        partners.loc[b, "tax_id"] = partners.loc[a, "tax_id"]
        shared_base = base_names[a]
        partners.loc[a, "legal_name"] = f"{shared_base} LLC"
        partners.loc[b, "legal_name"] = f"{shared_base} L.L.C."
        for idx in (a, b):
            other = b if idx == a else a
            seeded.append(
                {
                    "partner_id": partners.loc[idx, "partner_id"],
                    "failure_type": "DUPLICATE_ENTITY",
                    "detail": f"Duplicate of {partners.loc[other, 'partner_id']} "
                    f"(shared tax_id {partners.loc[a, 'tax_id']})",
                }
            )

    # Sanctions hits: overwrite a legal or DBA name with a fuzzy watchlist variant.
    for idx in sorted(sanctions_indices):
        entry = (
            watchlist_names[int(rng.integers(0, len(watchlist_names)))] if watchlist_names else ""
        )
        variant = f"{_sanctions_variant(entry)} LLC"
        use_dba = rng.random() < 0.4
        if use_dba:
            partners.loc[idx, "dba_name"] = variant
            field = "dba_name"
        else:
            partners.loc[idx, "legal_name"] = variant
            field = "legal_name"
        seeded.append(
            {
                "partner_id": partners.loc[idx, "partner_id"],
                "failure_type": "SANCTIONS_HIT",
                "detail": f"{field} '{variant}' close-matches watchlist '{entry}'",
            }
        )
        base_names[idx] = variant

    # Documents --------------------------------------------------------
    doc_rows: list[dict[str, object]] = []
    doc_counter = 1
    mismatch_targets: dict[str, str] = {}
    for idx in sorted(mismatch_indices):
        mismatch_targets[str(partners.loc[idx, "partner_id"])] = f"{base_names[idx]} & Sons LLC"
    mismatch_doc_assigned: dict[str, str] = {}

    for i in range(n):
        partner_id = str(partners.loc[i, "partner_id"])
        legal_name = str(partners.loc[i, "legal_name"])
        dba_name = str(partners.loc[i, "dba_name"])
        tax_id = str(partners.loc[i, "tax_id"])
        onboarded = date.fromisoformat(str(partners.loc[i, "onboarded_date"]))
        for doc_type in REQUIRED_DOC_TYPES:
            submitted = onboarded + timedelta(days=int(rng.integers(0, 31)))
            expiry: date | None = None
            is_missing = rng.random() < settings.missing_doc_rate
            is_illegible = (not is_missing) and rng.random() < settings.illegible_doc_rate
            expired = False
            if doc_type in DOC_TYPES_WITH_EXPIRY:
                # Only seeded documents may lapse; ordinary documents are issued
                # with a healthy future expiry so ground truth stays exact.
                if not is_missing and not is_illegible and rng.random() < settings.expired_doc_rate:
                    expiry = analysis - timedelta(days=int(rng.integers(1, 400)))
                    expired = True
                else:
                    expiry = analysis + timedelta(days=int(rng.integers(120, 900)))

            raw_name = legal_name
            mismatch_doc = False
            if (
                partner_id in mismatch_targets
                and doc_type in ("W9", "BUSINESS_LICENSE")
                and partner_id not in mismatch_doc_assigned
                and not is_missing
                and not is_illegible
            ):
                raw_name = mismatch_targets[partner_id]
                mismatch_doc_assigned[partner_id] = doc_type
                mismatch_doc = True

            if is_missing:
                file_state = "missing"
                raw_text = ""
                submitted_value: str | None = None
                expiry_value: str | None = None
            elif is_illegible:
                file_state = "illegible"
                raw_text = _illegible_text()
                submitted_value = _iso(submitted)
                expiry_value = _iso(expiry) if expiry else None
            else:
                file_state = "received"
                signer = _SIGNERS[int(rng.integers(0, len(_SIGNERS)))]
                raw_text = _document_text(
                    doc_type, raw_name, dba_name, tax_id, submitted, expiry, signer
                )
                submitted_value = _iso(submitted)
                expiry_value = _iso(expiry) if expiry else None

            doc_rows.append(
                {
                    "doc_id": f"DOC{doc_counter:05d}",
                    "partner_id": partner_id,
                    "doc_type": doc_type,
                    "submitted_date": submitted_value,
                    "expiry_date": expiry_value,
                    "raw_text": raw_text,
                    "file_state": file_state,
                }
            )
            doc_counter += 1

            if is_missing:
                seeded.append(
                    {
                        "partner_id": partner_id,
                        "failure_type": "MISSING_DOC",
                        "detail": f"{doc_type} not provided (file_state=missing)",
                    }
                )
            elif expired:
                seeded.append(
                    {
                        "partner_id": partner_id,
                        "failure_type": "EXPIRED_DOC",
                        "detail": (
                            f"{doc_type} expired {expiry_value} "
                            f"(analysis date {settings.analysis_date})"
                        ),
                    }
                )
            if mismatch_doc:
                seeded.append(
                    {
                        "partner_id": partner_id,
                        "failure_type": "NAME_MISMATCH",
                        "detail": f"{doc_type} extracted name '{raw_name}' differs from "
                        f"partner record '{legal_name}'",
                    }
                )

    # Safety net: guarantee every seeded mismatch has a document to compare.
    for partner_id in mismatch_targets:
        if partner_id not in mismatch_doc_assigned:
            candidates = [
                row
                for row in doc_rows
                if row["partner_id"] == partner_id and row["file_state"] == "received"
            ]
            if candidates:
                row = candidates[0]
                row["raw_text"] = _document_text(
                    str(row["doc_type"]),
                    mismatch_targets[partner_id],
                    str(partners.loc[partners["partner_id"] == partner_id, "dba_name"].iloc[0]),
                    str(partners.loc[partners["partner_id"] == partner_id, "tax_id"].iloc[0]),
                    date.fromisoformat(str(row["submitted_date"])),
                    date.fromisoformat(str(row["expiry_date"])) if row["expiry_date"] else None,
                    _SIGNERS[0],
                )
                mismatch_doc_assigned[partner_id] = str(row["doc_type"])
                legal_name = str(
                    partners.loc[partners["partner_id"] == partner_id, "legal_name"].iloc[0]
                )
                seeded.append(
                    {
                        "partner_id": partner_id,
                        "failure_type": "NAME_MISMATCH",
                        "detail": f"{row['doc_type']} extracted name "
                        f"'{mismatch_targets[partner_id]}' differs from partner record "
                        f"'{legal_name}'",
                    }
                )

    docs = pd.DataFrame(doc_rows)

    # Orders, invoices, access grants ----------------------------------
    order_rows: list[dict[str, object]] = []
    invoice_rows: list[dict[str, object]] = []
    grant_rows: list[dict[str, object]] = []
    order_counter = 1
    invoice_counter = 1
    grant_counter = 1
    order_start = date(2025, 2, 1)

    order_index_by_partner: dict[str, list[int]] = {}
    for i in range(n):
        partner_id = str(partners.loc[i, "partner_id"])
        n_orders = int(rng.integers(2, 6))
        order_index_by_partner[partner_id] = []
        order_dates: list[tuple[int, date]] = []
        for _ in range(n_orders):
            order_date = order_start + timedelta(days=int(rng.integers(0, 330)))
            order_dates.append((order_counter, order_date))
            order_index_by_partner[partner_id].append(order_counter)
            order_counter += 1
        order_dates.sort(key=lambda item: item[1])

        sod_order_id: int | None = None
        if i in sod_indices and order_dates:
            sod_order_id = order_dates[int(rng.integers(0, len(order_dates)))][0]

        for oid, order_date in order_dates:
            units = int(rng.integers(5, 200))
            amount = round(float(units) * float(rng.uniform(150, 900)), 2)
            creator = f"U{(i + 1):03d}A"
            approver = f"U{(i + 1):03d}B"
            if sod_order_id == oid:
                approver = creator
            order_rows.append(
                {
                    "order_id": f"ORD{oid:05d}",
                    "partner_id": partner_id,
                    "order_date": _iso(order_date),
                    "device_units": units,
                    "amount": amount,
                    "created_by_user": creator,
                    "approved_by_user": approver,
                }
            )
            if sod_order_id == oid:
                seeded.append(
                    {
                        "partner_id": partner_id,
                        "failure_type": "SOD_CONFLICT",
                        "detail": f"Order ORD{oid:05d} created and approved by {creator}",
                    }
                )

            invoice_date = order_date + timedelta(days=int(rng.integers(1, 6)))
            due_date = invoice_date + timedelta(days=30)
            dpd_now = (analysis - due_date).days
            paid = rng.random() < 0.72
            if not paid and dpd_now > 60:
                paid = True  # keep ordinary aging inside 60 days
            invoice_rows.append(
                {
                    "invoice_id": f"INV{invoice_counter:05d}",
                    "partner_id": partner_id,
                    "order_id": f"ORD{oid:05d}",
                    "invoice_date": _iso(invoice_date),
                    "amount": amount,
                    "paid_date": _iso(due_date - timedelta(days=int(rng.integers(2, 16))))
                    if paid
                    else None,
                    "days_past_due": 0 if paid else max(0, min(dpd_now, 60)),
                    "due_date": _iso(due_date),
                }
            )
            invoice_counter += 1

        # Access grants: one per system at most, plus role-conflict grants.
        systems = list(_SYSTEM_ROLES)
        random.shuffle(systems)
        n_grants = int(rng.integers(1, 4))
        granted = date.fromisoformat(str(partners.loc[i, "onboarded_date"])) + timedelta(
            days=int(rng.integers(0, 60))
        )
        role_conflict_user: str | None = None
        if i in sod_indices and rng.random() < 0.6:
            role_conflict_user = f"U{(i + 1):03d}X"
            for system, role in (
                ("ORDER_PORTAL", "order_creator"),
                ("INVOICE_HUB", "invoice_approver"),
            ):
                grant_rows.append(
                    {
                        "grant_id": f"GR{partner_id}{system[:2]}{grant_counter:03d}",
                        "partner_id": partner_id,
                        "user_id": role_conflict_user,
                        "system": system,
                        "role": role,
                        "granted_date": _iso(granted),
                        "last_login_date": _iso(
                            analysis - timedelta(days=int(rng.integers(1, 20)))
                        ),
                        "revoked_date": None,
                    }
                )
                grant_counter += 1
            seeded.append(
                {
                    "partner_id": partner_id,
                    "failure_type": "SOD_CONFLICT",
                    "detail": (
                        f"{role_conflict_user} holds order_creator and invoice_approver roles"
                    ),
                }
            )

        used_systems: set[str] = set()
        for _ in range(n_grants):
            system = systems[int(rng.integers(0, len(systems)))]
            if system in used_systems:
                continue
            used_systems.add(system)
            roles = _SYSTEM_ROLES[system]
            role = roles[int(rng.integers(0, len(roles)))]
            user_id = f"U{(i + 1):03d}{system[0]}{int(rng.integers(1, 10))}"
            revoked = rng.random() < 0.22
            revoked_date = None
            if revoked:
                revoked_date = _iso(analysis - timedelta(days=int(rng.integers(30, 240))))
            dormant = False
            if i in dormant_indices and not revoked and rng.random() < 0.55:
                last_login: str | None = None
                if rng.random() < 0.5:
                    last_login = _iso(analysis - timedelta(days=int(rng.integers(100, 420))))
                grant_rows.append(
                    {
                        "grant_id": f"GR{partner_id}{system[:2]}{grant_counter:03d}",
                        "partner_id": partner_id,
                        "user_id": user_id,
                        "system": system,
                        "role": role,
                        "granted_date": _iso(granted),
                        "last_login_date": last_login,
                        "revoked_date": None,
                    }
                )
                grant_counter += 1
                dormant = True
                seeded.append(
                    {
                        "partner_id": partner_id,
                        "failure_type": "DORMANT_ACCESS",
                        "detail": f"Active {system} grant for {user_id} last login "
                        f"{last_login or 'never'} (>90 days)",
                    }
                )
            if not dormant:
                if revoked:
                    last_login = _iso(
                        date.fromisoformat(str(revoked_date))
                        - timedelta(days=int(rng.integers(1, 30)))
                    )
                else:
                    last_login = _iso(analysis - timedelta(days=int(rng.integers(0, 80))))
                grant_rows.append(
                    {
                        "grant_id": f"GR{partner_id}{system[:2]}{grant_counter:03d}",
                        "partner_id": partner_id,
                        "user_id": user_id,
                        "system": system,
                        "role": role,
                        "granted_date": _iso(granted),
                        "last_login_date": last_login,
                        "revoked_date": revoked_date,
                    }
                )
                grant_counter += 1

    # Collections: concentrate large, deeply overdue invoices on selected partners.
    invoices = pd.DataFrame(invoice_rows)
    for idx in sorted(collections_indices):
        partner_id = str(partners.loc[idx, "partner_id"])
        mask = invoices["partner_id"] == partner_id
        positions = list(invoices[mask].index)[: int(rng.integers(2, 5))]
        total = 0.0
        for pos in positions:
            dpd = int(rng.integers(61, 121))
            invoices.loc[pos, "paid_date"] = None
            invoices.loc[pos, "days_past_due"] = dpd
            invoices.loc[pos, "invoice_date"] = _iso(analysis - timedelta(days=dpd + 30))
            total += float(invoices.loc[pos, "amount"])
        seeded.append(
            {
                "partner_id": partner_id,
                "failure_type": "COLLECTIONS_RISK",
                "detail": f"{len(positions)} invoices >60 days past due, balance ${total:,.2f}",
            }
        )

    orders = pd.DataFrame(order_rows)
    access = pd.DataFrame(grant_rows)
    seeded_df = pd.DataFrame(seeded, columns=["partner_id", "failure_type", "detail"])

    # Drop internal helper column: invoice schema is fixed by the brief.
    invoices = invoices.drop(columns=["due_date"])

    frames = {
        "partners": partners,
        "onboarding_docs": docs,
        "orders": orders,
        "invoices": invoices,
        "access_grants": access,
        "seeded_failures": seeded_df,
    }

    logger.info(
        "generated partners=%d docs=%d orders=%d invoices=%d grants=%d seeded_failures=%d",
        len(partners),
        len(docs),
        len(orders),
        len(invoices),
        len(access),
        len(seeded_df),
    )
    return frames


def write_csv_copies(frames: dict[str, pd.DataFrame], settings: Settings) -> dict[str, Path]:
    """Write every frame except ground truth to CSV copies for the dashboard.

    Args:
        frames: Output of :func:`generate_dataset`.
        settings: Provides ``data_dir``.

    Returns:
        Mapping of table name to the CSV path written.
    """
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, frame in frames.items():
        path = settings.data_dir / f"{name}.csv"
        frame.to_csv(path, index=False)
        paths[name] = path
    logger.info("wrote %d CSV copies under %s", len(paths), settings.data_dir)
    return paths


def load_csv_copies(settings: Settings) -> dict[str, pd.DataFrame]:
    """Load the CSV copies produced by :func:`write_csv_copies`."""
    tables = (
        "partners",
        "onboarding_docs",
        "orders",
        "invoices",
        "access_grants",
        "seeded_failures",
    )
    return {table: pd.read_csv(settings.data_dir / f"{table}.csv") for table in tables}


def normalize_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalise a name column into ``normalized_name`` for demonstrations.

    Kept small and explicit so the SQL controls and Python screens can be
    compared on the same key.
    """
    out = frame.copy()
    if "legal_name" in out.columns:
        out["normalized_name"] = out["legal_name"].map(normalize_name)
    return out
