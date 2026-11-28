"""Export native PocketTTS SQLite inventories to the browser JSON format."""

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3


def export(root):
    files = set()
    for slot in sorted(root.glob("slot-0[1-4]")):
        database = slot / "manifest.sqlite3"
        if not database.is_file():
            continue
        with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as db:
            for (record,) in db.execute("SELECT data FROM recordings"):
                path = PurePosixPath(json.loads(record)["path"])
                if (len(path.parts) != 3 or path.parts[0] in {"/", ".."}
                        or not re.fullmatch(r"[0-9]{3}/[0-9]{3}\.opus", "/".join(path.parts[1:]))):
                    raise ValueError(f"Invalid recording path in {database}: {path}")
                if (slot / path).is_file():
                    files.add(f"{slot.name}/{path}")
    return {"version": 1, "files": sorted(files)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Directory containing slot-01 through slot-04")
    parser.add_argument("-o", "--output", type=Path, help="Output JSON path, defaults to stdout")
    args = parser.parse_args()
    payload = json.dumps(export(args.root), separators=(",", ":"), ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
