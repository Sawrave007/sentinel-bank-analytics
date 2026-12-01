"""
Settings for the Sentinel Bank synthetic data generator (roadmap step 1.4).

Every volume, date, rate and anomaly count lives here so the dataset can be
scaled or tuned without touching generate_data.py.
Sentinel Bank is fictional and every name, ID and amount is synthetic.
"""
from datetime import date

# ---------------------------------------------------------------- general
SEED = 42                      # fixed seed: same inputs -> identical CSVs every run
START_DATE = date(2025, 12, 1)
END_DATE = date(2026, 11, 30)
OUTPUT_DIR = "data/raw"        # relative to the project root

# Banks in Bangladesh close on Friday and Saturday (ISO weekday: Mon=1 ... Sun=7).
WEEKEND_DAYS = (5, 6)
BRANCH_OPEN_HOUR, BRANCH_CLOSE_HOUR = 10, 17

# ---------------------------------------------------------------- volumes
N_CUSTOMERS = 20_000
N_ACCOUNTS = 30_000
N_TRANSACTIONS = 400_000       # normal transactions; anomalies and decoys add a few thousand on top
N_DIGITAL_PAYMENTS = 200_000   # total, including fraud and decoys
N_LOANS = 3_000
N_AUDIT_LOG_EVENTS = 60_000
EMPLOYEES_PER_BRANCH = (8, 12)  # inclusive range

# ---------------------------------------------------------------- customers
SEGMENT_MIX = {"Retail": 0.85, "SME": 0.12, "Corporate": 0.03}
RISK_MIX = {"Low": 0.80, "Medium": 0.15, "High": 0.05}
PEP_RATE = 0.01                # PEPs are always rated High risk
KYC_MIX = {"Complete": 0.90, "Incomplete": 0.06, "Expired": 0.04}
KYC_REVIEW_CYCLE_DAYS = 1095   # illustrative; verify against current guidance

# ---------------------------------------------------------------- accounts
ACCOUNT_TYPE_MIX = {
    "Retail":    {"Savings": 0.70, "Current": 0.18, "Fixed Deposit": 0.12},
    "SME":       {"Savings": 0.15, "Current": 0.80, "Fixed Deposit": 0.05},
    "Corporate": {"Savings": 0.05, "Current": 0.90, "Fixed Deposit": 0.05},
}
DORMANT_RATE = 0.05
CLOSED_RATE = 0.02
NEW_ACCOUNT_RATE = 0.12        # share of active accounts opened inside the date range
DORMANCY_DAYS = 365            # illustrative; verify against current Bangladesh Bank guidance

# ---------------------------------------------------------------- normal transactions
TXN_TYPE_MIX = {"CASH_DEPOSIT": 0.30, "CASH_WITHDRAWAL": 0.30, "TRANSFER_IN": 0.20, "TRANSFER_OUT": 0.20}
CHANNEL_MIX_BY_TYPE = {
    "CASH_DEPOSIT":    {"Branch": 0.85, "ATM": 0.15},
    "CASH_WITHDRAWAL": {"Branch": 0.35, "ATM": 0.65},
    "TRANSFER_IN":     {"Branch": 0.25, "Internet": 0.35, "Mobile": 0.40},
    "TRANSFER_OUT":    {"Branch": 0.25, "Internet": 0.35, "Mobile": 0.40},
}
# Lognormal amounts: median (BDT) per customer segment, multiplied per account type.
TXN_AMOUNT_MEDIAN = {"Retail": 8_000, "SME": 60_000, "Corporate": 250_000}
TXN_AMOUNT_TYPE_FACTOR = {"Savings": 1.0, "Current": 1.4, "Fixed Deposit": 3.0}
TXN_AMOUNT_SIGMA = 1.0
ATM_MAX_AMOUNT = 50_000
# How busy an account is, relative to a retail savings account.
ACTIVITY_SEGMENT_FACTOR = {"Retail": 1.0, "SME": 3.0, "Corporate": 6.0}
ACTIVITY_TYPE_FACTOR = {"Savings": 1.0, "Current": 1.5, "Fixed Deposit": 0.05}
INTERNAL_COUNTERPARTY_SHARE = 0.70   # transfers to/from another Sentinel Bank account
OTHER_BRANCH_SHARE = 0.08            # branch visits away from the home branch
PENDING_RATE_LAST_DAYS = 0.30        # branch txns in the last 2 days still awaiting a checker

