"""Command line: pull / diff / push."""
from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from . import gmail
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

FILTERS_FILE = Path(__file__).resolve().parent.parent / "filters" / "filters.yaml"

HEADER = (
    "# Gmail filters. Edit, then run: python -m email_filters diff / push\n"
    "# Note: `pull` rewrites this file, so YAML comments are not preserved.\n"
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


def save_specs(specs: list[dict], path: Path | None = None) -> None:
    path = path or FILTERS_FILE
    specs = sorted((order_spec(s) for s in specs), key=key_of)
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


def cmd_pull(args) -> int:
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

    # Create first, then delete, so mail is never briefly unfiltered.
    for s in to_create:
        gmail.create_filter(svc, spec_to_api(s, name_to_id))
    for fid, _ in to_delete:
        gmail.delete_filter(svc, fid)
    print("Done.")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="email_filters", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull", help="overwrite filters/filters.yaml with the live Gmail filters")
    sub.add_parser("diff", help="show what push would change")
    push = sub.add_parser("push", help="apply filters/filters.yaml to Gmail (dry run by default)")
    push.add_argument("--apply", action="store_true", help="actually make the changes")
    push.add_argument("--prune", action="store_true",
                      help="also delete live filters that are not in the file")
    args = p.parse_args(argv)
    return {"pull": cmd_pull, "diff": cmd_diff, "push": cmd_push}[args.cmd](args)
