"""Seeded generator for the lake: branches, borrowers, loans, payments, hardship plans.

Everything is derived from one ``random.Random(seed)``, so the same seed gives the same
rows on any machine. The evaluation relies on that: expected answers are computed from
these rows directly, without going through Athena.

All people are invented. Emails use the reserved ``.example`` domain, phone numbers the
555-01xx range and social security numbers the never-issued 000 area.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ask_the_lake.semantic import SemanticLayer

DEFAULT_SEED = 20261128
AS_OF = dt.date(2026, 9, 30)  # the day the lake's snapshot describes
FIRST_ORIGINATION = dt.date(2024, 1, 1)
LAST_ORIGINATION = dt.date(2026, 8, 28)

N_BORROWERS = 1200
N_LOANS = 2400

Row = dict[str, Any]

REGIONS: dict[str, dict[str, Any]] = {
    "West": {
        "code": "W",
        "weight": 0.30,
        "branches": [("Sacramento", "CA"), ("Spokane", "WA"), ("Tucson", "AZ")],
    },
    "South": {
        "code": "S",
        "weight": 0.28,
        "branches": [("Austin", "TX"), ("Tampa", "FL"), ("Savannah", "GA")],
    },
    "Midwest": {
        "code": "M",
        "weight": 0.22,
        "branches": [("Peoria", "IL"), ("Dayton", "OH"), ("Duluth", "MN")],
    },
    "Northeast": {
        "code": "N",
        "weight": 0.20,
        "branches": [("Albany", "NY"), ("Worcester", "MA"), ("Scranton", "PA")],
    },
}

FIRST_NAMES = [
    "Amara", "Bianca", "Callum", "Darius", "Elena", "Farid", "Greta", "Hollis", "Imani", "Jonah",
    "Keiko", "Lucian", "Marisol", "Nikhil", "Odette", "Pavel", "Quinn", "Rosalind", "Soren", "Tamsin",
    "Ulises", "Vivienne", "Wendell", "Ximena", "Yusuf", "Zelda", "Anselm", "Briony", "Cormac", "Delphine",
]  # fmt: skip
LAST_NAMES = [
    "Abernathy", "Blackwood", "Castellanos", "Drummond", "Eastlake", "Fairweather", "Galloway", "Hargreaves",
    "Iverson", "Jaramillo", "Kowalczyk", "Lindqvist", "Montenegro", "Nakashima", "Okonkwo", "Pemberton",
    "Quintanilla", "Rasmussen", "Silverstein", "Thackeray", "Underhill", "Vasquez", "Whitlock", "Yamamoto",
    "Zielinski", "Ashcombe", "Birchall", "Coldwell", "Dunmore", "Ellingham",
]  # fmt: skip
STREETS = ["Alder", "Birch", "Cedar", "Dogwood", "Elm", "Fir", "Hazel", "Juniper", "Larch", "Maple", "Oak", "Poplar"]
STREET_KINDS = ["St", "Ave", "Rd", "Ln", "Ct"]

CREDIT_BANDS = ["subprime", "near_prime", "prime", "super_prime"]
BAND_WEIGHTS = [0.18, 0.30, 0.37, 0.15]
INCOME_BANDS = ["under_40k", "40k_75k", "75k_120k", "over_120k"]
INCOME_WEIGHTS = [0.22, 0.41, 0.27, 0.10]

PRODUCTS = {
    # product: (weight, min principal, max principal, rate adjustment in points)
    "personal": (0.38, 2_000, 25_000, 2.0),
    "auto": (0.27, 8_000, 45_000, -2.5),
    "debt_consolidation": (0.22, 5_000, 40_000, 0.5),
    "home_improvement": (0.13, 5_000, 60_000, -1.5),
}
CHANNELS = ["branch", "online", "partner"]
CHANNEL_WEIGHTS = [0.45, 0.40, 0.15]
TERMS = [24, 36, 48, 60, 72]

MIN_RATE = 3.99
RATE_RANGE = {"subprime": (19.0, 29.0), "near_prime": (13.0, 20.0), "prime": (9.0, 14.0), "super_prime": (6.0, 10.0)}
CHARGE_OFF_P = {"subprime": 0.10, "near_prime": 0.05, "prime": 0.02, "super_prime": 0.005}
DELINQUENT_P = {"subprime": 0.14, "near_prime": 0.08, "prime": 0.04, "super_prime": 0.015}
LATE_P = {"subprime": 0.16, "near_prime": 0.10, "prime": 0.05, "super_prime": 0.02}

METHODS = ["ach", "card", "check"]
METHOD_WEIGHTS = [0.60, 0.30, 0.10]
LATE_FEE = 29.0

PLAN_TYPES = ["deferral", "reduced_payment", "term_extension"]


@dataclass(frozen=True)
class Dataset:
    seed: int
    tables: dict[str, list[Row]]

    def counts(self) -> dict[str, int]:
        return {name: len(rows) for name, rows in self.tables.items()}


def add_months(day: dt.date, months: int) -> dt.date:
    """Same day of the month, ``months`` later. Days are 1 to 28, so it always exists."""
    index = day.year * 12 + (day.month - 1) + months
    return dt.date(index // 12, index % 12 + 1, day.day)


def months_between(start: dt.date, end: dt.date) -> int:
    """Whole months from start to end (a due date on the end day counts)."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    return months if end.day >= start.day else months - 1


