"""
Nạp 12 file hợp đồng từ data/contracts/manifest.csv vào DB thật qua API POST /api/contracts (R6).

Cách dùng:
    python backend/scripts/ingest_contracts.py
    python backend/scripts/ingest_contracts.py --reingest-all
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_MANIFEST = ROOT_DIR / "data" / "contracts" / "manifest.csv"


def _login(client: httpx.Client, api_url: str, email: str, password: str) -> Dict[str, str]:
    resp = client.post(
        f"{api_url.rstrip('/')}/api/auth/login",
        data={"username": email, "password": password},
    )
    resp.raise_for_status()
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _wait_for_ready(
    client: httpx.Client,
    api_url: str,
    headers: Dict[str, str],
    contract_ids: List[int],
    timeout_s: float = 180.0,
) -> Dict[int, Dict[str, Any]]:
    pending = set(contract_ids)
    results: Dict[int, Dict[str, Any]] = {}
    deadline = time.time() + timeout_s
    while pending and time.time() < deadline:
        for cid in list(pending):
            r = client.get(f"{api_url.rstrip('/')}/api/contracts/{cid}", headers=headers)
            r.raise_for_status()
            data = r.json()
            st = data.get("ingest_status")
            if st in ("READY", "FAILED"):
                results[cid] = data
                pending.remove(cid)
        if pending:
            time.sleep(0.3)
    if pending:
        raise TimeoutError(f"Quá thời gian chờ nạp cho các contract_id: {sorted(pending)}")
    return results


def ingest_from_manifest(
    api_url: str,
    email: str,
    password: str,
    manifest_path: Path,
) -> List[Dict[str, Any]]:
    contracts_dir = manifest_path.parent
    with open(manifest_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    # Hợp đồng gốc trước, phụ lục sau (R6)
    frameworks = [r for r in rows if (r.get("contract_type") or "").upper() != "AMENDMENT"]
    amendments = [r for r in rows if (r.get("contract_type") or "").upper() == "AMENDMENT"]
    ordered = frameworks + amendments

    summary: List[Dict[str, Any]] = []
    with httpx.Client(timeout=60.0) as client:
        headers = _login(client, api_url, email, password)
        for phase_name, batch in (("CONTRACT", frameworks), ("AMENDMENT", amendments)):
            uploaded_ids: List[int] = []
            for row in batch:
                fpath = contracts_dir / row["file"]
                if not fpath.exists():
                    raise FileNotFoundError(f"Không tìm thấy file: {fpath}")
                doc_type = "AMENDMENT" if phase_name == "AMENDMENT" else "CONTRACT"
                form_data: Dict[str, Any] = {
                    "supplier_id": str(row["supplier_id"]),
                    "contract_no": row["contract_number"],
                    "doc_type": doc_type,
                    "effective_from": row["effective_from"],
                }
                if row.get("effective_to"):
                    form_data["effective_to"] = row["effective_to"]
                if row.get("parent_contract_number"):
                    form_data["parent_contract_no"] = row["parent_contract_number"]

                mime = (
                    "application/pdf"
                    if fpath.suffix.lower() == ".pdf"
                    else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                )
                with open(fpath, "rb") as fp:
                    resp = client.post(
                        f"{api_url.rstrip('/')}/api/contracts",
                        headers=headers,
                        data=form_data,
                        files={"file": (fpath.name, fp, mime)},
                    )

                if resp.status_code == 409:
                    print(f"[SKIP 409] {row['contract_number']} ({row['file']})")
                    summary.append(
                        {
                            "file": row["file"],
                            "contract_no": row["contract_number"],
                            "http_status": 409,
                            "ingest_status": "SKIPPED_409",
                            "chunk_count": None,
                            "ingest_ms": None,
                        }
                    )
                    continue

                resp.raise_for_status()
                body = resp.json()
                cid = int(body["id"])
                uploaded_ids.append(cid)
                print(f"[202] {row['contract_number']} -> id={cid}")

            if uploaded_ids:
                done = _wait_for_ready(client, api_url, headers, uploaded_ids)
                for cid in uploaded_ids:
                    d = done[cid]
                    summary.append(
                        {
                            "id": cid,
                            "file": next(
                                (r["file"] for r in ordered if r["contract_number"] == d["contract_no"]),
                                "",
                            ),
                            "contract_no": d["contract_no"],
                            "doc_type": d["doc_type"],
                            "http_status": 202,
                            "ingest_status": d["ingest_status"],
                            "structure_mode": d.get("structure_mode"),
                            "chunk_count": d.get("chunk_count"),
                            "ingest_ms": d.get("ingest_ms"),
                            "ingest_error": d.get("ingest_error"),
                            "warnings": d.get("ingest_warnings") or [],
                        }
                    )
                    print(
                        f"  -> [{d['ingest_status']}] {d['contract_no']}: "
                        f"mode={d.get('structure_mode')}, chunks={d.get('chunk_count')}, "
                        f"ingest_ms={d.get('ingest_ms')} ms"
                    )
                    if d["ingest_status"] != "READY":
                        raise RuntimeError(
                            f"Nạp thất bại {d['contract_no']}: {d.get('ingest_error')}"
                        )
    return summary


def reingest_all(api_url: str, email: str, password: str) -> List[Dict[str, Any]]:
    summary: List[Dict[str, Any]] = []
    with httpx.Client(timeout=60.0) as client:
        headers = _login(client, api_url, email, password)
        resp = client.get(f"{api_url.rstrip('/')}/api/contracts", headers=headers)
        resp.raise_for_status()
        items = resp.json().get("items", [])

        for it in items:
            cid = int(it["id"])
            r = client.post(f"{api_url.rstrip('/')}/api/contracts/{cid}/reingest", headers=headers)
            r.raise_for_status()
            print(f"[REINGEST 202] id={cid} {it['contract_no']}")
            done = _wait_for_ready(client, api_url, headers, [cid])
            d = done[cid]
            summary.append(
                {
                    "id": cid,
                    "contract_no": d["contract_no"],
                    "ingest_status": d["ingest_status"],
                    "chunk_count": d.get("chunk_count"),
                    "ingest_ms": d.get("ingest_ms"),
                }
            )
            print(
                f"  -> [{d['ingest_status']}] {d['contract_no']}: "
                f"chunks={d.get('chunk_count')}, ingest_ms={d.get('ingest_ms')} ms"
            )
            if d["ingest_status"] != "READY":
                raise RuntimeError(f"Reingest thất bại {d['contract_no']}: {d.get('ingest_error')}")
    return summary


def extract_all() -> List[Dict[str, Any]]:
    """Rút điều khoản cho mọi hợp đồng/phụ lục READY chưa xóa mềm (trực tiếp qua DB, trạng thái PENDING)."""
    if str(ROOT_DIR) not in sys.path:
        sys.path.insert(0, str(ROOT_DIR))
    from backend.core.contract_terms import extract_terms_for_contract
    from backend.core.database import execute_sql

    rows = execute_sql(
        """SELECT id, contract_no, doc_type
           FROM contracts
           WHERE archived_at IS NULL AND ingest_status = 'READY'
           ORDER BY CASE WHEN doc_type = 'CONTRACT' THEN 0 ELSE 1 END, id ASC"""
    )
    summary: List[Dict[str, Any]] = []
    for r in rows:
        cid = int(r["id"])
        res = extract_terms_for_contract(cid, use_llm=True, save=True)
        print(
            f"[EXTRACT] id={cid} {r['contract_no']} ({r['doc_type']}): "
            f"RULE={res.get('rule_count', 0)}, LLM={res.get('llm_count', 0)}, "
            f"rejected={res.get('rejected_count', 0)}, "
            f"saved_pending={res.get('saved_pending', 0)}, "
            f"skipped_confirmed={res.get('skipped_confirmed', 0)}, "
            f"conflict_pending={res.get('conflict_pending', 0)}, "
            f"{res.get('duration_ms', 0)} ms"
        )
        summary.append(res)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Nạp bộ hợp đồng qua API (R6) và rút điều khoản (RAG 2)")
    parser.add_argument("--api-url", default=os.getenv("API_URL", "http://localhost:8000"))
    parser.add_argument("--email", default=os.getenv("ADMIN_EMAIL", "admin@poc.local"))
    parser.add_argument("--password", default=os.getenv("ADMIN_PASSWORD", "admin123"))
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--reingest-all", action="store_true", help="Gọi /reingest cho mọi hợp đồng chưa xóa mềm")
    parser.add_argument("--extract-all", action="store_true", help="Rút điều khoản cho mọi hợp đồng READY (lưu PENDING)")
    args = parser.parse_args()

    if args.extract_all:
        extract_all()
    elif args.reingest_all:
        reingest_all(args.api_url, args.email, args.password)
    else:
        ingest_from_manifest(args.api_url, args.email, args.password, args.manifest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