# Time-of-day for self-service channels (ATM / Internet / Mobile / digital payments)
EVENING_SHARE = 0.18           # 19:00-23:30
NIGHT_SHARE = 0.01             # 00:00-06:00, small and legitimate

# ---------------------------------------------------------------- digital payments
DIGITAL_USER_SHARE = 0.60      # share of active savings/current accounts that pay digitally
DIGITAL_CHANNEL_MIX = {"Card": 0.45, "MFS": 0.40, "Internet": 0.15}
MERCHANT_CATEGORIES = {
    "Card": ["Grocery", "Restaurant", "Fuel", "Clothing", "Pharmacy", "Electronics", "Online Shopping", "Travel"],
    "MFS": ["P2P Transfer", "Mobile Recharge", "Utility Bill", "Grocery", "Ride Sharing"],
    "Internet": ["Utility Bill", "Online Shopping", "Education Fees", "Insurance Premium", "Travel"],
}
PAYMENT_AMOUNT_MEDIAN = 1_500
PAYMENT_AMOUNT_SIGMA = 1.1
PAYMENT_MAX_AMOUNT = 500_000
NORMAL_FAILED_RATE = 0.02
FAILURE_REASONS = ["Insufficient funds", "Network timeout", "Incorrect PIN", "Card expired",
                   "Daily limit exceeded", "OTP failed"]

# ---------------------------------------------------------------- audit log
AUDIT_EVENT_MIX = {"LOGIN": 0.62, "APPROVE": 0.33, "OVERRIDE": 0.03, "LIMIT_CHANGE": 0.02}

# ---------------------------------------------------------------- loans
LOAN_SANCTION_START = date(2022, 1, 1)   # loans carry repayment history from before the range
LOAN_PRODUCT_MIX = {"Retail Personal": 0.35, "SME Term": 0.30, "Working Capital": 0.20, "Corporate": 0.15}
LOAN_PRODUCT_SEGMENT = {"Retail Personal": "Retail", "SME Term": "SME",
                        "Working Capital": "SME", "Corporate": "Corporate"}
LOAN_SANCTION_MEDIAN = {"Retail Personal": 300_000, "SME Term": 3_000_000,
                        "Working Capital": 5_000_000, "Corporate": 50_000_000}
LOAN_SANCTION_SIGMA = 0.8
LOAN_TENORS = {"Retail Personal": [12, 24, 36, 48, 60], "SME Term": [24, 36, 48, 60],
               "Working Capital": [12, 24], "Corporate": [36, 48, 60, 84]}
LOAN_RATE_RANGE = {"Retail Personal": (12.0, 15.0), "SME Term": (10.0, 14.0),
                   "Working Capital": (10.0, 13.0), "Corporate": (9.0, 12.0)}   # illustrative
LOAN_SECTOR_WEIGHTS = {   # business loans; retail personal loans use "Consumer"
    "Textiles & RMG": 0.30, "Trade & Commerce": 0.20, "Agriculture": 0.12, "Manufacturing": 0.12,
    "Construction": 0.10, "Transport": 0.08, "Services": 0.08,
}
LATE_PAYER_SHARE = 0.12        # pay, but often 15-75 days late
DEFAULTER_SHARE = 0.05         # stop paying at some point -> natural 90+ days past due
NORMAL_RESTRUCTURE_SHARE = 0.03   # one legitimate restructure, not labelled
WRITE_OFF_SHARE = 0.40         # of defaulters unpaid for 12+ months