def _money(value: float) -> float:
    return round(value, 2)


def _random_date(rng: random.Random, first: dt.date, last: dt.date) -> dt.date:
    day = first + dt.timedelta(days=rng.randrange((last - first).days + 1))
    return day.replace(day=min(day.day, 28))


def generate(seed: int = DEFAULT_SEED) -> Dataset:
    rng = random.Random(seed)
    branches = _branches()
    borrowers = _borrowers(rng)
    loans, payments = _loans_and_payments(rng, borrowers, branches)
    plans = _hardship_plans(rng, loans)
    return Dataset(
        seed=seed,
        tables={
            "branches": branches,
            "borrowers": borrowers,
            "loans": loans,
            "payments": payments,
            "hardship_plans": plans,
        },
    )


def _branches() -> list[Row]:
    rows: list[Row] = []
    for region, spec in REGIONS.items():
        for index, (city, state) in enumerate(spec["branches"], start=1):
            rows.append(
                {
                    "branch_id": f"BR-{spec['code']}{index:02d}",
                    "branch_name": f"{city} Branch",
                    "region": region,
                    "state": state,
                    "opened_date": dt.date(2012 + (index * 3 + len(rows)) % 9, 1 + (len(rows) * 5) % 12, 1),
                }
            )
    return rows


def _borrowers(rng: random.Random) -> list[Row]:
    regions = list(REGIONS)
    weights = [REGIONS[r]["weight"] for r in regions]
    rows: list[Row] = []
    for number in range(1, N_BORROWERS + 1):
        region = rng.choices(regions, weights)[0]
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        rows.append(
            {
                "borrower_id": f"B-{number:05d}",
                "region": region,
                "state": rng.choice(REGIONS[region]["branches"])[1],
                "credit_band": rng.choices(CREDIT_BANDS, BAND_WEIGHTS)[0],
                "income_band": rng.choices(INCOME_BANDS, INCOME_WEIGHTS)[0],
                "customer_since": _random_date(rng, dt.date(2019, 1, 1), dt.date(2023, 12, 28)),
                "first_name": first,
                "last_name": last,
                "email": f"{first}.{last}{number}@mail.example".lower(),
                "phone": f"555-01{rng.randrange(100):02d}-{rng.randrange(10_000):04d}",
                "ssn": f"000-{rng.randrange(1, 100):02d}-{rng.randrange(1, 10_000):04d}",
                "date_of_birth": _random_date(rng, dt.date(1950, 1, 1), dt.date(2004, 12, 28)),
                "street_address": f"{rng.randrange(100, 9900)} {rng.choice(STREETS)} {rng.choice(STREET_KINDS)}",
            }
        )
    return rows


