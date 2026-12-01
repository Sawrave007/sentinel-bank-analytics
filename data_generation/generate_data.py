"""
Sentinel Bank synthetic data generator (roadmap step 1.4).

Run from the project root:
    uv run python data_generation/generate_data.py

Writes one CSV per core table, plus label_anomaly_truth.csv, to data/raw/.
Column names, order, NOT NULL rules, type limits and foreign keys are read
from the warehouse DDL, so the files cannot drift from the schema. Nothing is
written unless every validation check passes.

All data is synthetic. Sentinel Bank is fictional.
"""
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd

import config as C

ROOT = Path(__file__).resolve().parent.parent
DDL_FILES = [ROOT / "warehouse" / "02_core_tables.sql", ROOT / "warehouse" / "03_audit_label_tables.sql"]
OUT_DIR = ROOT / C.OUTPUT_DIR

rng = np.random.default_rng(C.SEED)   # the only source of randomness -> reproducible output

DAY = np.timedelta64(1, "D")
SEC = np.timedelta64(1, "s")
START = np.datetime64(C.START_DATE, "D")
END = np.datetime64(C.END_DATE, "D")
END_OF_RANGE = END.astype("datetime64[s]") + 86_399 * SEC   # 23:59:59 on the last day

PICK = {}   # role -> function(branch_ids) -> employee_ids; filled once employees exist


# =====================================================================
# Small helpers
# =====================================================================

def pick(mix, n):
    """Draw n values from a {value: probability} dict."""
    p = np.array(list(mix.values()), dtype=float)
    return rng.choice(np.array(list(mix), dtype=object), size=n, p=p / p.sum())


def randint(lo, hi, n):
    """n random integers between lo and hi, both inclusive."""
    return rng.integers(lo, hi + 1, size=n)


def log_uniform(lo, hi, n):
    """Amounts spread evenly on a log scale, so small and large values are both common."""
    return np.exp(rng.uniform(np.log(lo), np.log(hi), n))


def as_days(values):
    return np.asarray(values).astype("datetime64[D]")


def random_days(lo, hi, n):
    """Uniform random dates between lo and hi (inclusive); lo/hi can be scalars or arrays."""
    lo = np.broadcast_to(np.asarray(lo, "datetime64[D]"), n)
    hi = np.broadcast_to(np.asarray(hi, "datetime64[D]"), n)
    span = (hi - lo).astype(np.int64) + 1
    return lo + (rng.random(n) * span).astype(np.int64) * DAY


def iso_weekday(days):
    # 1970-01-01 was a Thursday (ISO weekday 4).
    return (as_days(days).astype(np.int64) + 3) % 7 + 1


def is_weekend(days):
    return np.isin(iso_weekday(days), C.WEEKEND_DAYS)


def to_business_day(days):
    """Move weekend dates forward to the next working day (backward if that passes the end of the range)."""
    days = as_days(days).copy()
    out = days.copy()
    for _ in range(7):
        wk = is_weekend(out)
        if not wk.any():
            break
        out[wk] += DAY
    late = out > END
    back = days[late]
    for _ in range(7):
        wk = is_weekend(back)
        if not wk.any():
            break
        back[wk] -= DAY
    out[late] = back
    return out


ALL_DAYS = np.arange(START, END + DAY, DAY)
BUSINESS_DAYS = ALL_DAYS[~is_weekend(ALL_DAYS)]


def branch_seconds(n):
    """Seconds after midnight within branch opening hours."""
    return rng.integers(C.BRANCH_OPEN_HOUR * 3600, C.BRANCH_CLOSE_HOUR * 3600, n)


def self_service_seconds(n):
    """Daytime peak, an evening tail and a thin (legitimate) night tail."""
    u = rng.random(n)
    day = rng.triangular(7, 13, 19, n)
    evening = rng.uniform(19, 23.5, n)
    night = rng.uniform(0, 6, n)
    hours = np.where(u < C.NIGHT_SHARE, night, np.where(u < C.NIGHT_SHARE + C.EVENING_SHARE, evening, day))
    return (hours * 3600).astype(np.int64)


def random_moments(lo, hi, at_branch):
    """Timestamps between dates lo and hi. Branch work happens on business days in opening hours."""
    at_branch = np.broadcast_to(np.asarray(at_branch, bool), len(np.atleast_1d(at_branch))).copy()
    n = len(at_branch)
    day = random_days(lo, hi, n)
    day[at_branch] = to_business_day(day[at_branch])
    secs = np.where(at_branch, branch_seconds(n), self_service_seconds(n))
    return day.astype("datetime64[s]") + secs * SEC


def window_days(lo, k, window_days_len):
    """For each entity pick a random window of business days (on/after lo) and put k events in it.
    Returns (group index per event, event day)."""
    n = len(lo)
    first = np.searchsorted(BUSINESS_DAYS, as_days(lo))
    last = np.searchsorted(BUSINESS_DAYS, END - (window_days_len - 1) * DAY, side="right") - 1
    i0 = first + (rng.random(n) * (last - first + 1)).astype(np.int64)
    in_window = np.searchsorted(BUSINESS_DAYS, BUSINESS_DAYS[i0] + window_days_len * DAY) - i0
    g = np.repeat(np.arange(n), k)
    return g, BUSINESS_DAYS[i0[g] + (rng.random(len(g)) * in_window[g]).astype(np.int64)]


def person_names(n):
    female = rng.random(n) < 0.45
    first = np.where(female, rng.choice(C.FIRST_NAMES_FEMALE, n), rng.choice(C.FIRST_NAMES_MALE, n))
    return np.char.add(np.char.add(first.astype(str), " "), rng.choice(C.LAST_NAMES, n).astype(str))


def business_names(n, suffix=""):
    words = rng.choice(C.BUSINESS_NAME_WORDS, n).astype(str)
    kinds = rng.choice(C.BUSINESS_NAME_SUFFIXES, n).astype(str)
    return np.char.add(np.char.add(np.char.add(words, " "), kinds), suffix)


def choose(candidates, n, used, what):
    """Pick n distinct ids that no other planted pattern has used, and reserve them.
    Keeping patterns apart keeps every label unambiguous."""
    free = np.setdiff1d(np.asarray(candidates), np.fromiter(used, dtype=np.int64, count=len(used)))
    if len(free) < n:
        raise SystemExit(f"Not enough candidates for {what}: need {n}, have {len(free)}")
    chosen = rng.choice(free, n, replace=False)
    used.update(chosen.tolist())
    return chosen


def add_labels(labels, anomaly_type, entity_type, ids):
    labels.append(pd.DataFrame({"anomaly_type": anomaly_type, "entity_type": entity_type,
                                "entity_id": np.asarray(ids, dtype=np.int64)}))


def make_picker(emp, roles):
    """Return a fast function that picks a random active employee with one of `roles` at each given branch."""
    pool = emp[emp["role"].isin(roles) & (emp["is_active"] == 1)]
    size = int(emp["branch_id"].max()) + 1
    groups = {int(b): g.to_numpy() for b, g in pool.groupby("branch_id")["employee_id"]}
    table = np.zeros((size, max(len(g) for g in groups.values())), np.int64)
    counts = np.zeros(size, np.int64)
    for b, ids in groups.items():
        table[b, :len(ids)] = ids
        counts[b] = len(ids)

    def picker(branch_ids):
        branch_ids = np.asarray(branch_ids, np.int64)
        c = counts[branch_ids]
        if (c == 0).any():
            raise SystemExit(f"Some branch has no active employee with role {roles}")
        return table[branch_ids, (rng.random(len(branch_ids)) * c).astype(np.int64)]
    return picker


# =====================================================================
# Block 1: reference dimensions (dates, branches, employees)
# =====================================================================

def build_dim_date():
    d = pd.date_range(C.START_DATE, C.END_DATE, freq="D")
    return pd.DataFrame({
        "date_key": d.year * 10_000 + d.month * 100 + d.day,
        "full_date": d,
        "year": d.year,
        "quarter": d.quarter,
        "month": d.month,
        "month_name": d.month_name(),
        "day_of_week": d.day_of_week + 1,                                   # 1 = Monday
        "is_weekend": np.isin(d.day_of_week + 1, C.WEEKEND_DAYS).astype(int),  # Friday/Saturday in Bangladesh
    })


def build_dim_branch():
    b = pd.DataFrame(C.BRANCHES, columns=["name", "division", "district", "branch_type"])
    return pd.DataFrame({
        "branch_id": np.arange(101, 101 + len(b)),
        "branch_name": b["name"] + " Branch",
        "division": b["division"],
        "district": b["district"],
        "branch_type": b["branch_type"],
    })