# ---------------------------------------------------------------- planted anomalies
STRUCTURING_THRESHOLD = 1_000_000   # cash reporting threshold (BDT); verify against current Bangladesh Bank guidance
N_STRUCTURING_ACCOUNTS = 150
STRUCTURING_DEPOSITS = (4, 8)
STRUCTURING_BAND = (0.85, 0.99)     # each deposit as a share of the threshold
STRUCTURING_WINDOW_DAYS = 7

N_RAPID_IN_OUT_ACCOUNTS = 80
RAPID_CYCLES = (3, 5)
RAPID_IN_AMOUNT = (500_000, 5_000_000)
RAPID_OUT_SHARE = (0.90, 0.99)
RAPID_MAX_HOURS = 24

N_DORMANT_REACTIVATIONS = 100
DORMANT_REACTIVATION_AMOUNT = (500_000, 3_000_000)
REACTIVATION_WINDOW_DAYS = 60

N_MAKER_CHECKER_BYPASS = 300

N_EVERGREEN_LOANS = 120
EVERGREEN_RESTRUCTURES = (2, 3)

N_CONCENTRATION_BORROWERS = 3
CONCENTRATION_BORROWER_SHARE = 0.07   # each of the 3 borrowers' share of total outstanding
CONCENTRATION_SECTOR = "Textiles & RMG"

N_HIGH_RISK_CASH_CUSTOMERS = 60
HIGH_RISK_CASH_MULTIPLE = (6, 12)     # cash volume vs their segment's average (rule threshold is 5x)

FRAUD_RATE = 0.015
FRAUD_MIX = {"burst": 0.50, "failed_then_success": 0.35, "night_high_value": 0.15}
BURST_SIZE = (10, 15)
BURST_WINDOW_MINUTES = 10
FAILED_ATTEMPTS = (5, 8)
FRAUD_NIGHT_HOURS = (2, 4)
FRAUD_NIGHT_AMOUNT = (80_000, 400_000)

# ---------------------------------------------------------------- decoys (legitimate, NOT labelled)
N_DECOY_CASH_BUSINESSES = 40
N_DECOY_HEAVY_TRANSFER_CUSTOMERS = 20
N_DECOY_NIGHT_PAYMENTS = 30

# ---------------------------------------------------------------- reference data
# (name, division, district, branch_type). Fictional branches of a fictional bank.
BRANCHES = [
    ("Motijheel", "Dhaka", "Dhaka", "Urban"),
    ("Gulshan", "Dhaka", "Dhaka", "Urban"),
    ("Dhanmondi", "Dhaka", "Dhaka", "Urban"),
    ("Uttara", "Dhaka", "Dhaka", "Urban"),
    ("Mirpur", "Dhaka", "Dhaka", "Urban"),
    ("Tongi", "Dhaka", "Gazipur", "Semi-urban"),
    ("Narayanganj Sadar", "Dhaka", "Narayanganj", "Urban"),
    ("Savar", "Dhaka", "Dhaka", "Semi-urban"),
    ("Tangail Sadar", "Dhaka", "Tangail", "Semi-urban"),
    ("Agrabad", "Chattogram", "Chattogram", "Urban"),
    ("Khatunganj", "Chattogram", "Chattogram", "Urban"),
    ("Cumilla Sadar", "Chattogram", "Cumilla", "Semi-urban"),
    ("Cox's Bazar", "Chattogram", "Cox's Bazar", "Semi-urban"),
    ("Feni Sadar", "Chattogram", "Feni", "Rural"),
    ("Zindabazar", "Sylhet", "Sylhet", "Urban"),
    ("Moulvibazar", "Sylhet", "Moulvibazar", "Rural"),
    ("Shaheb Bazar", "Rajshahi", "Rajshahi", "Urban"),
    ("Bogura Sadar", "Rajshahi", "Bogura", "Semi-urban"),
    ("Khulna Sadar", "Khulna", "Khulna", "Urban"),
    ("Jashore Sadar", "Khulna", "Jashore", "Semi-urban"),
    ("Barishal Sadar", "Barishal", "Barishal", "Semi-urban"),
    ("Bhola", "Barishal", "Bhola", "Rural"),
    ("Rangpur Sadar", "Rangpur", "Rangpur", "Semi-urban"),
    ("Dinajpur", "Rangpur", "Dinajpur", "Rural"),
    ("Mymensingh Sadar", "Mymensingh", "Mymensingh", "Semi-urban"),
]
BRANCH_TYPE_WEIGHT = {"Urban": 3.0, "Semi-urban": 2.0, "Rural": 1.0}   # where customers bank
FOREIGN_CITIES = ["Kolkata", "Dubai", "Singapore", "Kuala Lumpur", "London"]

