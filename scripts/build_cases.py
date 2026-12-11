"""Build the two case files in the /ingest email shape from the raw corpus.

Streams enron_mail_20150507.tar.gz once, keeps the 40,000 files named in the
wave manifests and writes data/cases/wave{1,2}.jsonl. Each line is one email
with the fields Rule 5 lists: doc_id, message_id, from, to, cc, date, subject,
body, in_reply_to, raw.

    python scripts/build_cases.py --data data/kaggle --tar data/corpus/enron_mail_20150507.tar.gz
"""
from __future__ import annotations

import argparse
import csv
import email
import email.policy
import json
import pathlib
import tarfile
import time


def to_contract(doc_id: str, raw: str) -> dict:
    msg = email.message_from_string(raw, policy=email.policy.compat32)
    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        body = payload.decode(msg.get_content_charset() or "latin-1", "replace")
    else:
        body = msg.get_payload() if isinstance(msg.get_payload(), str) else ""

    def h(name: str) -> str:
        v = msg.get(name)
        return " ".join(str(v).split()) if v is not None else ""

    return {
        "doc_id": doc_id,
        "message_id": h("Message-ID"),
        "from": h("From"),
        "to": h("To"),
        "cc": h("Cc"),
        "date": h("Date"),
        "subject": h("Subject"),
        "body": body,
        "in_reply_to": h("In-Reply-To"),
        "raw": raw,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/kaggle", help="folder with wave1_manifest.csv / wave2_manifest.csv")
    ap.add_argument("--tar", default="data/corpus/enron_mail_20150507.tar.gz")
    ap.add_argument("--out", default="data/cases")
    args = ap.parse_args()

    wanted: dict[str, tuple[str, str]] = {}
    for wave in ("wave1", "wave2"):
        with open(pathlib.Path(args.data) / f"{wave}_manifest.csv", newline="") as f:
            for row in csv.DictReader(f):
                wanted[row["maildir_path"]] = (wave, row["doc_id"])

    cases: dict[str, list[dict]] = {"wave1": [], "wave2": []}
    t0 = time.time()
    with tarfile.open(args.tar, "r:gz") as tar:
        for member in tar:
            hit = wanted.get(member.name)
            if not hit:
                continue
            wave, doc_id = hit
            raw = tar.extractfile(member).read().decode("utf-8", "replace")
            cases[wave].append(to_contract(doc_id, raw))
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for wave, emails in cases.items():
        emails.sort(key=lambda e: e["doc_id"])
        with open(out / f"{wave}.jsonl", "w") as f:
            for e in emails:
                f.write(json.dumps(e) + "\n")
        print(f"{wave}: {len(emails):,} emails")
    missing = len(wanted) - sum(len(v) for v in cases.values())
    print(f"done in {time.time() - t0:.0f}s; missing from archive: {missing}")


if __name__ == "__main__":
    main()