def build_dim_employee(branches):
    # Every branch gets a fixed core team so segregation of duties is always possible,
    # then a few extra staff at random.
    core_team = ["Branch Manager", "Maker", "Maker", "Checker", "Checker",
                 "Relationship Manager", "Teller", "Teller"]
    extras = ["Teller", "Maker", "Checker", "Relationship Manager"]
    rows = []
    for b in branches["branch_id"]:
        size = int(rng.integers(C.EMPLOYEES_PER_BRANCH[0], C.EMPLOYEES_PER_BRANCH[1] + 1))
        team = core_team + list(rng.choice(extras, size - len(core_team), p=[0.4, 0.2, 0.2, 0.2]))
        rows += [(int(b), role, i < len(core_team)) for i, role in enumerate(team)]
    emp = pd.DataFrame(rows, columns=["branch_id", "role", "_core"])
    n = len(emp)
    emp["employee_id"] = np.arange(5001, 5001 + n)
    emp["full_name"] = person_names(n)
    emp["hire_date"] = random_days(np.datetime64("2008-01-01"), START - 30 * DAY, n)
    # A few non-core staff have left: they stay in the table but receive no new work.
    emp["is_active"] = np.where(~emp["_core"] & (rng.random(n) < 0.15), 0, 1)
    return emp


# =====================================================================
# Block 2: customers and accounts
# =====================================================================

def build_customers_and_accounts(branches):
    n_c = C.N_CUSTOMERS
    branch_ids = branches["branch_id"].to_numpy()
    segment = pick(C.SEGMENT_MIX, n_c)
    risk = pick(C.RISK_MIX, n_c)
    pep = (rng.random(n_c) < C.PEP_RATE).astype(int)
    risk[pep == 1] = "High"   # politically exposed persons are always high risk
    w = branches["branch_type"].map(C.BRANCH_TYPE_WEIGHT).to_numpy(float)
    home = rng.choice(branch_ids, n_c, p=w / w.sum())

    # Accounts: everyone has one; the extra accounts go mostly to businesses.
    owner_weight = pd.Series(segment).map({"Retail": 1, "SME": 3, "Corporate": 5}).to_numpy(float)
    owner = np.sort(np.concatenate([np.arange(n_c),
                                    rng.choice(n_c, C.N_ACCOUNTS - n_c, p=owner_weight / owner_weight.sum())]))
    n_a = len(owner)
    a_seg = segment[owner]
    a_type = np.empty(n_a, dtype=object)
    for seg, mix in C.ACCOUNT_TYPE_MIX.items():
        m = a_seg == seg
        a_type[m] = pick(mix, m.sum())
    a_branch = np.where(rng.random(n_a) < 0.9, home[owner], rng.choice(branch_ids, n_a))

    # Status. Fixed deposits are never dormant, so scale the rates up on the other accounts.
    not_fd = a_type != "Fixed Deposit"
    scale = n_a / not_fd.sum()
    u = rng.random(n_a)
    status = np.where(not_fd & (u < C.DORMANT_RATE * scale), "Dormant",
                      np.where(not_fd & (u < (C.DORMANT_RATE + C.CLOSED_RATE) * scale), "Closed", "Active")).astype(object)

    # Dates. Dormant and closed accounts have had no activity since well before the range.
    open_d = np.empty(n_a, "datetime64[D]")
    last = np.full(n_a, np.datetime64("NaT"), "datetime64[D]")
    active = status == "Active"
    new = active & (rng.random(n_a) < C.NEW_ACCOUNT_RATE)
    old = active & ~new
    open_d[old] = random_days(np.datetime64("2012-01-01"), START - DAY, old.sum())
    open_d[new] = random_days(START, END - 30 * DAY, new.sum())
    dormant = status == "Dormant"
    last[dormant] = END - randint(C.DORMANCY_DAYS + 60, 1800, dormant.sum()) * DAY
    closed = status == "Closed"
    last[closed] = START - randint(1, 900, closed.sum()) * DAY
    inactive = dormant | closed
    open_d[inactive] = last[inactive] - randint(60, 3000, inactive.sum()) * DAY

    customer_id = np.arange(100_001, 100_001 + n_c)
    accounts = pd.DataFrame({
        "account_id": np.arange(2_000_000_001, 2_000_000_001 + n_a, dtype=np.int64),
        "customer_id": customer_id[owner],
        "branch_id": a_branch,
        "account_type": a_type,
        "open_date": open_d,
        "account_status": status,
        "last_activity_date": last,      # filled for active accounts once activity exists
        "currency": "BDT",
        "_segment": a_seg,
    })

    # Customers: onboarded shortly before their first account was opened.
    first_open = as_days(pd.Series(open_d).groupby(owner).min().to_numpy())
    onboard = first_open - randint(0, 30, n_c) * DAY
    retail = segment == "Retail"
    names = np.where(retail, person_names(n_c),
                     np.where(segment == "SME", business_names(n_c), business_names(n_c, " Ltd")))
    dob = np.full(n_c, np.datetime64("NaT"), "datetime64[D]")
    dob[retail] = onboard[retail] - randint(18 * 365, 65 * 365, retail.sum()) * DAY
    occupation = np.where(retail, rng.choice(C.OCCUPATIONS, n_c), np.where(segment == "SME", "Business", None))

    kyc = pick(C.KYC_MIX, n_c)
    cycle = C.KYC_REVIEW_CYCLE_DAYS * DAY
    kyc[(kyc == "Expired") & (onboard > END - cycle)] = "Complete"   # too new to be overdue
    review = np.full(n_c, np.datetime64("NaT"), "datetime64[D]")
    comp, exp_ = kyc == "Complete", kyc == "Expired"
    review[comp] = random_days(np.maximum(onboard[comp], END - cycle), END, comp.sum())
    review[exp_] = random_days(onboard[exp_], END - cycle - DAY, exp_.sum())

    customers = pd.DataFrame({
        "customer_id": customer_id,
        "full_name": names,
        "date_of_birth": dob,
        "occupation": occupation,
        "customer_segment": segment,
        "risk_rating": risk,
        "pep_flag": pep,
        "kyc_status": kyc,
        "kyc_last_review": review,
        "onboard_date": onboard,
        "home_branch_id": home,
    })
    return customers, accounts


# =====================================================================
# Block 3: transactions (normal behaviour)
# =====================================================================

def counterparties(txn_type, account_ids, all_account_ids):
    """Transfers point at another Sentinel Bank account or an external one; cash has no counterparty."""
    n = len(txn_type)
    is_transfer = pd.Series(txn_type).str.startswith("TRANSFER").to_numpy()
    internal = rng.random(n) < C.INTERNAL_COUNTERPARTY_SHARE
    cp = np.where(internal, rng.choice(all_account_ids, n), 9_000_000_000 + rng.integers(0, 10**8, n))
    cp = np.where(cp == account_ids, 9_000_000_000 + rng.integers(0, 10**8, n), cp)   # never itself
    return pd.Series(cp).where(is_transfer).astype("Int64")


def txn_frame(account_id, txn_type, channel, when, amount, tag, acct, all_account_ids, branch_id=None):
    """Assemble transaction rows and fill the control fields (branch, maker, checker, approval, posting time)."""
    n = len(account_id)
    account_id = np.asarray(account_id, np.int64)
    txn_type = np.broadcast_to(np.asarray(txn_type, dtype=object), n)
    channel = np.broadcast_to(np.asarray(channel, dtype=object), n)
    branch = acct.loc[account_id, "branch_id"].to_numpy() if branch_id is None else np.asarray(branch_id)
    at_branch = channel == "Branch"
    is_cash = pd.Series(txn_type).str.startswith("CASH").to_numpy()

    # Segregation of duties: tellers key cash, makers key transfers, a Checker approves.
    # Self-service channels post automatically under a branch maker's ID with no checker.
    maker = PICK["Maker"](branch)
    teller = at_branch & is_cash
    maker[teller] = PICK["Teller"](branch[teller])
    checker = pd.Series(PICK["Checker"](branch)).where(at_branch).astype("Int64")
    posting = np.minimum(np.asarray(when, "datetime64[s]") + rng.integers(0, 7_201, n) * SEC, END_OF_RANGE)

    return pd.DataFrame({
        "account_id": account_id,
        "branch_id": branch,
        "txn_datetime": np.asarray(when, "datetime64[s]"),
        "posting_datetime": posting,
        "txn_type": txn_type,
        "channel": channel,
        "amount_bdt": np.round(np.asarray(amount, float), 2),
        "counterparty_account": counterparties(txn_type, account_id, all_account_ids).array,
        "maker_id": maker,
        "checker_id": checker.array,
        "approval_status": np.where(at_branch, "Approved", "Auto"),
        "_tag": tag,
    })


