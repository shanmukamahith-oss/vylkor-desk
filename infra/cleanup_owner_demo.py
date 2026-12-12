"""Preview or reversibly archive the two requested owner-only demonstration records."""
from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import subprocess
import sys


async def run(args: argparse.Namespace) -> None:
    # Only use the supplied account, even if another gcloud account is currently active.
    token = subprocess.check_output(["gcloud","auth","print-access-token","--account",args.account], text=True).strip()
    from google.cloud import firestore
    from google.oauth2.credentials import Credentials
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "mcp-servers"))
    from backend.field_data import doc_read
    from backend.field_ops import cleanup, owner_uid, qa_records
    from backend.storage import FirestoreStore
    os.environ["VYLKOR_SUPERVISOR_ACCOUNT"] = args.account
    store = FirestoreStore(firestore.Client(project=args.project,credentials=Credentials(token),database=args.database))
    uid = await owner_uid(store)
    candidates = await qa_records(store,uid) if uid else []
    print("Matched records:",len(candidates),", ".join(c["kind"] for c in candidates))
    if not args.apply or not candidates:
        return
    if not args.backup:
        raise SystemExit("Supply --backup with a private directory outside the repository.")
    directory = args.backup.expanduser().resolve()
    if directory.is_relative_to(Path(__file__).resolve().parents[1]):
        raise SystemExit("Choose a backup directory outside the repository.")
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    backup = []
    for candidate in candidates:
        coll = {"profile":"users", "booking":"bookings", "ticket":"tickets"}[candidate["kind"]]
        rec = await doc_read(store,coll,candidate["reference"])
        backup.append({"collection":coll, "id":candidate["reference"], "document":rec})
    target = directory / ("vylkor-qa-"+datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")+".json")
    with os.fdopen(os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as stream:
        json.dump(backup,stream,default=str,indent=2)
    count = await cleanup(store,uid)
    remaining = await qa_records(store,uid)
    print("Archived or cleared:",count,"Remaining matches:",len(remaining),"Backup:",target)
    if remaining:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account",required=True)
    parser.add_argument("--project",required=True)
    parser.add_argument("--database",default="(default)")
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--backup",type=Path)
    asyncio.run(run(parser.parse_args()))
