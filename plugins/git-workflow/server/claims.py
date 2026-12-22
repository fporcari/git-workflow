"""What each open loop is about to touch, so loops run side by side safely.

A loop's own conflict graph sees only its own items. Before an approved item
starts, its loop claims the files it will change; another loop holding one of
them says no, and the item waits.

    python3 claims.py list --repo owner/repo --loop run:issue-loop:1128-1145
        {"rows": {"1099": "run:pr-loop:1099"}, "claims": {...}} — the rows and
        the claims of the OTHER open loops: a queue loop leaves them alone.
    python3 claims.py take --repo owner/repo --loop run:issue-loop:1128-1145 \\
            --n 1145 path/one.py path/two.py
        {"ok": true} — or {"ok": false, "conflicts": [{"loop", "n", "on"}]},
        and nothing was claimed. A merge or a realign claims base:<branch>, an
        item that closes an issue claims #<issue>. Taking again renews.
    python3 claims.py release --repo owner/repo --loop run:issue-loop:1128-1145 --n 1145
        The item is over. Closing the loop's request releases the rest, and a
        claim nobody renewed for two hours falls by itself.
"""
import argparse
import json

import deskstate


def others(repo, loop):
    state = deskstate.load(repo)
    return {"rows": {str(n): key for n, key in sorted(deskstate.held_rows(state).items())
                     if key != loop},
            "claims": {key: {n: held["things"] for n, held in items.items()}
                       for key, items in deskstate.live_claims(state).items() if key != loop}}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("list", "take", "release"))
    parser.add_argument("--repo", required=True)
    parser.add_argument("--loop", required=True, help="the loop's request key")
    parser.add_argument("--n", type=int, help="the item; release without it drops them all")
    parser.add_argument("things", nargs="*",
                        help="take: file paths, base:<branch>, #<issue>")
    args = parser.parse_args()
    if args.action == "list":
        out = others(args.repo, args.loop)
    elif args.action == "take":
        if args.n is None or not args.things:
            parser.error("take needs --n and what the item touches")
        conflicts = deskstate.claim(args.repo, args.loop, args.n, args.things)
        out = {"ok": not conflicts, **({"conflicts": conflicts} if conflicts else {})}
    else:
        deskstate.release_claims(args.repo, args.loop, args.n)
        out = {"ok": True}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