def build_normal_transactions(accounts, acct, branch_ids):
    act = accounts[accounts["account_status"] == "Active"].reset_index(drop=True)
    n_act = len(act)
    # Busy accounts are busy: activity depends on segment, account type and a random personal factor.
    weight = (act["_segment"].map(C.ACTIVITY_SEGMENT_FACTOR) * act["account_type"].map(C.ACTIVITY_TYPE_FACTOR)
              ).to_numpy(float) * rng.gamma(1.5, 1 / 1.5, n_act)
    # Every active savings/current account transacts at least once, otherwise it would really be dormant.
    floor = (act["account_type"] != "Fixed Deposit").to_numpy().astype(np.int64)
    counts = floor + rng.multinomial(C.N_TRANSACTIONS - floor.sum(), weight / weight.sum())
    rows = act.iloc[np.repeat(np.arange(n_act), counts)]
    n = len(rows)

    txn_type = pick(C.TXN_TYPE_MIX, n)
    channel = np.empty(n, dtype=object)
    for t, mix in C.CHANNEL_MIX_BY_TYPE.items():
        m = txn_type == t
        channel[m] = pick(mix, m.sum())
    at_branch = channel == "Branch"
    when = random_moments(np.maximum(as_days(rows["open_date"]), START), END, at_branch)

    median = (rows["_segment"].map(C.TXN_AMOUNT_MEDIAN) * rows["account_type"].map(C.TXN_AMOUNT_TYPE_FACTOR)).to_numpy(float)
    amount = median * np.exp(rng.normal(0, C.TXN_AMOUNT_SIGMA, n))
    atm = channel == "ATM"
    amount[atm] = np.clip(np.round(amount[atm] / 500) * 500, 500, C.ATM_MAX_AMOUNT)
    amount[~atm] = np.maximum(np.round(amount[~atm], -1), 100)

    branch = rows["branch_id"].to_numpy().copy()
    away = at_branch & (rng.random(n) < C.OTHER_BRANCH_SHARE)
    branch[away] = rng.choice(branch_ids, away.sum())

    t = txn_frame(rows["account_id"].to_numpy(), txn_type, channel, when, amount, "",
                  acct, accounts["account_id"].to_numpy(), branch_id=branch)
    # A handful of branch entries from the last two days are still waiting for a checker.
    pending = (t["channel"] == "Branch") & (t["txn_datetime"] >= np.datetime64(END - DAY)) & \
              (rng.random(n) < C.PENDING_RATE_LAST_DAYS)
    t.loc[pending, "checker_id"] = pd.NA
    t.loc[pending, "approval_status"] = "Pending"
    return t


# =====================================================================
# Block 4: planted transaction anomalies (labelled)
# =====================================================================

def active_accounts(accounts, types=("Savings", "Current"), segments=None):
    m = (accounts["account_status"] == "Active") & accounts["account_type"].isin(types)
    if segments:
        m &= accounts["_segment"].isin(segments)
    return accounts.loc[m, "account_id"].to_numpy()


def plant_structuring(accounts, acct, used, labels, branch_ids):
    """Several cash deposits just under the reporting threshold within a week."""
    ids = choose(active_accounts(accounts, segments=["Retail", "SME"]), C.N_STRUCTURING_ACCOUNTS, used, "structuring")
    k = randint(*C.STRUCTURING_DEPOSITS, len(ids))
    lo = np.maximum(as_days(acct.loc[ids, "open_date"]), START)
    g, day = window_days(lo, k, C.STRUCTURING_WINDOW_DAYS)
    n = len(g)
    amount = np.round(rng.uniform(*C.STRUCTURING_BAND, n) * C.STRUCTURING_THRESHOLD, -2)
    # Structurers often spread deposits across branches to avoid attention.
    branch = np.where(rng.random(n) < 0.5, acct.loc[ids[g], "branch_id"].to_numpy(), rng.choice(branch_ids, n))
    add_labels(labels, "structuring", "account", ids)
    return txn_frame(ids[g], "CASH_DEPOSIT", "Branch", day.astype("datetime64[s]") + branch_seconds(n) * SEC,
                     amount, "structuring", acct, accounts["account_id"].to_numpy(), branch_id=branch)


def plant_rapid_in_out(accounts, acct, used, labels):
    """Large money in, then almost all of it out again within a day: a pass-through (mule) pattern."""
    ids = choose(active_accounts(accounts), C.N_RAPID_IN_OUT_ACCOUNTS, used, "rapid_in_out")
    g = np.repeat(np.arange(len(ids)), randint(*C.RAPID_CYCLES, len(ids)))
    n = len(g)
    lo = np.maximum(as_days(acct.loc[ids[g], "open_date"]), START)
    t_in = random_days(lo, END - 2 * DAY, n).astype("datetime64[s]") + randint(8 * 3600, 20 * 3600, n) * SEC
    t_out = t_in + randint(3600, (C.RAPID_MAX_HOURS - 1) * 3600, n) * SEC
    amt_in = np.round(log_uniform(*C.RAPID_IN_AMOUNT, n), -3)
    amt_out = amt_in * rng.uniform(*C.RAPID_OUT_SHARE, n)
    channel = pick({"Internet": 0.7, "Mobile": 0.3}, n)
    all_ids = accounts["account_id"].to_numpy()
    add_labels(labels, "rapid_in_out", "account", ids)
    return pd.concat([
        txn_frame(ids[g], "TRANSFER_IN", channel, t_in, amt_in, "rapid_in_out", acct, all_ids),
        txn_frame(ids[g], "TRANSFER_OUT", channel, t_out, amt_out, "rapid_in_out", acct, all_ids),
    ])


def plant_dormant_reactivation(accounts, acct, used, labels):
    """A long-dormant account suddenly moves a large sum; the dormant flag was never cleared."""
    cand = accounts.loc[(accounts["account_status"] == "Dormant") &
                        accounts["account_type"].isin(["Savings", "Current"]), "account_id"].to_numpy()
    ids = choose(cand, C.N_DORMANT_REACTIVATIONS, used, "dormant_reactivation")
    n = len(ids)
    when = random_moments(END - (C.REACTIVATION_WINDOW_DAYS - 1) * DAY, END, np.ones(n, bool))
    amount = np.round(log_uniform(*C.DORMANT_REACTIVATION_AMOUNT, n), -3)
    add_labels(labels, "dormant_reactivation", "account", ids)
    return txn_frame(ids, pick({"CASH_WITHDRAWAL": 0.5, "TRANSFER_OUT": 0.5}, n), "Branch", when, amount,
                     "dormant_reactivation", acct, accounts["account_id"].to_numpy())


def plant_high_risk_cash(txns, accounts, acct, customers, used, labels):
    """High-risk / PEP customers moving far more cash than their peers."""
    seg_of = customers.set_index("customer_id")["customer_segment"]
    cash = txns[txns["txn_type"].str.startswith("CASH")]
    vol = cash.groupby(acct.loc[cash["account_id"], "customer_id"].to_numpy())["amount_bdt"].sum() \
              .reindex(customers["customer_id"], fill_value=0.0)
    seg_avg = vol.groupby(seg_of.reindex(vol.index).to_numpy()).mean()

    risky = customers.loc[(customers["risk_rating"] == "High") | (customers["pep_flag"] == 1), "customer_id"]
    cand = accounts[accounts["account_id"].isin(active_accounts(accounts)) & accounts["customer_id"].isin(risky)
                    & ~accounts["account_id"].isin(list(used))].drop_duplicates("customer_id")
    ids = choose(cand["account_id"].to_numpy(), C.N_HIGH_RISK_CASH_CUSTOMERS, used, "high_risk_cash")
    cust = acct.loc[ids, "customer_id"].to_numpy()
    avg = seg_avg.reindex(seg_of.loc[cust]).to_numpy()
    target = rng.uniform(*C.HIGH_RISK_CASH_MULTIPLE, len(ids)) * avg
    extra = np.maximum(target - vol.loc[cust].to_numpy(), avg)

    k = randint(10, 20, len(ids))
    g = np.repeat(np.arange(len(ids)), k)
    w = rng.uniform(0.7, 1.3, len(g))
    amount = np.round(extra[g] * w / np.bincount(g, w)[g], -1)
    lo = np.maximum(as_days(acct.loc[ids[g], "open_date"]), START)
    when = random_moments(lo, END, np.ones(len(g), bool))
    add_labels(labels, "high_risk_cash", "customer", cust)
    return txn_frame(ids[g], pick({"CASH_DEPOSIT": 0.6, "CASH_WITHDRAWAL": 0.4}, len(g)), "Branch", when,
                     amount, "high_risk_cash", acct, accounts["account_id"].to_numpy())