def _loans_and_payments(rng: random.Random, borrowers: list[Row], branches: list[Row]) -> tuple[list[Row], list[Row]]:
    branches_by_region: dict[str, list[Row]] = {}
    for branch in branches:
        branches_by_region.setdefault(branch["region"], []).append(branch)
    products = list(PRODUCTS)
    product_weights = [PRODUCTS[p][0] for p in products]

    loans: list[Row] = []
    payments: list[Row] = []
    for number in range(1, N_LOANS + 1):
        borrower = rng.choice(borrowers)
        band = borrower["credit_band"]
        region = borrower["region"]
        product = rng.choices(products, product_weights)[0]
        _, low, high, product_points = PRODUCTS[product]
        principal = float(rng.randrange(low, high + 1, 100))
        # Secured and larger loans are priced lower, so rate and size are not independent.
        size_points = -4.0 * (principal - low) / (high - low)
        rate = round(max(MIN_RATE, rng.uniform(*RATE_RANGE[band]) + product_points + size_points), 2)
        term = rng.choice(TERMS)
        origination = _random_date(rng, FIRST_ORIGINATION, LAST_ORIGINATION)
        loan_id = f"L-{number:06d}"

        due_so_far = min(months_between(origination, AS_OF), term)
        outcome, months_paid, missed_tail = _outcome(rng, band, due_so_far, term)

        monthly_rate = rate / 100 / 12
        payment = _money(principal * monthly_rate / (1 - (1 + monthly_rate) ** -term))
        balance = principal
        scheduled = months_paid + missed_tail
        for k in range(1, scheduled + 1):
            missed = k > months_paid
            late = (not missed) and rng.random() < LATE_P[band]
            interest = _money(balance * monthly_rate)
            principal_part = _money(min(payment - interest, balance))
            if missed:
                paid = principal_paid = interest_paid = 0.0
            else:
                principal_paid, interest_paid = principal_part, interest
                paid = _money(principal_paid + interest_paid)
                balance = _money(balance - principal_paid)
            payments.append(
                {
                    "payment_id": f"P-{len(payments) + 1:07d}",
                    "loan_id": loan_id,
                    "region": region,
                    "due_date": add_months(origination, k),
                    "status": "missed" if missed else ("late" if late else "on_time"),
                    "days_late": rng.randrange(1, 26) if late else 0,
                    "amount_due": payment,
                    "amount_paid": paid,
                    "principal_paid": principal_paid,
                    "interest_paid": interest_paid,
                    "late_fee": LATE_FEE if late else 0.0,
                    "method": "none" if missed else rng.choices(METHODS, METHOD_WEIGHTS)[0],
                }
            )

        if outcome == "delinquent":
            days_past_due = 30 * missed_tail + rng.randrange(0, 30)
        elif outcome == "current" and missed_tail:
            days_past_due = rng.randrange(1, 30)
        else:
            days_past_due = 0
        loans.append(
            {
                "loan_id": loan_id,
                "borrower_id": borrower["borrower_id"],
                "branch_id": rng.choice(branches_by_region[region])["branch_id"],
                "region": region,
                "product": product,
                "channel": rng.choices(CHANNELS, CHANNEL_WEIGHTS)[0],
                "origination_date": origination,
                "principal_amount": principal,
                "interest_rate": rate,
                "term_months": term,
                "status": outcome,
                "outstanding_principal": balance if outcome in ("current", "delinquent") else 0.0,
                "days_past_due": days_past_due,
                "charged_off_amount": balance if outcome == "charged_off" else 0.0,
            }
        )
    return loans, payments


