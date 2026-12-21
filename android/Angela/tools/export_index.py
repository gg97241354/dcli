"""Create only an offline exact-membership index. Run locally, never commit its output."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import time

def export(database, path):
    if path.suffix != ".angela":
        raise ValueError("Use a new .angela file.")
    db = sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        count, newest = db.execute("SELECT count(*),max(post_id) FROM records WHERE gallery=?", ("projectnike",)).fetchone()
        values = sorted({hashlib.sha256(("projectnike\0" + uid.strip()).encode()).hexdigest()
                         for (uid,) in db.execute("SELECT DISTINCT user_id FROM records WHERE gallery=?", ("projectnike",))
                         if uid and uid.strip()})
    finally:
        db.close()
    if not values or not newest:
        raise ValueError("No projectnike records in this database.")
    with path.open("x", encoding="utf-8") as f:
        json.dump(dict(format=1, gallery="projectnike", last=newest, updated=int(time.time()*1000),
                       hashes=values), f, separators=(",",":"))
    print(f"{count:,} posts, {len(values):,} unique accounts, through #{newest}")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("database", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    export(args.database, args.output)