def plant_maker_checker_bypass(txns, labels):
    """Approved branch entries where segregation of duties failed. Applied after txn_ids exist."""
    cand = np.flatnonzero(((txns["channel"] == "Branch") & (txns["approval_status"] == "Approved")
                           & (txns["_tag"] == "")).to_numpy())
    rows = rng.choice(cand, C.N_MAKER_CHECKER_BYPASS, replace=False)
    kind = rows % 3   # a fair three-way split between the failure modes
    maker = txns["maker_id"].to_numpy()
    branch = txns["branch_id"].to_numpy()
    self_approved, no_checker, wrong_role = rows[kind == 0], rows[kind == 1], rows[kind == 2]
    col = txns.columns.get_loc("checker_id")
    txns.iloc[self_approved, col] = maker[self_approved]                       # maker approved own entry
    txns.iloc[no_checker, col] = pd.NA                                         # "Approved" with nobody approving
    txns.iloc[wrong_role, col] = PICK["NotChecker"](branch[wrong_role])        # approver lacks the Checker role
    txns.iloc[rows, txns.columns.get_loc("_tag")] = "maker_checker_bypass"
    add_labels(labels, "maker_checker_bypass", "transaction", txns["txn_id"].to_numpy()[rows])


# =====================================================================
# Block 5: transaction decoys (legitimate look-alikes, NOT labelled)
# =====================================================================

def decoy_cash_businesses(accounts, acct, used):
    """Busy shops/wholesalers: big cash deposits all year, plus one peak week near the threshold."""
    ids = choose(active_accounts(accounts, types=("Current",), segments=["SME", "Corporate"]),
                 C.N_DECOY_CASH_BUSINESSES, used, "decoy cash businesses")
    lo = np.maximum(as_days(acct.loc[ids, "open_date"]), START)
    g1 = np.repeat(np.arange(len(ids)), randint(35, 50, len(ids)))
    when1 = random_moments(lo[g1], END, np.ones(len(g1), bool))
    amt1 = np.round(rng.uniform(0.5, 1.3, len(g1)) * C.STRUCTURING_THRESHOLD, -3)
    g2, day2 = window_days(lo, randint(4, 6, len(ids)), 7)
    when2 = day2.astype("datetime64[s]") + branch_seconds(len(g2)) * SEC
    amt2 = np.round(rng.uniform(0.85, 1.05, len(g2)) * C.STRUCTURING_THRESHOLD, -3)
    all_ids = accounts["account_id"].to_numpy()
    return pd.concat([
        txn_frame(ids[g1], "CASH_DEPOSIT", "Branch", when1, amt1, "decoy", acct, all_ids),
        txn_frame(ids[g2], "CASH_DEPOSIT", "Branch", when2, amt2, "decoy", acct, all_ids),
    ])


def decoy_heavy_transfers(accounts, acct, used):
    """Payroll-style businesses: large receipts paid out to several parties within a day or so."""
    ids = choose(active_accounts(accounts, types=("Current",), segments=["SME", "Corporate"]),
                 C.N_DECOY_HEAVY_TRANSFER_CUSTOMERS, used, "decoy heavy transfers")
    g = np.repeat(np.arange(len(ids)), randint(6, 12, len(ids)))
    n = len(g)
    lo = np.maximum(as_days(acct.loc[ids[g], "open_date"]), START)
    t_in = random_days(lo, END - 3 * DAY, n).astype("datetime64[s]") + randint(9 * 3600, 17 * 3600, n) * SEC
    amt_in = np.round(log_uniform(1_000_000, 8_000_000, n), -3)
    # Paid out in 3-6 pieces, 60-95% in total, so no single outgoing transfer mirrors the incoming one.
    cg = np.repeat(np.arange(n), randint(3, 6, n))
    w = rng.random(len(cg)) + 0.2
    amt_out = amt_in[cg] * rng.uniform(0.60, 0.95, n)[cg] * w / np.bincount(cg, w)[cg]
    t_out = t_in[cg] + randint(3600, 30 * 3600, len(cg)) * SEC
    all_ids = accounts["account_id"].to_numpy()
    return pd.concat([
        txn_frame(ids[g], "TRANSFER_IN", "Internet", t_in, amt_in, "decoy", acct, all_ids),
        txn_frame(ids[g][cg], "TRANSFER_OUT", "Internet", t_out, amt_out, "decoy", acct, all_ids),
    ])


# =====================================================================
# Block 6: digital payments (normal + fraud + night decoys)
# =====================================================================