def _outcome(rng: random.Random, band: str, due_so_far: int, term: int) -> tuple[str, int, int]:
    """(status, payments made, payments missed at the end) for one loan."""
    roll = rng.random()
    if due_so_far >= term:
        return "paid_off", term, 0
    if due_so_far >= 8 and roll < CHARGE_OFF_P[band]:
        # Stopped paying, four missed payments, then written off.
        stopped_after = rng.randrange(2, due_so_far - 4)
        return "charged_off", stopped_after, 4
    if due_so_far >= 12 and roll < CHARGE_OFF_P[band] + 0.10:
        # Paid off early. Scheduled payments stop; the payoff itself is not a scheduled payment.
        return "paid_off", rng.randrange(6, due_so_far), 0
    if due_so_far >= 3 and roll > 1 - DELINQUENT_P[band]:
        missed = rng.randrange(1, min(4, due_so_far - 1) + 1)
        return "delinquent", due_so_far - missed, missed
    if due_so_far >= 2 and rng.random() < 0.08:
        # A few days late on the latest payment: past due, but not yet delinquent.
        return "current", due_so_far - 1, 1
    return "current", due_so_far, 0


def _hardship_plans(rng: random.Random, loans: list[Row]) -> list[Row]:
    plans: list[Row] = []
    for loan in loans:
        chance = {"delinquent": 0.45, "charged_off": 0.30, "current": 0.03}.get(loan["status"], 0.0)
        if rng.random() >= chance:
            continue
        earliest = add_months(loan["origination_date"], 3)
        if earliest >= AS_OF:
            continue
        start = _random_date(rng, earliest, AS_OF)
        end = add_months(start, rng.randrange(3, 10))
        if loan["status"] == "charged_off":
            status = "broken"
        elif end < AS_OF:
            status = "completed"
        else:
            status = "broken" if rng.random() < 0.15 else "active"
        plans.append(
            {
                "plan_id": f"H-{len(plans) + 1:04d}",
                "loan_id": loan["loan_id"],
                "region": loan["region"],
                "plan_type": rng.choice(PLAN_TYPES),
                "start_date": start,
                "end_date": end,
                "monthly_relief_amount": float(rng.randrange(50, 401, 10)),
                "status": status,
            }
        )
    return plans


# --- Parquet ------------------------------------------------------------------------


def arrow_table(rows: list[Row], semantic: SemanticLayer, table: str, columns: tuple[str, ...] | None = None) -> Any:
    """Rows as a pyarrow table with the catalog's types, optionally with only some columns."""
    import pyarrow as pa

    arrow_types = {"string": pa.string(), "int": pa.int32(), "double": pa.float64(), "date": pa.date32()}
    spec = semantic.tables[table]
    selected = [c for c in spec.columns if columns is None or c.name in columns]
    schema = pa.schema([pa.field(c.name, arrow_types[c.type], nullable=False) for c in selected])
    return pa.table({c.name: [row[c.name] for row in rows] for c in selected}, schema=schema)


def write_parquet(dataset: Dataset, semantic: SemanticLayer, directory: Path) -> dict[str, Path]:
    """One Parquet file per table, with the catalog's columns and types. Returns the paths."""
    import pyarrow.parquet as pq

    paths: dict[str, Path] = {}
    for name, rows in dataset.tables.items():
        path = directory / name / "part-00000.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(arrow_table(rows, semantic, name), path, compression="snappy")
        paths[name] = path
    return paths


def main() -> None:
    import argparse
    import json

    from ask_the_lake.semantic import load_semantic_layer

    parser = argparse.ArgumentParser(description="Generate the lake's Parquet files.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--out", type=Path, default=Path(".run/lake"))
    parser.add_argument("--semantic", type=Path, default=Path("semantic"))
    args = parser.parse_args()
    dataset = generate(args.seed)
    write_parquet(dataset, load_semantic_layer(args.semantic), args.out)
    print(json.dumps({"seed": dataset.seed, "rows": dataset.counts(), "out": str(args.out)}))


if __name__ == "__main__":
    main()
