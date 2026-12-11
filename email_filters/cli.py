"""Command line: pull / diff / push (filters) and queue / resolve (triage)."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import yaml
from googleapiclient.errors import HttpError

from . import gmail, workflow
from .model import (
    SpecError,
    api_to_spec,
    describe,
    diff,
    key_of,
    labels_needed,
    order_spec,
    spec_to_api,
)

ROOT = Path(__file__).resolve().parent.parent
FILTERS_FILE = ROOT / "filters" / "filters.yaml"
QUEUE_FILE = ROOT / "queue" / "queue.json"

HEADER = (
    "# Gmail filters. Edit, then run: python -m email_filters diff / push\n"
    "# `name` and `note` are optional annotations (ignored by Gmail and by diff).\n"
)


def load_specs(path: Path | None = None) -> list[dict]:
    path = path or FILTERS_FILE
    if not path.exists():
        raise SystemExit(
            f"{path} not found. It is personal and git-ignored: run "
            "`python -m email_filters pull` to create it from your live filters, "
            "or copy filters/filters.example.yaml."
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not isinstance(data.get("filters", []), list):
        raise SystemExit(f"{path}: expected a top-level 'filters:' list")
    specs = []
    for i, raw in enumerate(data.get("filters") or [], 1):
        try:
            specs.append(order_spec(raw))
        except SpecError as e:
            raise SystemExit(f"{path}: filter #{i}: {e}")
    return specs


def save_specs(specs: list[dict], path: Path | None = None, *, sort: bool = True) -> None:
    path = path or FILTERS_FILE
    specs = [order_spec(s) for s in specs]
    if sort:
        specs.sort(key=key_of)
    body = yaml.safe_dump(
        {"filters": specs}, sort_keys=False, allow_unicode=True, width=100
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + body, encoding="utf-8", newline="\n")


def fetch_live(svc):
    labels = gmail.list_labels(svc)
    id_to_name = {l["id"]: l["name"] for l in labels}
    live = [(f["id"], api_to_spec(f, id_to_name)) for f in gmail.list_filters(svc)]
    return labels, live


def merge_with_live(existing: list[dict], live: list[dict]) -> list[dict]:
    """Make the list equal live Gmail, keeping the file's order and annotations.

    Filters in both keep the file's version (with its name/note/backfill); filters only in
    the file are dropped; filters only in Gmail are appended.
    """
    live_left = Counter(key_of(s) for s in live)
    kept = []
    for spec in existing:
        k = key_of(spec)
        if live_left[k] > 0:
            live_left[k] -= 1
            kept.append(spec)
    represented = Counter(key_of(s) for s in kept)
    added = []
    for spec in live:
        k = key_of(spec)
        if represented[k] > 0:
            represented[k] -= 1
        else:
            added.append(spec)
    return kept + added


def cmd_pull(args) -> int:
    if args.merge and FILTERS_FILE.exists():
        existing = load_specs()
        svc = gmail.get_service()
        _, live = fetch_live(svc)
        merged = merge_with_live(existing, [s for _, s in live])
        dropped = len(existing) - sum(1 for e in existing if key_of(e) in {key_of(m) for m in merged})
        save_specs(merged, sort=False)
        print(f"Merged: {len(merged)} filters in the file now match Gmail "
              f"({len(existing) - dropped} kept with annotations, {dropped} removed "
              f"because they are no longer in Gmail, {len(merged) - (len(existing) - dropped)} added).")
        return 0
    if FILTERS_FILE.exists() and not args.force:
        raise SystemExit(
            f"{FILTERS_FILE} already exists; pull would overwrite it (including any "
            "names/notes you added). Use --merge to adopt Gmail's filters but keep your "
            "annotations, or --force to overwrite."
        )
    svc = gmail.get_service()
    _, live = fetch_live(svc)
    save_specs([s for _, s in live])
    print(f"Wrote {len(live)} filters to {FILTERS_FILE}")
    return 0


def print_plan(to_create, to_delete, unchanged) -> None:
    for s in to_create:
        print("  + create  " + describe(s))
    for _, s in to_delete:
        print("  - delete  " + describe(s))
    print(f"{len(to_create)} to create, {len(to_delete)} to delete, {unchanged} unchanged")


def cmd_diff(args) -> int:
    desired = load_specs()
    svc = gmail.get_service()
    _, live = fetch_live(svc)
    print_plan(*diff(desired, live))
    return 0


def cmd_push(args) -> int:
    desired = load_specs()
    svc = gmail.get_service()
    labels, live = fetch_live(svc)
    to_create, to_delete, unchanged = diff(desired, live)
    if not args.prune:
        if to_delete:
            print(f"Not deleting {len(to_delete)} live filter(s) missing from the file "
                  "(pass --prune to delete them):")
            for _, s in to_delete:
                print("  ? " + describe(s))
        to_delete = []
    print_plan(to_create, to_delete, unchanged)
    backfill = workflow.plan_backfill(svc, to_create) if args.backfill else []
    if not args.apply:
        print("Dry run. Re-run with --apply to make these changes.")
        return 0
    if not to_create and not to_delete:
        return 0

    name_to_id = {l["name"]: l["id"] for l in labels}
    missing = sorted({n for s in to_create for n in labels_needed(s, name_to_id)})
    for name in missing:
        name_to_id[name] = gmail.create_label(svc, name)["id"]
        print(f"created label {name!r}")

    # Create first, then delete, so mail is never briefly unfiltered. If Gmail rejects a
    # filter we stop before deleting anything; fixing it and re-running is safe.
    for s in to_create:
        try:
            gmail.create_filter(svc, spec_to_api(s, name_to_id))
        except HttpError as e:
            raise SystemExit(f"Gmail rejected this filter, nothing was deleted:\n  "
                             f"{describe(s)}\n{e}")
    for fid, _ in to_delete:
        gmail.delete_filter(svc, fid)
    workflow.run_backfill(svc, backfill, name_to_id)
    print("Done.")
    return 0


def cmd_queue(args) -> int:
    svc = gmail.get_service()
    names = {"create": args.create_label, "bring_back": args.bring_back_label}
    snap = workflow.build_queue(svc, names, limit=args.limit, body_chars=args.body_chars)
    out = Path(args.out) if args.out else QUEUE_FILE
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    by_kind = {k: sum(k in m["queues"] for m in snap["messages"]) for k in snap["queue_labels"]}
    print(f"Wrote {len(snap['messages'])} message(s) to {out}")
    for kind, name in snap["queue_labels"].items():
        more = snap["remaining_after_this_batch"][kind]
        print(f"  {name!r}: {by_kind[kind]} in this batch, {more} more waiting")
    for err in snap["filter_errors"]:
        print(f"  could not test filter: {err}")
    return 0


def cmd_resolve(args) -> int:
    path = Path(args.snapshot) if args.snapshot else QUEUE_FILE
    if not path.exists():
        raise SystemExit(f"{path} not found; run `queue` first.")
    snap = json.loads(path.read_text(encoding="utf-8"))
    svc = gmail.get_service()
    workflow.resolve_queue(svc, snap, apply=args.apply, restore=args.restore)
    if args.apply:
        path.unlink()
        print(f"Removed {path}")
    else:
        print("Dry run. Re-run with --apply to make these changes.")
    return 0


def main(argv=None) -> int:
    # Subjects can contain emoji etc.; never crash on a legacy Windows console encoding.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    p = argparse.ArgumentParser(prog="email_filters", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    pull = sub.add_parser("pull", help="write the live Gmail filters to filters/filters.yaml")
    pull.add_argument("--force", action="store_true", help="overwrite an existing file")
    pull.add_argument("--merge", action="store_true",
                      help="make the file match Gmail but keep names/notes of rules that still exist")

    sub.add_parser("diff", help="show what push would change")

    push = sub.add_parser("push", help="apply filters/filters.yaml to Gmail (dry run by default)")
    push.add_argument("--apply", action="store_true", help="actually make the changes")
    push.add_argument("--prune", action="store_true",
                      help="also delete live filters that are not in the file")
    push.add_argument("--backfill", action="store_true",
                      help="also apply each NEW filter to matching mail already in the inbox")

    queue = sub.add_parser("queue", help="snapshot the 'Create Filter' / 'Bring Back In' mail")
    queue.add_argument("--limit", type=int, default=workflow.DEFAULT_LIMIT,
                       help="max messages per label per batch (default %(default)s)")
    queue.add_argument("--body-chars", type=int, default=workflow.DEFAULT_BODY_CHARS,
                       help="max body characters kept per message (default %(default)s)")
    queue.add_argument("--out", help=f"snapshot path (default {QUEUE_FILE})")
    queue.add_argument("--create-label", default=workflow.QUEUE_LABELS["create"])
    queue.add_argument("--bring-back-label", default=workflow.QUEUE_LABELS["bring_back"])

    resolve = sub.add_parser("resolve", help="remove the queue labels from the snapshot's mail")
    resolve.add_argument("--snapshot", help=f"snapshot path (default {QUEUE_FILE})")
    resolve.add_argument("--apply", action="store_true", help="actually make the changes")
    resolve.add_argument("--restore", action="store_true",
                         help="also move 'Bring Back In' mail back to the inbox")

    args = p.parse_args(argv)
    handler = {"pull": cmd_pull, "diff": cmd_diff, "push": cmd_push,
               "queue": cmd_queue, "resolve": cmd_resolve}[args.cmd]
    return handler(args)