def build_digital_payments(accounts, acct, branches, labels):
    users = rng.choice(active_accounts(accounts),
                       int(len(active_accounts(accounts)) * C.DIGITAL_USER_SHARE), replace=False)
    n_u = len(users)
    district = branches.set_index("branch_id")["district"]
    home_city = district.loc[acct.loc[users, "branch_id"]].to_numpy()
    domestic = np.array(sorted(branches["district"].unique()), dtype=object)
    every_city = np.concatenate([domestic, np.array(C.FOREIGN_CITIES, dtype=object)])
    user_lo = np.maximum(as_days(acct.loc[users, "open_date"]), START)

    next_device = [1]

    def new_devices(n):
        ids = np.char.mod("DV%08d", np.arange(next_device[0], next_device[0] + n))
        next_device[0] += n
        return ids.astype(object)

    dev1, dev2 = new_devices(n_u), new_devices(n_u)   # each user owns two devices (phone, laptop)

    def frame(u, when, channel, merchant, amount, device, city, status, reason, tag):
        return pd.DataFrame({"account_id": users[u], "payment_datetime": when, "channel": channel,
                             "merchant_category": merchant, "amount_bdt": np.round(amount, 2),
                             "device_id": device, "city": city, "payment_status": status,
                             "failure_reason": reason, "_tag": tag})

    def merchants(channel):
        out = np.empty(len(channel), dtype=object)
        for ch, cats in C.MERCHANT_CATEGORIES.items():
            m = channel == ch
            out[m] = rng.choice(np.array(cats, dtype=object), m.sum())
        return out

    def moment(u, secs):
        return random_days(user_lo[u], END, len(u)).astype("datetime64[s]") + secs * SEC

    # Fraud volumes are derived from the target rate and the average size of each pattern.
    target = C.FRAUD_RATE * C.N_DIGITAL_PAYMENTS
    n_bursts = round(target * C.FRAUD_MIX["burst"] / np.mean(C.BURST_SIZE))
    n_seq = round(target * C.FRAUD_MIX["failed_then_success"] / (np.mean(C.FAILED_ATTEMPTS) + 1))
    n_night = round(target * C.FRAUD_MIX["night_high_value"])
    frames = []

    # Fraud 1: velocity bursts. Many payments in minutes, from several devices and cities (stolen card details).
    b_user = rng.integers(0, n_u, n_bursts)
    k = randint(*C.BURST_SIZE, n_bursts)
    g = np.repeat(np.arange(n_bursts), k)
    pos = np.arange(len(g)) - np.repeat(np.cumsum(k) - k, k)
    start = moment(b_user, randint(0, 86_399 - C.BURST_WINDOW_MINUTES * 60, n_bursts))
    when = start[g] + randint(0, C.BURST_WINDOW_MINUTES * 60, len(g)) * SEC
    n_dev = randint(3, 5, n_bursts)
    dev_base = next_device[0] + np.cumsum(n_dev) - n_dev
    next_device[0] += n_dev.sum()
    device = np.char.mod("DV%08d", dev_base[g] + pos % n_dev[g]).astype(object)
    n_city = randint(3, 4, n_bursts)
    burst_cities = np.array([rng.choice(every_city, 4, replace=False) for _ in range(n_bursts)])
    city = burst_cities[g, pos % n_city[g]]
    channel = pick({"Card": 0.7, "Internet": 0.3}, len(g))
    status = np.where(rng.random(len(g)) < 0.9, "Success", "Failed")
    frames.append(frame(b_user[g], when, channel, rng.choice(["Online Shopping", "Electronics"], len(g)),
                        log_uniform(2_000, 40_000, len(g)), device, city, status,
                        np.where(status == "Failed", "Daily limit exceeded", None), "digital_fraud"))

    # Fraud 2: repeated failed attempts (guessing PIN/OTP), then one success, from an unknown device.
    s_user = rng.integers(0, n_u, n_seq)
    f = randint(*C.FAILED_ATTEMPTS, n_seq)
    g = np.repeat(np.arange(n_seq), f + 1)
    pos = np.arange(len(g)) - np.repeat(np.cumsum(f + 1) - (f + 1), f + 1)
    gaps = randint(15, 120, len(g))
    gaps[pos == 0] = 0
    elapsed = np.cumsum(gaps) - np.repeat(np.cumsum(gaps)[np.cumsum(f + 1) - (f + 1)], f + 1)
    when = moment(s_user, randint(0, 86_000 - 1_000, n_seq))[g] + elapsed * SEC
    last_try = pos == f[g]
    status = np.where(last_try, "Success", "Failed")
    reason = np.where(last_try, None, rng.choice(["Incorrect PIN", "OTP failed", "Invalid CVV"], len(g)))
    frames.append(frame(s_user[g], when, pick({"Card": 0.6, "Internet": 0.4}, len(g)),
                        rng.choice(["Online Shopping", "Electronics", "Travel"], n_seq)[g],
                        np.round(log_uniform(5_000, 60_000, n_seq), -2)[g], new_devices(n_seq)[g],
                        rng.choice(every_city, n_seq)[g], status, reason, "digital_fraud"))

    # Fraud 3: high-value payments in the small hours from an unknown device.
    n_user = rng.integers(0, n_u, n_night)
    secs = rng.integers(C.FRAUD_NIGHT_HOURS[0] * 3600, C.FRAUD_NIGHT_HOURS[1] * 3600, n_night)
    city = np.where(rng.random(n_night) < 0.3, rng.choice(C.FOREIGN_CITIES, n_night), rng.choice(domestic, n_night))
    frames.append(frame(n_user, moment(n_user, secs), pick({"Card": 0.6, "Internet": 0.4}, n_night),
                        rng.choice(["Electronics", "Online Shopping", "Travel"], n_night),
                        np.round(rng.uniform(*C.FRAUD_NIGHT_AMOUNT, n_night), -2), new_devices(n_night), city,
                        "Success", None, "digital_fraud"))

    # Decoy: genuine customers paying at night (e.g. booking travel) on their own device, from home.
    d_user = rng.integers(0, n_u, C.N_DECOY_NIGHT_PAYMENTS)
    secs = rng.integers(C.FRAUD_NIGHT_HOURS[0] * 3600, C.FRAUD_NIGHT_HOURS[1] * 3600, len(d_user))
    frames.append(frame(d_user, moment(d_user, secs), "Card",
                        rng.choice(["Travel", "Pharmacy", "Online Shopping"], len(d_user)),
                        np.round(rng.uniform(20_000, 150_000, len(d_user)), -2), dev1[d_user],
                        home_city[d_user], "Success", None, "decoy"))

    # Normal payments fill the rest of the target volume.
    n_normal = C.N_DIGITAL_PAYMENTS - sum(len(x) for x in frames)
    w = rng.gamma(1.2, 1.0, n_u)
    u = rng.choice(n_u, n_normal, p=w / w.sum())
    channel = pick(C.DIGITAL_CHANNEL_MIX, n_normal)
    amount = np.clip(C.PAYMENT_AMOUNT_MEDIAN * np.exp(rng.normal(0, C.PAYMENT_AMOUNT_SIGMA, n_normal)),
                     10, C.PAYMENT_MAX_AMOUNT)
    device = np.where(rng.random(n_normal) < 0.85, dev1[u], dev2[u])
    city = np.where(rng.random(n_normal) < 0.96, home_city[u], rng.choice(domestic, n_normal))
    failed = rng.random(n_normal) < C.NORMAL_FAILED_RATE
    frames.append(frame(u, moment(u, self_service_seconds(n_normal)), channel, merchants(channel), amount,
                        device, city, np.where(failed, "Failed", "Success"),
                        np.where(failed, rng.choice(C.FAILURE_REASONS, n_normal), None), ""))

    pay = pd.concat(frames, ignore_index=True).sort_values(["payment_datetime", "account_id"], kind="stable")
    pay.insert(0, "payment_id", np.arange(1, len(pay) + 1, dtype=np.int64))
    pay = pay.reset_index(drop=True)
    add_labels(labels, "digital_fraud", "payment", pay.loc[pay["_tag"] == "digital_fraud", "payment_id"])
    return pay


# =====================================================================
# Block 7: audit log (who did what in the core system)
# =====================================================================

def build_audit_log(txns, accounts, employees):
    n = C.N_AUDIT_LOG_EVENTS
    mix = C.AUDIT_EVENT_MIX
    frames = []

    # Approvals mirror real checker activity on branch transactions.
    approved = txns[txns["checker_id"].notna() & (txns["approval_status"] == "Approved")]
    a = approved.iloc[rng.choice(len(approved), round(n * mix["APPROVE"]), replace=False)]
    frames.append(pd.DataFrame({"employee_id": a["checker_id"].astype(np.int64).to_numpy(),
                                "event_datetime": a["posting_datetime"].to_numpy(),
                                "event_type": "APPROVE", "entity_type": "transaction",
                                "entity_id": a["txn_id"].to_numpy()}))

    # Overrides: a branch manager forces through a branch transaction.
    branch_txns = txns[txns["channel"] == "Branch"]
    o = branch_txns.iloc[rng.choice(len(branch_txns), round(n * mix["OVERRIDE"]), replace=False)]
    frames.append(pd.DataFrame({"employee_id": PICK["Branch Manager"](o["branch_id"].to_numpy()),
                                "event_datetime": np.minimum(o["posting_datetime"].to_numpy()
                                                             + randint(600, 3 * 3600, len(o)) * SEC, END_OF_RANGE),
                                "event_type": "OVERRIDE", "entity_type": "transaction",
                                "entity_id": o["txn_id"].to_numpy()}))

    # Limit changes on accounts, made by the account's branch manager.
    acc = accounts[accounts["account_status"] == "Active"]
    lc = acc.iloc[rng.choice(len(acc), round(n * mix["LIMIT_CHANGE"]), replace=False)]
    frames.append(pd.DataFrame({"employee_id": PICK["Branch Manager"](lc["branch_id"].to_numpy()),
                                "event_datetime": random_moments(START, END, np.ones(len(lc), bool)),
                                "event_type": "LIMIT_CHANGE", "entity_type": "account",
                                "entity_id": lc["account_id"].to_numpy()}))

    # Logins make up the rest: working days, mostly office hours.
    n_login = n - sum(len(x) for x in frames)
    staff = employees.loc[employees["is_active"] == 1, "employee_id"].to_numpy()
    day = BUSINESS_DAYS[rng.integers(0, len(BUSINESS_DAYS), n_login)]
    hours = np.where(rng.random(n_login) < 0.05, rng.uniform(18, 22, n_login), rng.uniform(8.5, 18, n_login))
    frames.append(pd.DataFrame({"employee_id": rng.choice(staff, n_login),
                                "event_datetime": day.astype("datetime64[s]") + (hours * 3600).astype(np.int64) * SEC,
                                "event_type": "LOGIN", "entity_type": None, "entity_id": None}))

    log = pd.concat(frames, ignore_index=True).sort_values("event_datetime", kind="stable").reset_index(drop=True)
    log["entity_id"] = log["entity_id"].astype("Int64")
    log.insert(0, "log_id", np.arange(1, len(log) + 1, dtype=np.int64))
    return log


# =====================================================================
# Block 8: loans and repayments (normal, delinquency, evergreening, concentration)
# =====================================================================

