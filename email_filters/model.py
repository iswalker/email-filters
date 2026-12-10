"""Pure logic: convert between Gmail API filters and the YAML spec, and diff them.

No network access here, so it is fully unit-testable.

A *spec* is a plain dict::

    {"criteria": {"from": "news@example.com"},
     "actions":  {"labels": ["Newsletters"], "archive": True}}
"""
from __future__ import annotations

import json
from collections import Counter

# Spec criteria key -> Gmail API criteria key
CRITERIA_KEYS = {
    "from": "from",
    "to": "to",
    "subject": "subject",
    "query": "query",
    "negated_query": "negatedQuery",
    "has_attachment": "hasAttachment",
    "exclude_chats": "excludeChats",
    "size": "size",
    "size_comparison": "sizeComparison",
}
BOOL_CRITERIA = {"has_attachment", "exclude_chats"}

# Spec flag -> (Gmail API field, system label id)
FLAG_ACTIONS = {
    "archive": ("removeLabelIds", "INBOX"),
    "mark_read": ("removeLabelIds", "UNREAD"),
    "never_spam": ("removeLabelIds", "SPAM"),
    "never_important": ("removeLabelIds", "IMPORTANT"),
    "star": ("addLabelIds", "STARRED"),
    "trash": ("addLabelIds", "TRASH"),
    "always_important": ("addLabelIds", "IMPORTANT"),
}
ACTION_KEYS = set(FLAG_ACTIONS) | {"labels", "remove_labels", "forward"}
# `name` / `note` are free-form annotations and `backfill: false` opts a rule out of
# `push --backfill`; none of them affect how filters are compared.
TOP_KEYS = {"criteria", "actions", "name", "note", "backfill"}


class SpecError(ValueError):
    pass


def normalize(spec: dict) -> dict:
    """Canonical form: strip whitespace, drop empty/false values, sort label lists."""
    extra = set(spec) - TOP_KEYS
    if extra:
        raise SpecError(f"unknown filter key(s): {sorted(extra)}")
    criteria = {}
    for key, value in (spec.get("criteria") or {}).items():
        if key not in CRITERIA_KEYS:
            raise SpecError(f"unknown criteria key {key!r}")
        if key in BOOL_CRITERIA:
            if value:
                criteria[key] = True
        elif key == "size":
            if value not in (None, ""):
                criteria[key] = int(value)
        elif isinstance(value, str):
            if value.strip():
                criteria[key] = value.strip()
        elif value:
            raise SpecError(f"criteria {key!r} must be a string")

    actions = {}
    for key, value in (spec.get("actions") or {}).items():
        if key not in ACTION_KEYS:
            raise SpecError(f"unknown action key {key!r}")
        if key in ("labels", "remove_labels"):
            names = [value] if isinstance(value, str) else list(value or [])
            if names:
                actions[key] = sorted(set(names))
        elif key == "forward":
            if value:
                actions[key] = str(value).strip()
        elif value:
            actions[key] = True

    if not criteria:
        raise SpecError("filter has no criteria")
    if not actions:
        raise SpecError("filter has no actions")
    return {"criteria": criteria, "actions": actions}


def key_of(spec: dict) -> str:
    return json.dumps(normalize(spec), sort_keys=True)


def order_spec(spec: dict) -> dict:
    """Normalized spec with keys in a stable, readable order (for YAML output).

    Keeps the optional `name` / `note` annotations (first), which `normalize` drops.
    """
    meta = {k: str(spec[k]).strip() for k in ("name", "note") if str(spec.get(k) or "").strip()}
    if spec.get("backfill") is False:
        meta["backfill"] = False
    spec = normalize(spec)
    criteria = {k: spec["criteria"][k] for k in CRITERIA_KEYS if k in spec["criteria"]}
    order = ["labels", "remove_labels", *FLAG_ACTIONS, "forward"]
    actions = {k: spec["actions"][k] for k in order if k in spec["actions"]}
    return {**meta, "criteria": criteria, "actions": actions}


def api_to_spec(api_filter: dict, id_to_name: dict[str, str]) -> dict:
    """Gmail API filter resource -> spec. Label ids become names."""
    criteria = {}
    for key, api_key in CRITERIA_KEYS.items():
        if api_key in (api_filter.get("criteria") or {}):
            criteria[key] = api_filter["criteria"][api_key]

    action = api_filter.get("action") or {}
    added = list(action.get("addLabelIds") or [])
    removed = list(action.get("removeLabelIds") or [])
    actions: dict = {}
    for flag, (field, label_id) in FLAG_ACTIONS.items():
        bucket = added if field == "addLabelIds" else removed
        if label_id in bucket:
            bucket.remove(label_id)
            actions[flag] = True
    if added:
        actions["labels"] = [id_to_name.get(i, i) for i in added]
    if removed:
        actions["remove_labels"] = [id_to_name.get(i, i) for i in removed]
    if action.get("forward"):
        actions["forward"] = action["forward"]
    return normalize({"criteria": criteria, "actions": actions})


def labels_needed(spec: dict, name_to_id: dict[str, str]) -> set[str]:
    actions = normalize(spec)["actions"]
    names = set(actions.get("labels", [])) | set(actions.get("remove_labels", []))
    return {n for n in names if n not in name_to_id}


def spec_to_api(spec: dict, name_to_id: dict[str, str]) -> dict:
    """Spec -> Gmail API filter body. Every label name must already exist."""
    spec = normalize(spec)
    criteria = {}
    for key, value in spec["criteria"].items():
        criteria[CRITERIA_KEYS[key]] = value
    if "size" in criteria and "sizeComparison" not in criteria:
        raise SpecError("criteria 'size' requires 'size_comparison' (larger or smaller)")

    add: list[str] = []
    remove: list[str] = []
    actions = spec["actions"]
    for flag, (field, label_id) in FLAG_ACTIONS.items():
        if actions.get(flag):
            (add if field == "addLabelIds" else remove).append(label_id)
    add += [name_to_id[n] for n in actions.get("labels", [])]
    remove += [name_to_id[n] for n in actions.get("remove_labels", [])]

    action: dict = {}
    if add:
        action["addLabelIds"] = add
    if remove:
        action["removeLabelIds"] = remove
    if "forward" in actions:
        action["forward"] = actions["forward"]
    return {"criteria": criteria, "action": action}


def diff(desired: list[dict], live: list[tuple[str, dict]]):
    """Compare desired specs with live (id, spec) pairs, treating filters as a multiset.

    Returns (to_create, to_delete, unchanged_count) where to_delete holds (id, spec).
    """
    live_budget = Counter(key_of(s) for _, s in live)
    to_create = []
    for spec in desired:
        k = key_of(spec)
        if live_budget[k] > 0:
            live_budget[k] -= 1
        else:
            to_create.append(spec)

    desired_budget = Counter(key_of(s) for s in desired)
    to_delete = []
    for fid, spec in live:
        k = key_of(spec)
        if desired_budget[k] > 0:
            desired_budget[k] -= 1
        else:
            to_delete.append((fid, spec))

    return to_create, to_delete, len(desired) - len(to_create)


def describe(spec: dict) -> str:
    s = normalize(spec)
    crit = ", ".join(f"{k}={v!r}" for k, v in s["criteria"].items())
    act = ", ".join(
        f"{k}={v}" if not isinstance(v, bool) else k for k, v in s["actions"].items()
    )
    return f"IF {crit}  THEN {act}"
