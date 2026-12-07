"""
scripts/generate_edge_case_data.py
Generates a large synthetic Card Risk dataset with explicit fraud & benign edge cases
covering Rules R1, R2, R3, R4, missing-evidence cases, and conflicting-signal cases.

Usage:
    .\venv\Scripts\python.exe scripts\generate_edge_case_data.py
    .\venv\Scripts\python.exe scripts\generate_edge_case_data.py --customers 100 --txns 1000
"""

import argparse
import csv
import os
import random
from datetime import datetime, timedelta
from pathlib import Path

RANDOM_SEED = 42


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def generate_dataset(out_dir: Path, num_customers: int = 60, num_bg_txns: int = 600) -> dict:
    random.seed(RANDOM_SEED)
    _ensure_dir(out_dir)
    notes_dir = out_dir / "notes"
    _ensure_dir(notes_dir)

    base_date = datetime(2026, 9, 1, 9, 0, 0)

    # 1. Merchants (mix of normal, high-risk, foreign, and everyday)
    merchants = []
    merchant_templates = [
        ("M-101", "Apex Electronics", "Electronics", "Mumbai", "IN", "LOW"),
        ("M-102", "Luxe Gold & Jewels", "Jewelry", "Dubai", "AE", "HIGH"),
        ("M-103", "QuickCrypto Exchange", "Crypto/Digital", "Singapore", "SG", "HIGH"),
        ("M-104", "Metro Transit", "Transit", "Mumbai", "IN", "LOW"),
        ("M-105", "Daily Fresh Mart", "Grocery", "Bengaluru", "IN", "LOW"),
        ("M-106", "Global Gaming Topup", "Digital Goods", "London", "GB", "MEDIUM"),
        ("M-107", "Orbit Travel Agency", "Travel", "Delhi", "IN", "LOW"),
        ("M-108", "NightOwl Luxury Club", "Entertainment", "Bangkok", "TH", "HIGH"),
    ]
    for m_id, name, cat, city, country, risk in merchant_templates:
        merchants.append({
            "merchant_id": m_id,
            "merchant_name": name,
            "category": cat,
            "city": city,
            "country": country,
            "risk_tier": risk,
        })
    for i in range(109, 145):
        merchants.append({
            "merchant_id": f"M-{i}",
            "merchant_name": f"Merchant_{i}",
            "category": random.choice(["Retail", "Dining", "Fuel", "Pharmacy", "Apparel", "Electronics"]),
            "city": random.choice(["Mumbai", "Delhi", "Bengaluru", "Pune", "Chennai", "Hyderabad"]),
            "country": "IN",
            "risk_tier": random.choice(["LOW", "LOW", "LOW", "MEDIUM"]),
        })

    # 2. Customers, Cards, Contacts
    customers = []
    cards = []
    contacts = []
    first_names = ["Aarav", "Priya", "Rohan", "Neha", "Vikram", "Ananya", "Karan", "Meera", "Siddharth", "Pooja"]
    last_names = ["Sharma", "Patel", "Nair", "Verma", "Reddy", "Kulkarni", "Joshi", "Mehta", "Gupta", "Iyer"]

    for idx in range(1, num_customers + 1):
        cid = f"C{2000 + idx}"
        full_name = f"{random.choice(first_names)} {random.choice(last_names)}"
        is_vip = idx <= 10
        credit_limit = random.choice([300000, 500000, 800000]) if is_vip else random.choice([50000, 100000, 150000, 200000])
        customers.append({
            "customer_id": cid,
            "full_name": full_name,
            "segment": "VIP" if is_vip else "RETAIL",
            "kyc_status": "VERIFIED",
            "risk_rating": "LOW",
            "city": random.choice(["Mumbai", "Delhi", "Bengaluru", "Pune"]),
        })
        cards.append({
            "card_id": f"CARD-{4000 + idx}",
            "customer_id": cid,
            "card_type": "PLATINUM" if is_vip else "GOLD",
            "credit_limit": credit_limit,
            "status": "ACTIVE",
        })
        contacts.append({
            "customer_id": cid,
            "email": f"{full_name.lower().replace(' ', '.')}.{idx}@example.com",
            "phone": f"+9198{random.randint(10000000, 99999999)}",
        })

    txns = []
    repayments = []
    events = []
    disputes = []
    notes_created = 0

    def add_note(note_id: str, cid: str, text: str) -> None:
        nonlocal notes_created
        (notes_dir / f"{note_id}.txt").write_text(
            f"Customer ID: {cid}\nNote ID: {note_id}\n{text}\n",
            encoding="utf-8",
        )
        notes_created += 1

    # 3. Background normal transactions & repayments
    txn_seq = 1
    rep_seq = 1
    evt_seq = 1
    disp_seq = 1

    for _ in range(num_bg_txns):
        cid = f"C{2000 + random.randint(1, num_customers)}"
        m = random.choice([m for m in merchants if m["risk_tier"] == "LOW"])
        ts = base_date + timedelta(days=random.randint(0, 14), hours=random.randint(0, 23), minutes=random.randint(0, 59))
        txns.append({
            "txn_id": f"TXN-{txn_seq:05d}",
            "customer_id": cid,
            "card_id": f"CARD-{4000 + int(cid[1:]) - 2000}",
            "merchant_id": m["merchant_id"],
            "amount": round(random.uniform(150, 4500), 2),
            "currency": "INR",
            "txn_timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "channel": random.choice(["POS", "ONLINE", "TAP"]),
            "status": "APPROVED",
        })
        txn_seq += 1

    for _ in range(max(40, num_customers)):
        cid = f"C{2000 + random.randint(1, num_customers)}"
        cname = next(c["full_name"] for c in customers if c["customer_id"] == cid)
        ts = base_date + timedelta(days=random.randint(0, 14), hours=random.randint(9, 18))
        repayments.append({
            "repayment_id": f"P0{rep_seq:03d}",
            "customer_id": cid,
            "amount": round(random.uniform(2000, 25000), 2),
            "payment_mode": random.choice(["UPI", "NEFT", "AUTO_DEBIT"]),
            "payer_name": cname,
            "repayment_timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
        })
        rep_seq += 1

    # -------------------------------------------------------------------------
    # 4. EXPLICIT EDGE CASES (True Fraud vs Benign False Positives)
    # -------------------------------------------------------------------------

    # Edge Case 1 (R1 True Fraud): High-value spend at HIGH-risk foreign merchant + recent SIM/device change + no travel note
    c_r1_fraud = "C2001"
    events.append({
        "event_id": f"EVT-{evt_seq:04d}",
        "customer_id": c_r1_fraud,
        "event_type": "DEVICE_CHANGE",
        "event_timestamp": (base_date + timedelta(days=5, hours=10)).strftime("%Y-%m-%d %H:%M:%S"),
        "details": "New unrecognized Android device registered from Dubai IP",
    })
    evt_seq += 1
    txns.append({
        "txn_id": f"TXN-{txn_seq:05d}",
        "customer_id": c_r1_fraud,
        "card_id": "CARD-4001",
        "merchant_id": "M-102",
        "amount": 185000.00,
        "currency": "INR",
        "txn_timestamp": (base_date + timedelta(days=5, hours=10, minutes=18)).strftime("%Y-%m-%d %H:%M:%S"),
        "channel": "ONLINE",
        "status": "APPROVED",
    })
    txn_seq += 1
    add_note("NOTE_9001", c_r1_fraud, "Customer called to report unauthorized jewelry transaction in Dubai; did not authorize new device.")

    # Edge Case 2 (R1 Benign / False Positive): VIP customer high-value spend WITH travel note
    c_r1_benign = "C2002"
    txns.append({
        "txn_id": f"TXN-{txn_seq:05d}",
        "customer_id": c_r1_benign,
        "card_id": "CARD-4002",
        "merchant_id": "M-107",
        "amount": 210000.00,
        "currency": "INR",
        "txn_timestamp": (base_date + timedelta(days=6, hours=14)).strftime("%Y-%m-%d %H:%M:%S"),
        "channel": "ONLINE",
        "status": "APPROVED",
    })
    txn_seq += 1
    add_note("NOTE_9002", c_r1_benign, "VIP customer pre-informed travel & international hotel booking via Orbit Travel Agency.")

    # Edge Case 3 (R2 True Fraud): Velocity burst (5 rapid-fire txns in 4 minutes across risky merchants)
    c_r2_fraud = "C2003"
    burst_start = base_date + timedelta(days=7, hours=2, minutes=10)
    for b in range(5):
        txns.append({
            "txn_id": f"TXN-{txn_seq:05d}",
            "customer_id": c_r2_fraud,
            "card_id": "CARD-4003",
            "merchant_id": random.choice(["M-103", "M-106", "M-108"]),
            "amount": 19500.00 + b * 500,
            "currency": "INR",
            "txn_timestamp": (burst_start + timedelta(minutes=b)).strftime("%Y-%m-%d %H:%M:%S"),
            "channel": "ONLINE",
            "status": "APPROVED",
        })
        txn_seq += 1

    # Edge Case 4 (R2 Benign): Commuter rapid small taps at Metro Transit & Grocery
    c_r2_benign = "C2004"
    commute_start = base_date + timedelta(days=7, hours=8, minutes=30)
    for b in range(5):
        txns.append({
            "txn_id": f"TXN-{txn_seq:05d}",
            "customer_id": c_r2_benign,
            "card_id": "CARD-4004",
            "merchant_id": "M-104" if b % 2 == 0 else "M-105",
            "amount": 120.00 + b * 30,
            "currency": "INR",
            "txn_timestamp": (commute_start + timedelta(minutes=b * 4)).strftime("%Y-%m-%d %H:%M:%S"),
            "channel": "TAP",
            "status": "APPROVED",
        })
        txn_seq += 1

    # Edge Case 5 (R3 Account Takeover): Phone + Email change followed by high-risk crypto purchase + dispute
    c_r3_fraud = "C2005"
    events.append({
        "event_id": f"EVT-{evt_seq:04d}",
        "customer_id": c_r3_fraud,
        "event_type": "PHONE_EMAIL_CHANGE",
        "event_timestamp": (base_date + timedelta(days=8, hours=1, minutes=5)).strftime("%Y-%m-%d %H:%M:%S"),
        "details": "Phone and email updated from unrecognized IP",
    })
    evt_seq += 1
    ato_txn_id = f"TXN-{txn_seq:05d}"
    txns.append({
        "txn_id": ato_txn_id,
        "customer_id": c_r3_fraud,
        "card_id": "CARD-4005",
        "merchant_id": "M-103",
        "amount": 95000.00,
        "currency": "INR",
        "txn_timestamp": (base_date + timedelta(days=8, hours=1, minutes=20)).strftime("%Y-%m-%d %H:%M:%S"),
        "channel": "ONLINE",
        "status": "APPROVED",
    })
    txn_seq += 1
    disputes.append({
        "dispute_id": f"D-{disp_seq:04d}",
        "customer_id": c_r3_fraud,
        "txn_id": ato_txn_id,
        "reason": "ACCOUNT_TAKEOVER_UNAUTHORIZED",
        "status": "OPEN",
        "dispute_date": (base_date + timedelta(days=8, hours=9)).strftime("%Y-%m-%d"),
    })
    disp_seq += 1

    # Edge Case 6 (R4 AML Structuring / Mule Repayments): 3x ₹45,000 CASH deposits from unrelated third-party payers
    c_r4_fraud = "C2006"
    for p_idx, third_party in enumerate(["Vikram Shetty", "Orbit Traders", "Ramesh Kumar"]):
        repayments.append({
            "repayment_id": f"P0{rep_seq:03d}",
            "customer_id": c_r4_fraud,
            "amount": 45000.00,
            "payment_mode": "CASH",
            "payer_name": third_party,
            "repayment_timestamp": (base_date + timedelta(days=9, hours=11 + p_idx)).strftime("%Y-%m-%d %H:%M:%S"),
        })
        rep_seq += 1
    add_note("NOTE_9003", c_r4_fraud, "Branch flagged multiple cash repayments just under 50k INR from unrelated third parties.")

    # Edge Case 7 (R4 Benign Overpayment): Cardholder's own accidental double NEFT payment
    c_r4_benign = "C2007"
    c_r4_name = next(c["full_name"] for c in customers if c["customer_id"] == c_r4_benign)
    repayments.append({
        "repayment_id": f"P0{rep_seq:03d}",
        "customer_id": c_r4_benign,
        "amount": 120000.00,
        "payment_mode": "NEFT",
        "payer_name": c_r4_name,
        "repayment_timestamp": (base_date + timedelta(days=10, hours=15)).strftime("%Y-%m-%d %H:%M:%S"),
    })
    rep_seq += 1
    add_note("NOTE_9004", c_r4_benign, "Customer called to explain accidental double NEFT repayment before international trip.")

    # Write all CSVs
    _write_csv(out_dir / "customers.csv", ["customer_id", "full_name", "segment", "kyc_status", "risk_rating", "city"], customers)
    _write_csv(out_dir / "cards.csv", ["card_id", "customer_id", "card_type", "credit_limit", "status"], cards)
    _write_csv(out_dir / "customer_contact.csv", ["customer_id", "email", "phone"], contacts)
    _write_csv(out_dir / "merchants.csv", ["merchant_id", "merchant_name", "category", "city", "country", "risk_tier"], merchants)
    _write_csv(out_dir / "card_transactions.csv", ["txn_id", "customer_id", "card_id", "merchant_id", "amount", "currency", "txn_timestamp", "channel", "status"], txns)
    _write_csv(out_dir / "card_repayments.csv", ["repayment_id", "customer_id", "amount", "payment_mode", "payer_name", "repayment_timestamp"], repayments)
    _write_csv(out_dir / "account_events.csv", ["event_id", "customer_id", "event_type", "event_timestamp", "details"], events)
    _write_csv(out_dir / "disputes.csv", ["dispute_id", "customer_id", "txn_id", "reason", "status", "dispute_date"], disputes)

    return {
        "customers": len(customers),
        "merchants": len(merchants),
        "transactions": len(txns),
        "repayments": len(repayments),
        "events": len(events),
        "disputes": len(disputes),
        "notes": notes_created,
        "output_dir": str(out_dir),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate large synthetic Card Risk dataset with edge cases.")
    parser.add_argument("--out", default="generated_data", help="Output directory for generated CSVs and notes")
    parser.add_argument("--customers", type=int, default=60, help="Number of customers")
    parser.add_argument("--txns", type=int, default=600, help="Number of background transactions")
    args = parser.parse_args()

    summary = generate_dataset(Path(args.out), num_customers=args.customers, num_bg_txns=args.txns)
    print("Generated edge-case dataset:", summary)