def build_loans(customers, used_customers, labels):
    n = C.N_LOANS
    n_conc = C.N_CONCENTRATION_BORROWERS
    seasoned = customers[as_days(customers["onboard_date"]) <= END - 120 * DAY]

    product = pick(C.LOAN_PRODUCT_MIX, n - n_conc)
    cust = np.empty(n - n_conc, np.int64)
    for prod, seg in C.LOAN_PRODUCT_SEGMENT.items():
        m = product == prod
        cust[m] = rng.choice(seasoned.loc[seasoned["customer_segment"] == seg, "customer_id"].to_numpy(), m.sum())
    # Concentration: three large corporate borrowers in one sector.
    big = choose(seasoned.loc[(seasoned["customer_segment"] == "Corporate") & ~seasoned["customer_id"].isin(cust),
                              "customer_id"].to_numpy(), n_conc, used_customers, "concentration borrowers")
    product = np.concatenate([product, np.full(n_conc, "Corporate", dtype=object)])
    cust = np.concatenate([cust, big])
    is_conc = np.arange(n) >= n - n_conc

    info = customers.set_index("customer_id").loc[cust]
    branch = info["home_branch_id"].to_numpy()
    onboard = as_days(info["onboard_date"])
    sanction = random_days(np.maximum(np.datetime64(C.LOAN_SANCTION_START), onboard + 30 * DAY), END - 45 * DAY, n)
    sanction[is_conc] = random_days(END - 365 * DAY, END - 90 * DAY, n_conc)
    tenor = np.array([rng.choice(C.LOAN_TENORS[p]) for p in product])   # 3,000 small draws
    tenor[is_conc] = 84
    rate_lo = np.array([C.LOAN_RATE_RANGE[p][0] for p in product])
    rate_hi = np.array([C.LOAN_RATE_RANGE[p][1] for p in product])
    rate = np.round(rng.uniform(rate_lo, rate_hi), 2)
    median = pd.Series(product).map(C.LOAN_SANCTION_MEDIAN).to_numpy(float)
    principal = np.round(median * np.exp(rng.normal(0, C.LOAN_SANCTION_SIGMA, n)), -3)
    sector = np.where(product == "Retail Personal", "Consumer", pick(C.LOAN_SECTOR_WEIGHTS, n)).astype(object)
    sector[is_conc] = C.CONCENTRATION_SECTOR
    behaviour = pick({"good": 1 - C.LATE_PAYER_SHARE - C.DEFAULTER_SHARE,
                      "late": C.LATE_PAYER_SHARE, "default": C.DEFAULTER_SHARE}, n)
    behaviour[is_conc] = "good"

    # ---- monthly repayment schedule up to the end date ----
    s_month = sanction.astype("datetime64[M]")
    due_day = np.minimum((sanction - s_month.astype("datetime64[D]")).astype(np.int64) + 1, 28)
    e_month = END.astype("datetime64[M]")
    end_day = (END - e_month.astype("datetime64[D]")).astype(np.int64) + 1
    n_sched = np.minimum(tenor, (e_month - s_month).astype(np.int64) - (due_day > end_day))
    li = np.repeat(np.arange(n), n_sched)                       # loan index per installment
    k = np.arange(len(li)) - np.repeat(np.cumsum(n_sched) - n_sched, n_sched)   # 0-based installment number
    due = (s_month[li] + k + 1).astype("datetime64[D]") + (due_day[li] - 1) * DAY

    # ---- payment behaviour ----
    m = len(li)
    b = behaviour[li]
    days_late = randint(-3, 5, m)                               # good payers: around the due date
    late_payer = b == "late"
    days_late[late_payer] = np.where(rng.random(late_payer.sum()) < 0.3,
                                     randint(15, 75, late_payer.sum()), randint(-2, 7, late_payer.sum()))
    # Defaulters stop paying at some point; most stopped 3+ months ago, which creates natural 90+ DPD.
    stop_at = np.maximum((rng.random(n) * np.maximum(n_sched - 3, 1)).astype(np.int64), 0)
    unpaid = (b == "default") & (k >= stop_at[li])
    paid_date = due + days_late * DAY
    unpaid |= paid_date > END                                   # cannot pay in the future
    paid_frac = np.where(unpaid, 0.0, 1.0)
    partial = late_payer & ~unpaid & (rng.random(m) < 0.03)
    paid_frac[partial] = np.round(rng.uniform(0.5, 0.9, partial.sum()), 2)
    paid_date = paid_date.astype("datetime64[D]")
    paid_date[unpaid] = np.datetime64("NaT")

    restructure_count = np.zeros(n, np.int64)
    last_restructure = np.full(n, np.datetime64("NaT"), "datetime64[D]")
    first_row = np.cumsum(n_sched) - n_sched

    # ---- planted: evergreening. Arrears cleared by restructuring, again and again, so the loan looks current.
    pool = np.flatnonzero(np.isin(product, ["SME Term", "Working Capital", "Corporate"]) & (behaviour == "good")
                          & ~is_conc & (n_sched >= 20) & (n_sched < tenor))
    ever = choose(pool, C.N_EVERGREEN_LOANS, set(), "evergreening")
    for loan in ever:   # 120 loans, each needing its own restructure dates
        s, cnt = first_row[loan], n_sched[loan]
        wanted = int(rng.integers(C.EVERGREEN_RESTRUCTURES[0], C.EVERGREEN_RESTRUCTURES[1] + 1))
        points = [int(rng.integers(cnt - 8, cnt - 1))]   # latest restructure: 2-8 months before the end
        while len(points) < wanted and points[-1] - 6 >= 3:
            points.append(points[-1] - int(rng.integers(4, 7)))
        for j in points:
            missed = np.arange(s + j - int(rng.integers(2, 4)), s + j)   # 2-3 installments skipped
            restructured_on = due[s + j - 1] + int(rng.integers(10, 26)) * DAY
            paid_date[missed] = restructured_on        # arrears "cleared" by the new restructured facility
            paid_frac[missed] = 1.0
            if j == points[0]:
                last_restructure[loan] = restructured_on
        restructure_count[loan] = len(points)
    add_labels(labels, "evergreening", "loan", 700_001 + ever)

    # ---- a few legitimate single restructures (not labelled) ----
    normal_pool = np.flatnonzero(~np.isin(np.arange(n), ever) & ~is_conc & (n_sched >= 7))
    once = rng.choice(normal_pool, round(n * C.NORMAL_RESTRUCTURE_SHARE), replace=False)
    restructure_count[once] = 1
    last_restructure[once] = due[first_row[once] + randint(3, 5, len(once))] + 5 * DAY

    # ---- balances: standard annuity maths, so outstanding falls as installments are paid ----
    r = rate / 1200
    growth = (1 + r) ** tenor
    emi_factor = r * growth / (growth - 1)                      # installment per 1 BDT of principal
    k_paid = np.bincount(li, paid_frac, minlength=n)
    balance_factor = (growth - (1 + r) ** k_paid) / (growth - 1)   # outstanding per 1 BDT of principal

    # Size the concentration loans so each borrower holds the configured share of the book.
    others = (principal * balance_factor)[~is_conc].sum()
    share = C.CONCENTRATION_BORROWER_SHARE
    principal[is_conc] = np.round(share * others / (1 - n_conc * share) / balance_factor[is_conc], -3)

    due_amount = np.round(principal[li] * emi_factor[li], 2)
    paid_amount = np.round(due_amount * paid_frac, 2)
    outstanding = np.round(principal * balance_factor, 2)

    fully_paid = np.bincount(li, paid_frac < 1, minlength=n) == 0
    closed = (n_sched == tenor) & fully_paid
    outstanding[closed] = 0.0
    months_unpaid = n_sched - stop_at
    written_off = (behaviour == "default") & (months_unpaid >= 12) & (rng.random(n) < C.WRITE_OFF_SHARE)
    status = np.where(closed, "Closed", np.where(written_off, "Written-off", "Active"))

    collateral = principal * np.where(product == "Retail Personal", rng.uniform(0.5, 1.0, n), rng.uniform(0.6, 1.5, n))
    collateral = np.where((product == "Retail Personal") & (rng.random(n) < 0.7), np.nan, np.round(collateral, 2))

    loans = pd.DataFrame({
        "loan_id": 700_001 + np.arange(n),
        "customer_id": cust,
        "branch_id": branch,
        "rm_employee_id": PICK["Relationship Manager"](branch),
        "approved_by_id": PICK["Branch Manager"](branch),
        "product_type": product,
        "sector": sector,
        "sanction_date": sanction,
        "sanction_amount_bdt": principal,
        "outstanding_bdt": outstanding,
        "interest_rate_pct": rate,
        "tenor_months": tenor,
        "collateral_value_bdt": collateral,
        "restructure_count": restructure_count,
        "last_restructure_date": last_restructure,
        "loan_status": status,
        "_concentration": is_conc,
    })
    repayments = pd.DataFrame({
        "repayment_id": np.arange(1, m + 1, dtype=np.int64),
        "loan_id": 700_001 + li,
        "due_date": due,
        "paid_date": paid_date,
        "due_amount_bdt": due_amount,
        "paid_amount_bdt": paid_amount,
    })
    return loans, repayments


# =====================================================================
# Block 9: validation (schema from DDL + business rules). Fails loudly.
# =====================================================================