# Romanized Bangladeshi names (Faker's bn_BD locale returns Bengali script,
# which does not fit the VARCHAR name columns).
FIRST_NAMES_MALE = [
    "Abdul", "Rahim", "Karim", "Habib", "Jamal", "Kamal", "Rafiq", "Shafiq", "Mizanur", "Anisur",
    "Mahbub", "Shahidul", "Tanvir", "Imran", "Arif", "Faisal", "Sabbir", "Rakib", "Nayeem", "Sajid",
    "Tanim", "Fahim", "Mehedi", "Rashed", "Ziaul", "Monirul", "Nazmul", "Sohel", "Rubel", "Shakil",
    "Asif", "Touhid", "Masud", "Jahid", "Riyad", "Sakib",
]
FIRST_NAMES_FEMALE = [
    "Fatema", "Ayesha", "Nasrin", "Sharmin", "Taslima", "Rokeya", "Shirin", "Jannatul", "Farzana", "Sadia",
    "Nusrat", "Tahmina", "Shamima", "Rumana", "Sumaiya", "Mahmuda", "Afroza", "Nazia", "Tania", "Lubna",
    "Maliha", "Rehana", "Sabina", "Moushumi", "Israt", "Tasnim", "Anika", "Shanta", "Purnima", "Dilruba",
]
LAST_NAMES = [
    "Rahman", "Hossain", "Ahmed", "Islam", "Uddin", "Chowdhury", "Khan", "Alam", "Haque", "Miah",
    "Sarkar", "Talukder", "Bhuiyan", "Mollah", "Sheikh", "Akter", "Begum", "Kabir", "Siddique", "Mridha",
    "Howlader", "Majumder", "Das", "Roy", "Saha", "Paul", "Biswas", "Barua", "Chakma", "Karim",
]
BUSINESS_NAME_WORDS = [
    "Shapla", "Kadam", "Doel", "Shimul", "Hijol", "Surma", "Teesta", "Rupsha", "Madhumati", "Gorai",
    "Kashbon", "Nilgiri", "Shonali Dhan", "Sabuj Bangla", "Notun Din", "Ekota", "Shoptorshi", "Rongdhonu",
    "Ichamati", "Atrai", "Kushiyara", "Dhaleshwari", "Pakhi", "Projapoti",
]
BUSINESS_NAME_SUFFIXES = [
    "Traders", "Textiles", "Agro", "Enterprise", "Fisheries", "Poultry", "Steel", "Builders",
    "Garments", "Pharma", "Logistics", "Foods", "Knitwear", "Packaging", "Electronics",
]
OCCUPATIONS = [
    "Service Holder", "Teacher", "Doctor", "Engineer", "Shopkeeper", "Farmer", "Student", "Housewife",
    "Government Employee", "Garment Worker", "Driver", "Nurse", "Retired", "Freelancer", "Lawyer",
    "Expatriate Worker",
]
