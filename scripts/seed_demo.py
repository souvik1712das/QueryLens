#!/usr/bin/env python3
"""Seed a local Elasticsearch with synthetic xp2p transaction logs.

The generated documents follow the built-in ``xp2p`` preset: text fields have
``.keyword`` sub-fields, ``transaction_datetime`` is the primary time field, and
the data covers the last 24 hours so the demo questions return results.

Examples:
    python scripts/seed_demo.py --reset
    QUERYLENS_ES_HOST=http://localhost:9200 python scripts/seed_demo.py

The script is intentionally separate from the read-only QueryLens client: it is
the only place that creates an index and writes documents.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# Allow `python scripts/seed_demo.py` from the repository root.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from querylens.config import ESConfig
from querylens.presets import XP2P_PRESET

TEXT_FIELDS = [
    "mfs_transaction_id",
    "third_party_trans_id",
    "retry_mfs_transaction_id",
    "flag",
    "org_flag",
    "error_code",
    "org_error_code",
    "error_message",
    "error_desc",
    "operation",
    "sending_partner",
    "sending_partner_name",
    "sending_partner_type",
    "receiving_partner",
    "receiving_partner_name",
    "receiving_partner_type",
    "sending_country",
    "receiving_country",
    "receiving_country_name",
    "currency_sending",
    "currency_receiving",
    "receiving_msisdn",
    "bank_account",
    "status_of_receiving_account",
    "mfs_bank_code",
    "curbi_sp_code",
    "curbi_rp_code",
    "partner_chart_api_call_comparison",
    "api_call",
    "type",
]

DATE_FIELDS = [
    "transaction_datetime",
    "status_change_date",
    "ingest_timestamp",
    "cancel_transaction_datetime",
    "log_req_transaction_datetime",
    "@timestamp",
]

PARTNERS = [
    ("MTNUG", "MTN UGANDA", "UG", "UGX", "MNO"),
    ("MTNRW", "MTN RWANDA", "RW", "RWF", "MNO"),
    ("AIRTELKE", "AIRTEL KENYA", "KE", "KES", "MNO"),
    ("AIRTELUG", "AIRTEL UGANDA", "UG", "UGX", "MNO"),
    ("EQUITYKE", "EQUITY BANK KENYA", "KE", "KES", "BANK"),
    ("BKRW", "BANK OF KIGALI", "RW", "RWF", "BANK"),
    ("WAVESN", "WAVE SENEGAL", "SN", "XOF", "MTO"),
    ("ORANGECI", "ORANGE COTE D'IVOIRE", "CI", "XOF", "MNO"),
]

COUNTRY_NAMES = {
    "RW": "RWANDA",
    "KE": "KENYA",
    "UG": "UGANDA",
    "SN": "SENEGAL",
    "CI": "COTE D'IVOIRE",
}

FLAG_WEIGHTS = [("Success", 70), ("Fail", 15), ("Pending", 10), ("Cancelled", 5)]

# The first few events land in the last 15 minutes and deliberately include
# failures/successes so the demo's headline question always has data.
RECENT_FLAGS = [
    "Success",
    "Fail",
    "Success",
    "Pending",
    "Success",
    "Fail",
    "Cancelled",
    "Success",
]

ERROR_CODES = {
    "Success": ("MR200", "Transaction successful"),
    "Fail": ("MR500", "Partner declined the transaction"),
    "Pending": ("MR202", "Awaiting partner response"),
    "Cancelled": ("MR499", "Cancelled by sending partner"),
}


def build_mapping() -> dict:
    properties: dict[str, dict] = {
        field: {"type": "date"} for field in DATE_FIELDS
    }
    properties.update(
        {
            "send_amount": {"type": "float"},
            "receive_amount": {"type": "float"},
            "id": {"type": "long"},
        }
    )
    for field in TEXT_FIELDS:
        properties[field] = {
            "type": "text",
            "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
        }
    return {
        "settings": {"number_of_shards": 1, "number_of_replicas": 0},
        "mappings": {"properties": properties},
    }


def _weighted_flag(rng: random.Random) -> str:
    population = [name for name, _ in FLAG_WEIGHTS]
    weights = [weight for _, weight in FLAG_WEIGHTS]
    return rng.choices(population, weights=weights, k=1)[0]


def _iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_documents(count: int, now: datetime | None = None) -> list[dict]:
    rng = random.Random(42)
    now = now or datetime.now(timezone.utc)
    documents: list[dict] = []

    for index in range(count):
        sending = rng.choice(PARTNERS)
        receiving = rng.choice([partner for partner in PARTNERS if partner != sending])
        flag = (
            RECENT_FLAGS[index]
            if index < len(RECENT_FLAGS)
            else _weighted_flag(rng)
        )
        error_code, error_message = ERROR_CODES[flag]
        if flag == "Fail" and index % 3 == 0:
            error_code, error_message = "MR503", "Receiving partner timed out"

        # Guarantee a few events inside the 15-minute window, then spread the
        # rest across the last 24 hours.
        if index < 8:
            occurred = now - timedelta(seconds=rng.randint(30, 14 * 60))
        else:
            occurred = now - timedelta(seconds=rng.randint(15 * 60, 24 * 3600))

        operation = {
            "Success": "trans_com response",
            "Fail": "trans_com response",
            "Pending": "mm_trans_log request",
            "Cancelled": "trans_com request",
        }[flag]

        mfs_id = "1234567890" if index == 0 else str(1_000_000_000 + index)
        retry_id = (
            f"9{index:09d}" if flag == "Fail" else ""
        )
        send_amount = round(rng.uniform(100, 500_000), 2)
        receive_amount = round(send_amount * rng.uniform(0.85, 1.15), 2)
        ingest = occurred + timedelta(seconds=rng.randint(1, 30))
        org_flag = flag if rng.random() < 0.85 else _weighted_flag(rng)
        org_code = ERROR_CODES[org_flag][0]

        documents.append(
            {
                "id": index + 1,
                "mfs_transaction_id": mfs_id,
                "third_party_trans_id": f"TP{index:010d}",
                "retry_mfs_transaction_id": retry_id,
                "flag": flag,
                "org_flag": org_flag,
                "error_code": error_code,
                "org_error_code": org_code,
                "error_message": error_message,
                "error_desc": error_message,
                "operation": operation,
                "sending_partner": sending[0],
                "sending_partner_name": sending[1],
                "sending_partner_type": sending[4],
                "receiving_partner": receiving[0],
                "receiving_partner_name": receiving[1],
                "receiving_partner_type": receiving[4],
                "sending_country": sending[2],
                "receiving_country": receiving[2],
                "receiving_country_name": COUNTRY_NAMES.get(
                    receiving[2], receiving[2]
                ),
                "currency_sending": sending[3],
                "currency_receiving": receiving[3],
                "send_amount": send_amount,
                "receive_amount": receive_amount,
                "receiving_msisdn": f"+{rng.randint(100_000_000_000, 999_999_999_999)}",
                "bank_account": f"ACC{rng.randint(100_000_000, 999_999_999)}",
                "status_of_receiving_account": rng.choice(
                    ["Active", "Active", "Active", "Blocked", "Dormant"]
                ),
                "mfs_bank_code": rng.choice(["MTN", "AIRTEL", "EQUITY", "BK"]),
                "curbi_sp_code": sending[0],
                "curbi_rp_code": receiving[0],
                "partner_chart_api_call_comparison": rng.choice(
                    ["match", "match", "match", "mismatch"]
                ),
                "api_call": "response" if operation.endswith("response") else "request",
                "type": rng.choice(["P2P", "P2P", "P2P", "B2P", "P2B"]),
                "transaction_datetime": _iso(occurred),
                "status_change_date": _iso(occurred + timedelta(seconds=5)),
                "ingest_timestamp": _iso(ingest),
                "cancel_transaction_datetime": _iso(occurred)
                if flag == "Cancelled"
                else None,
                "log_req_transaction_datetime": _iso(occurred),
                "@timestamp": _iso(ingest),
            }
        )
    return documents


def _session(args: argparse.Namespace) -> tuple[requests.Session, str]:
    env = ESConfig.from_env()
    host = (args.host or env.host or "http://localhost:9200").rstrip("/")
    session = requests.Session()
    session.verify = not args.no_verify_tls and env.verify_tls
    username = args.user or env.username
    password = args.password or env.password
    api_key = args.api_key or env.api_key
    if api_key:
        session.headers["Authorization"] = f"ApiKey {api_key}"
    elif username:
        session.auth = (username, password)
    return session, host


def _index_exists(session: requests.Session, host: str, index: str) -> bool:
    response = session.get(f"{host}/{index}", timeout=30)
    if response.status_code == 200:
        return True
    if response.status_code == 404:
        return False
    response.raise_for_status()
    return False


def _document_count(session: requests.Session, host: str, index: str) -> int:
    response = session.get(f"{host}/{index}/_count", timeout=30)
    if response.status_code != 200:
        return 0
    return int(response.json().get("count", 0))


def _reset_index(session: requests.Session, host: str, index: str) -> None:
    response = session.delete(f"{host}/{index}", timeout=30)
    if response.status_code not in {200, 404}:
        response.raise_for_status()


def _create_index(session: requests.Session, host: str, index: str) -> None:
    response = session.put(f"{host}/{index}", json=build_mapping(), timeout=30)
    if response.status_code >= 400:
        raise RuntimeError(
            f"Could not create {index}: HTTP {response.status_code} {response.text}"
        )


def _bulk_index(
    session: requests.Session, host: str, index: str, documents: list[dict]
) -> None:
    lines: list[str] = []
    for document in documents:
        lines.append(json.dumps({"index": {"_index": index}}))
        lines.append(json.dumps(document, default=str))
    body = "\n".join(lines) + "\n"
    response = session.post(
        f"{host}/_bulk",
        data=body.encode("utf-8"),
        headers={"Content-Type": "application/x-ndjson"},
        timeout=120,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"Bulk indexing failed: HTTP {response.status_code} {response.text}"
        )
    payload = response.json()
    if payload.get("errors"):
        first = next(
            (
                item
                for item in payload.get("items", [])
                if item.get("index", {}).get("error")
            ),
            {},
        )
        raise RuntimeError(f"Bulk indexing reported errors: {first}")
    refresh = session.post(f"{host}/{index}/_refresh", timeout=60)
    refresh.raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Seed a local Elasticsearch with synthetic xp2p transaction logs."
    )
    parser.add_argument("--host", default="", help="Elasticsearch URL")
    parser.add_argument("--index", default=os.getenv("QUERYLENS_SEED_INDEX", XP2P_PRESET.index))
    parser.add_argument("--count", type=int, default=int(os.getenv("QUERYLENS_SEED_COUNT", "480")))
    parser.add_argument("--user", default="")
    parser.add_argument("--password", default="")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--no-verify-tls", action="store_true")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete and recreate the index even if it already has documents.",
    )
    args = parser.parse_args()

    session, host = _session(args)
    count = max(1, args.count)
    print(f"Seeding {count} synthetic transactions into {host}/{args.index}")

    try:
        if _index_exists(session, host, args.index):
            if not args.reset:
                count = _document_count(session, host, args.index)
                if count:
                    print(
                        f"Index already contains {count} documents; nothing to do. "
                        "Pass --reset to recreate it."
                    )
                    return 0
            _reset_index(session, host, args.index)
        _create_index(session, host, args.index)
        documents = build_documents(count)
        _bulk_index(session, host, args.index, documents)
    except (requests.RequestException, RuntimeError) as exc:
        print(f"Seed failed: {exc}", file=sys.stderr)
        return 1

    counts: dict[str, int] = {}
    for document in documents:
        counts[document["flag"]] = counts.get(document["flag"], 0) + 1
    print(f"Indexed {len(documents)} documents: {counts}")
    print(f"Demo lookup id: 1234567890 (mfs_transaction_id)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