def parse_ddl():
    """Read column name, type, NOT NULL, PK and FK for every table in the DDL files."""
    schema = {}
    for path in DDL_FILES:
        sql = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        for m in re.finditer(r"CREATE TABLE\s+(\w+)\.(\w+)\s*\((.*?)\n\);", sql, re.S):
            cols = []
            for line in m.group(3).splitlines():
                line = line.strip().rstrip(",")
                if not line or line.upper().startswith("CONSTRAINT"):
                    continue
                cm = re.match(r"\[?(\w+)\]?\s+(\w+(?:\([\d,\s]+\))?)(.*)", line)
                rest = cm.group(3).upper()
                fk = re.search(r"REFERENCES\s+(\w+)\.(\w+)\((\w+)\)", cm.group(3), re.I)
                cols.append({"name": cm.group(1), "type": cm.group(2).upper().replace(" ", ""),
                             "not_null": "NOT NULL" in rest or "PRIMARY KEY" in rest,
                             "pk": "PRIMARY KEY" in rest,
                             "fk": (f"{fk[1]}.{fk[2]}", fk[3]) if fk else None})
            schema[f"{m[1]}.{m[2]}"] = cols
    return schema


INT_RANGES = {"TINYINT": (0, 255), "SMALLINT": (-2**15, 2**15 - 1),
              "INT": (-2**31, 2**31 - 1), "BIGINT": (-2**63, 2**63 - 1)}


def type_problem(s, sql_type):
    """Return a description of the first way `s` breaks the SQL type, or None."""
    base = sql_type.split("(")[0]
    args = [int(x) for x in re.findall(r"\d+", sql_type)]
    v = s.dropna()
    if base in INT_RANGES:
        if not pd.api.types.is_integer_dtype(s):
            return f"dtype {s.dtype} is not integer"
        lo, hi = INT_RANGES[base]
        if len(v) and (v.min() < lo or v.max() > hi):
            return f"value outside {base} range"
    elif base == "BIT":
        if not v.isin([0, 1]).all():
            return "BIT column holds values other than 0/1"
    elif base in ("VARCHAR", "NVARCHAR", "CHAR"):
        txt = v.astype(str)
        if len(txt) and txt.str.len().max() > args[0]:
            return f"text longer than {args[0]}"
        if base == "CHAR" and (txt.str.len() != args[0]).any():
            return f"CHAR({args[0]}) value with the wrong length"
        if base != "NVARCHAR" and not txt.map(str.isascii).all():
            return "non-ASCII text in a VARCHAR column"
    elif base == "DECIMAL":
        p, sc = args
        if not pd.api.types.is_numeric_dtype(s):
            return f"dtype {s.dtype} is not numeric"
        if (v.abs() >= 10 ** (p - sc)).any():
            return f"value too large for DECIMAL({p},{sc})"
        if not np.allclose(v, v.round(sc)):
            return f"more than {sc} decimal places"
    elif base in ("DATE", "DATETIME2"):
        if not pd.api.types.is_datetime64_any_dtype(s):
            return f"dtype {s.dtype} is not a date/time"
        if base == "DATE" and (v != v.dt.normalize()).any():
            return "DATE column has a time part"
        if base == "DATETIME2" and (v != v.dt.floor("s")).any():
            return "DATETIME2(0) value has fractions of a second"
    return None


def validate(tables, schema):
    errors = []

    # ---- 1. structural checks driven by the DDL ----
    for key, df in tables.items():
        cols = schema[key]
        missing = [c["name"] for c in cols if c["name"] not in df.columns]
        if missing:
            errors.append(f"{key}: missing columns {missing}")
            continue
        for c in cols:
            s = df[c["name"]]
            where = f"{key}.{c['name']}"
            if c["not_null"] and s.isna().any():
                errors.append(f"{where}: {int(s.isna().sum())} NULLs in a NOT NULL column")
            if c["pk"] and s.duplicated().any():
                errors.append(f"{where}: duplicate primary key values")
            problem = type_problem(s, c["type"])
            if problem:
                errors.append(f"{where}: {problem}")
            if c["fk"]:
                parent, pcol = c["fk"]
                orphans = ~s.dropna().isin(tables[parent][pcol])
                if orphans.any():
                    errors.append(f"{where}: {int(orphans.sum())} values not found in {parent}.{pcol}")

    if errors:
        return errors   # business checks assume the structure is sound

    # ---- 2. business-rule checks ----
    t = tables["core.fact_transaction"]
    p = tables["core.fact_digital_payment"]
    a = tables["core.dim_account"].set_index("account_id")
    e = tables["core.dim_employee"].set_index("employee_id")
    loans = tables["core.fact_loan"]
    rep = tables["core.fact_loan_repayment"]
    lab = tables["label.anomaly_truth"]

    def check(ok, msg):
        if not ok:
            errors.append(msg)

    start_s, end_s = np.datetime64(START, "s"), END_OF_RANGE
    for name, s in [("txn_datetime", t["txn_datetime"]), ("posting_datetime", t["posting_datetime"]),
                    ("payment_datetime", p["payment_datetime"]),
                    ("event_datetime", tables["core.fact_audit_log"]["event_datetime"])]:
        check(s.between(start_s, end_s).all(), f"{name} outside the date range")
    for key, df in tables.items():
        for c in schema[key]:
            if c["type"] in ("DATE",) or c["type"].startswith("DATETIME2"):
                check((df[c["name"]].dropna() <= end_s).all(), f"{key}.{c['name']} has dates after the range end")
    check((t["posting_datetime"] >= t["txn_datetime"]).all(), "posting_datetime earlier than txn_datetime")
    check(not is_weekend(t.loc[t["channel"] == "Branch", "txn_datetime"].to_numpy()).any(),
          "branch transactions on a weekend")
    check((t["amount_bdt"] > 0).all() and (p["amount_bdt"] > 0).all(), "non-positive transaction/payment amounts")
    check((loans["sanction_amount_bdt"] > 0).all() and (rep["due_amount_bdt"] > 0).all(), "non-positive loan amounts")
    check((rep["paid_amount_bdt"] >= 0).all() and (loans["outstanding_bdt"] >= 0).all(), "negative loan balances")
    check((rep["paid_date"].isna() == (rep["paid_amount_bdt"] == 0)).all(), "paid_date and paid_amount disagree")
    check((as_days(t["txn_datetime"]) >= as_days(a.loc[t["account_id"], "open_date"])).all(),
          "transaction before its account was opened")
    check((as_days(p["payment_datetime"]) >= as_days(a.loc[p["account_id"], "open_date"])).all(),
          "payment before its account was opened")

    # Labels point at real rows.
    targets = {"account": a.index, "transaction": t["txn_id"], "loan": loans["loan_id"],
               "customer": tables["core.dim_customer"]["customer_id"], "payment": p["payment_id"]}
    for et, ids in lab.groupby("entity_type")["entity_id"]:
        check(ids.isin(targets[et]).all(), f"label rows for {et} point at missing ids")
    check(not lab.duplicated(["anomaly_type", "entity_type", "entity_id"]).any(), "duplicate label rows")
    labelled = lambda kind: lab.loc[lab["anomaly_type"] == kind, "entity_id"]

    # Only reactivated dormant accounts transact; closed/dormant accounts make no digital payments.
    status = a.loc[t["account_id"], "account_status"].to_numpy()
    check(t.loc[status != "Active", "account_id"].isin(labelled("dormant_reactivation")).all(),
          "transactions on dormant/closed accounts that are not labelled")
    check((a.loc[p["account_id"], "account_status"] == "Active").all(), "digital payments on inactive accounts")

    # Maker-checker violations exist only where planted.
    br = t[t["approval_status"] == "Approved"]
    checker_role = br["checker_id"].map(e["role"])
    bad = br["checker_id"].isna() | (checker_role != "Checker") | (br["checker_id"] == br["maker_id"])
    check(set(br.loc[bad.fillna(True), "txn_id"]) == set(labelled("maker_checker_bypass")),
          "maker-checker violations do not match the planted labels")

    # Each planted pattern really has its defining feature.
    s_ids = labelled("structuring")
    d = t[t["account_id"].isin(s_ids) & (t["txn_type"] == "CASH_DEPOSIT")
          & t["amount_bdt"].between(C.STRUCTURING_BAND[0] * C.STRUCTURING_THRESHOLD,
                                    C.STRUCTURING_BAND[1] * C.STRUCTURING_THRESHOLD)]
    span = d.groupby("account_id")["txn_datetime"].agg(lambda x: (x.max() - x.min()).days)
    n_dep = d.groupby("account_id").size()
    check(len(n_dep) == len(s_ids) and (n_dep >= 4).all() and (span < C.STRUCTURING_WINDOW_DAYS).all(),
          "structuring accounts lack 4+ in-band deposits within the window")

    dr = t[t["account_id"].isin(labelled("dormant_reactivation"))]
    gap = (as_days(dr["txn_datetime"]) - as_days(a.loc[dr["account_id"], "last_activity_date"])).astype(np.int64)
    check((gap >= C.DORMANCY_DAYS).all() and (dr["amount_bdt"] >= C.DORMANT_REACTIVATION_AMOUNT[0]).all()
          and (a.loc[dr["account_id"], "account_status"] == "Dormant").all(),
          "dormant reactivation rows do not look dormant/large")

    check((loans.set_index("loan_id").loc[labelled("evergreening"), "restructure_count"] >= 2).all(),
          "evergreening loans with fewer than 2 restructures")

    ratio = high_risk_cash_ratio(t, tables)
    check((ratio >= 5).all(), f"high_risk_cash customers below 5x segment average (min {ratio.min():.1f}x)")

    fraud_rate = (lab["anomaly_type"] == "digital_fraud").sum() / len(p)
    check(0.01 <= fraud_rate <= 0.02, f"digital fraud rate {fraud_rate:.2%} outside 1-2%")
    return errors


