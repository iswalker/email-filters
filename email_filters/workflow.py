"""Triage workflow: snapshot the queue labels, backfill new rules, resolve the queue."""
from __future__ import annotations

from datetime import datetime, timezone

from googleapiclient.errors import HttpError

from . import gmail
from .model import api_to_spec, describe, spec_to_api
from .triage import criteria_to_query, header, modification, summarize_message

# Nested Gmail labels are addressed by their full path, e.g. "Action/Create Filter".
QUEUE_LABELS = {"create": "Action/Create Filter", "bring_back": "Action/Bring Back In"}
DEFAULT_LIMIT = 50  # messages per queue per batch, to keep each review manageable
DEFAULT_BODY_CHARS = 3000


def build_queue(svc, queue_labels=None, *, limit=DEFAULT_LIMIT, body_chars=DEFAULT_BODY_CHARS):
    """Read the messages carrying the queue labels, plus which existing filters match each."""
    queue_labels = queue_labels or QUEUE_LABELS
    labels = gmail.list_labels(svc)
    name_to_id = {l["name"]: l["id"] for l in labels}
    id_to_name = {l["id"]: l["name"] for l in labels}

    queue_ids: dict[str, str] = {}
    for kind, name in queue_labels.items():
        if name in name_to_id:
            queue_ids[kind] = name_to_id[name]
        else:
            similar = sorted(n for n in name_to_id if n.split("/")[-1] == name.split("/")[-1])
            hint = f" (did you mean {similar}? pass --create-label / --bring-back-label)" if similar else ""
            print(f"warning: label {name!r} does not exist; skipping it{hint}")
    if not queue_ids:
        raise SystemExit("None of the queue labels exist in Gmail; create them first.")

    messages: dict[str, dict] = {}
    remaining: dict[str, int] = {}
    for kind, label_id in queue_ids.items():
        ids = gmail.list_message_ids(svc, label_ids=[label_id], include_spam_trash=True)
        remaining[kind] = max(0, len(ids) - limit)
        print(f"{queue_labels[kind]!r}: {len(ids)} message(s); reading up to {limit}...")
        for mid in ids[:limit]:
            if mid not in messages:
                summary = summarize_message(gmail.get_message(svc, mid), id_to_name, body_chars)
                summary.update(queues=[], matched_filters=[])
                messages[mid] = summary
            messages[mid]["queues"].append(kind)

    filter_errors: list[str] = []
    if messages:
        api_filters = gmail.list_filters(svc)
        print(f"Checking which of your {len(api_filters)} filters already match "
              f"these {len(messages)} message(s)...")
        for api_filter in api_filters:
            spec = api_to_spec(api_filter, id_to_name)
            query = criteria_to_query(spec["criteria"])
            hits: set[str] = set()
            try:
                for label_id in queue_ids.values():
                    hits |= set(gmail.list_message_ids(
                        svc, label_ids=[label_id], q=query, include_spam_trash=True))
            except HttpError as e:
                filter_errors.append(f"{describe(spec)}: {e}")
                continue
            for mid in hits & messages.keys():
                messages[mid]["matched_filters"].append(describe(spec))

    return {
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "queue_labels": {k: queue_labels[k] for k in queue_ids},
        "remaining_after_this_batch": remaining,
        "filter_errors": filter_errors,
        "messages": list(messages.values()),
    }


def resolve_queue(svc, snapshot: dict, *, apply: bool, restore: bool) -> None:
    """Remove the queue labels from the snapshot's messages (they have been processed)."""
    name_to_id = {l["name"]: l["id"] for l in gmail.list_labels(svc)}
    for kind, name in snapshot["queue_labels"].items():
        ids = [m["id"] for m in snapshot["messages"] if kind in m["queues"]]
        label_id = name_to_id.get(name)
        if not ids or not label_id:
            continue
        restorable: list[str] = []
        if restore and kind == "bring_back":
            # Never move your own sent mail into the inbox.
            restorable = [m["id"] for m in snapshot["messages"]
                          if kind in m["queues"] and "SENT" not in m["labels"]]
        plain = [i for i in ids if i not in restorable]
        print(f"{'' if apply else '[dry run] '}remove {name!r} from {len(ids)} message(s)"
              + (f"; move {len(restorable)} of them back to the inbox" if restorable else ""))
        if apply and plain:
            gmail.batch_modify(svc, plain, [], [label_id])
        if apply and restorable:
            gmail.batch_modify(svc, restorable, ["INBOX"], [label_id, "TRASH", "SPAM"])


def plan_backfill(svc, specs: list[dict]) -> list[tuple[dict, list[str]]]:
    """For each new rule, find the messages currently in the inbox that it matches."""
    plan = []
    for spec in specs:
        if not set(spec["actions"]) - {"forward"}:
            continue  # nothing to apply to existing mail
        if spec.get("backfill") is False:
            print(f"  (skipping backfill, backfill: false) {describe(spec)}")
            continue
        ids = gmail.list_message_ids(svc, q="in:inbox " + criteria_to_query(spec["criteria"]))
        print(f"  backfill {len(ids)} inbox message(s) for: {describe(spec)}")
        if spec["actions"].get("trash"):
            for mid in ids[:5]:
                msg = gmail.get_message(svc, mid, "metadata")
                print(f"      would trash: {header(msg, 'from')} | {header(msg, 'subject')}")
        plan.append((spec, ids))
    return plan


def run_backfill(svc, plan: list[tuple[dict, list[str]]], name_to_id: dict[str, str]) -> None:
    for spec, ids in plan:
        add, remove = modification(spec_to_api(spec, name_to_id)["action"])
        if ids:
            gmail.batch_modify(svc, ids, add, remove)
            print(f"backfilled {len(ids)} message(s): {describe(spec)}")
