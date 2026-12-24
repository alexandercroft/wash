#!/usr/bin/env python3
"""WASH. from the terminal.

  venv/bin/python cli.py clean FILES... [--level 1|2|3|4] [--copies N] [--mirror] [--out DIR] [--json]
                                          level 4: [--text LINE]... [--start SEC] [--mute]
  venv/bin/python cli.py check FILES...    # report only: C2PA and remaining tags
"""

import argparse
import json
import os
import sys

from wash import core

DEFAULT_OUT = os.path.expanduser("~/Downloads/WASH")


def main() -> int:
    ap = argparse.ArgumentParser(prog="wash")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("clean", help="write cleaned copies")
    c.add_argument("files", nargs="+")
    c.add_argument("--level", type=int, default=1, choices=(1, 2, 3, 4))
    c.add_argument("--copies", type=int, default=1, help="copies per file, levels 2-4")
    c.add_argument("--mirror", action="store_true", help="flip the picture, levels 3 and 4")
    c.add_argument("--text", action="append", help="headline, level 4; repeat it to give each copy its own")
    c.add_argument("--start", type=float, default=0, help="cut off this many seconds, level 4")
    c.add_argument("--mute", action="store_true", help="no sound, level 4")
    c.add_argument("--out", default=DEFAULT_OUT)
    c.add_argument("--json", action="store_true")
    k = sub.add_parser("check", help="report only, changes nothing")
    k.add_argument("files", nargs="+")
    k.add_argument("--json", action="store_true")
    a = ap.parse_args()

    bad, out = 0, []
    for f in a.files:
        try:
            if a.cmd == "check":
                r = core.check(f)
                out.append(r)
                if not a.json:
                    print(f"{f}\n  C2PA: {'FOUND' if r['c2pa'] else 'none'}\n  tags: {len(r['meta'])}")
                    for t in r["meta"]:
                        print("   ", t)
                continue
            for r in core.process(f, a.level, a.out, a.copies, a.mirror,
                                  texts=a.text, start=a.start, mute=a.mute):
                out.append(r.as_dict())
                bad += not r.ok
                if not a.json:
                    print(f"{'✓' if r.ok else '✗'} {r.out}  C2PA: {'found' if r.c2pa_before else 'none'} → "
                          f"{'STILL THERE' if r.c2pa_after else 'none'}"
                          + (f"  tags left: {r.leftover}" if r.leftover else ""))
        except Exception as e:
            bad += 1
            out.append({"src": f, "error": str(e)})
            if not a.json:
                print(f"✗ {f}: {e}", file=sys.stderr)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