def high_risk_cash_ratio(t, tables):
    cust = tables["core.dim_customer"].set_index("customer_id")
    cash = t[t["txn_type"].str.startswith("CASH")]
    owner = tables["core.dim_account"].set_index("account_id").loc[cash["account_id"], "customer_id"].to_numpy()
    vol = cash.groupby(owner)["amount_bdt"].sum().reindex(cust.index, fill_value=0.0)
    avg = vol.groupby(cust["customer_segment"]).mean()
    ids = tables["label.anomaly_truth"].query("anomaly_type == 'high_risk_cash'")["entity_id"]
    return vol.loc[ids] / avg.reindex(cust.loc[ids, "customer_segment"]).to_numpy()


# =====================================================================
# Output
# =====================================================================

def write_csv(df, cols, path):
    out = df[[c["name"] for c in cols]].copy()
    for c in cols:
        if c["type"] == "DATE":
            out[c["name"]] = out[c["name"]].dt.strftime("%Y-%m-%d")
        elif c["type"].startswith("DATETIME2"):
            out[c["name"]] = out[c["name"]].dt.strftime("%Y-%m-%d %H:%M:%S")
    out.to_csv(path, index=False, float_format="%.2f", lineterminator="\n")


def summary(tables, label_df, decoy_counts, elapsed):
    print("\n=== Sentinel Bank synthetic data: summary ===")
    print("\nRows per table")
    for key, df in tables.items():
        print(f"  {key:<28}{len(df):>10,}")
    print("\nPlanted anomalies (label.anomaly_truth)")
    for (kind, et), cnt in label_df.groupby(["anomaly_type", "entity_type"]).size().items():
        print(f"  {kind:<24}{et:<13}{cnt:>7,}")
    p = tables["core.fact_digital_payment"]
    n_fraud = (label_df["anomaly_type"] == "digital_fraud").sum()
    print(f"\nDigital fraud rate: {n_fraud:,} / {len(p):,} = {n_fraud / len(p):.2%}")

    loans = tables["core.fact_loan"]
    rep = tables["core.fact_loan_repayment"]
    open_rep = rep[rep["paid_amount_bdt"] < rep["due_amount_bdt"]]
    oldest = open_rep.groupby("loan_id")["due_date"].min()
    dpd = (np.datetime64(END, "s") - oldest.to_numpy()).astype("timedelta64[D]").astype(int)
    print(f"Loans 90+ days past due (natural, unlabelled): {(dpd >= 90).sum():,}")
    total = loans["outstanding_bdt"].sum()
    top = loans.groupby("customer_id")["outstanding_bdt"].sum().nlargest(3) / total
    sec = loans.groupby("sector")["outstanding_bdt"].sum().sort_values(ascending=False) / total
    print(f"Concentration: top 3 borrowers hold {', '.join(f'{x:.1%}' for x in top)} of outstanding; "
          f"top sector '{sec.index[0]}' holds {sec.iloc[0]:.1%}")
    ratio = high_risk_cash_ratio(tables["core.fact_transaction"], tables)
    print(f"High-risk cash customers: {ratio.min():.1f}x to {ratio.max():.1f}x their segment's average")
    print("\nDecoys (legitimate, not labelled): " + ", ".join(f"{k} {v:,}" for k, v in decoy_counts.items()))
    print(f"\nWritten to {OUT_DIR}  ({elapsed:.1f}s)")


# =====================================================================
# Main
# =====================================================================

def main():
    t0 = time.time()
    schema = parse_ddl()
    labels = []
    used_accounts, used_customers = set(), set()

    dim_date = build_dim_date()
    branches = build_dim_branch()
    employees = build_dim_employee(branches)
    for role in ["Maker", "Teller", "Checker", "Relationship Manager", "Branch Manager"]:
        PICK[role] = make_picker(employees, [role])
    PICK["NotChecker"] = make_picker(employees, ["Relationship Manager", "Branch Manager"])

    customers, accounts = build_customers_and_accounts(branches)
    acct = accounts.set_index("account_id")
    branch_ids = branches["branch_id"].to_numpy()

    # Transactions: normal, decoys, then anomalies (high-risk cash last, so "average" includes everyone else).
    parts = [build_normal_transactions(accounts, acct, branch_ids)]
    decoy_cash = decoy_cash_businesses(accounts, acct, used_accounts)
    decoy_transfer = decoy_heavy_transfers(accounts, acct, used_accounts)
    parts += [decoy_cash, decoy_transfer,
              plant_structuring(accounts, acct, used_accounts, labels, branch_ids),
              plant_rapid_in_out(accounts, acct, used_accounts, labels),
              plant_dormant_reactivation(accounts, acct, used_accounts, labels)]
    so_far = pd.concat(parts, ignore_index=True)
    parts.append(plant_high_risk_cash(so_far, accounts, acct, customers, used_accounts, labels))
    txns = pd.concat(parts, ignore_index=True).sort_values(["txn_datetime", "account_id"], kind="stable")
    txns = txns.reset_index(drop=True)
    txns.insert(0, "txn_id", np.arange(1, len(txns) + 1, dtype=np.int64))
    plant_maker_checker_bypass(txns, labels)

    payments = build_digital_payments(accounts, acct, branches, labels)
    audit_log = build_audit_log(txns, accounts, employees)
    loans, repayments = build_loans(customers, used_customers, labels)

    # Last activity for active accounts comes from the activity we generated.
    last_txn = txns.groupby("account_id")["txn_datetime"].max()
    last_pay = payments[payments["payment_status"] == "Success"].groupby("account_id")["payment_datetime"].max()
    last_seen = pd.concat([last_txn, last_pay], axis=1).max(axis=1)
    active = accounts["account_status"] == "Active"
    seen = accounts.loc[active, "account_id"].map(last_seen)
    accounts.loc[active, "last_activity_date"] = seen.fillna(accounts.loc[active, "open_date"]).dt.normalize()

    label_df = pd.concat(labels, ignore_index=True)
    label_df.insert(0, "truth_id", np.arange(1, len(label_df) + 1, dtype=np.int64))

    tables = {
        "core.dim_date": dim_date,
        "core.dim_branch": branches,
        "core.dim_employee": employees,
        "core.dim_customer": customers,
        "core.dim_account": accounts,
        "core.fact_transaction": txns,
        "core.fact_loan": loans,
        "core.fact_loan_repayment": repayments,
        "core.fact_digital_payment": payments,
        "core.fact_audit_log": audit_log,
        "label.anomaly_truth": label_df,
    }
    errors = validate(tables, schema)
    if errors:
        raise SystemExit("VALIDATION FAILED - no files written:\n  - " + "\n  - ".join(errors))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for key, df in tables.items():
        name = key.split(".")[1] if key.startswith("core.") else key.replace(".", "_")
        write_csv(df, schema[key], OUT_DIR / f"{name}.csv")

    decoys = {"cash-business deposits": len(decoy_cash), "payroll-style transfers": len(decoy_transfer),
              "night payments": int((payments["_tag"] == "decoy").sum())}
    summary(tables, label_df, decoys, time.time() - t0)


if __name__ == "__main__":
    main()
