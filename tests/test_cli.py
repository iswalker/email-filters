"""CLI tests against an in-memory fake of the Gmail layer."""
import base64
import json

import pytest

from email_filters import cli, gmail


def make_msg(mid, frm, subject, body, labels):
    data = base64.urlsafe_b64encode(body.encode()).decode()
    return {"id": mid, "threadId": "t" + mid, "snippet": body[:20], "labelIds": list(labels),
            "payload": {"mimeType": "text/plain", "body": {"data": data}, "headers": [
                {"name": "From", "value": frm}, {"name": "Subject", "value": subject}]}}


class FakeGmail:
    def __init__(self, labels, filters):
        self.labels = labels
        self.filters = filters
        self.n = 0
        self.msgs = {}  # id -> Gmail message resource
        self.q_results = {}  # search query -> ids returned for it
        self.modified = []  # (ids, add, remove) per batch_modify call

    def install(self, monkeypatch):
        monkeypatch.setattr(gmail, "get_service", lambda: object())
        monkeypatch.setattr(gmail, "list_labels", lambda svc: list(self.labels))
        monkeypatch.setattr(gmail, "list_filters", lambda svc: list(self.filters))
        monkeypatch.setattr(gmail, "create_label", self.create_label)
        monkeypatch.setattr(gmail, "create_filter", self.create_filter)
        monkeypatch.setattr(gmail, "delete_filter", self.delete_filter)
        monkeypatch.setattr(gmail, "list_message_ids", self.list_message_ids)
        monkeypatch.setattr(gmail, "get_message", lambda svc, mid, fmt="full": self.msgs[mid])
        monkeypatch.setattr(gmail, "batch_modify", self.batch_modify)

    def list_message_ids(self, svc, *, label_ids=None, q=None, include_spam_trash=False):
        ids = list(self.q_results.get(q, [])) if q else list(self.msgs)
        return [i for i in ids if all(l in self.msgs[i]["labelIds"] for l in label_ids or [])] \
            if label_ids else ids

    def batch_modify(self, svc, ids, add, remove):
        self.modified.append((list(ids), list(add), list(remove)))

    def create_label(self, svc, name):
        label = {"id": f"Label_{len(self.labels) + 1}", "name": name}
        self.labels.append(label)
        return label

    def create_filter(self, svc, body):
        self.n += 1
        self.filters.append({"id": f"f{self.n}", **body})

    def delete_filter(self, svc, fid):
        self.filters[:] = [f for f in self.filters if f["id"] != fid]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "FILTERS_FILE", tmp_path / "filters.yaml")
    monkeypatch.setattr(cli, "QUEUE_FILE", tmp_path / "queue" / "queue.json")
    fake = FakeGmail(
        labels=[{"id": "INBOX", "name": "INBOX"}, {"id": "Label_1", "name": "Old"},
                {"id": "Label_8", "name": "Action/Create Filter"},
                {"id": "Label_9", "name": "Action/Bring Back In"}],
        filters=[{"id": "live1", "criteria": {"from": "stale@x.com"},
                  "action": {"addLabelIds": ["Label_1"]}}],
    )
    fake.install(monkeypatch)
    return fake, tmp_path / "filters.yaml"


def write(path, text):
    path.write_text(text, encoding="utf-8")


WANT = """filters:
  - criteria: {from: news@x.com}
    actions: {labels: [Newsletters], archive: true}
"""


def test_push_is_dry_run_by_default(env, capsys):
    fake, path = env
    write(path, WANT)
    assert cli.main(["push"]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert [f["id"] for f in fake.filters] == ["live1"]
    assert len(fake.labels) == 4


def test_push_apply_creates_label_and_filter_but_does_not_prune(env):
    fake, path = env
    write(path, WANT)
    cli.main(["push", "--apply"])
    assert "Newsletters" in {l["name"] for l in fake.labels}
    assert len(fake.filters) == 2  # stale one kept without --prune
    new = fake.filters[-1]
    assert new["criteria"] == {"from": "news@x.com"}
    assert new["action"]["removeLabelIds"] == ["INBOX"]
    assert new["action"]["addLabelIds"] == ["Label_5"]


def test_push_apply_prune_deletes_stale(env):
    fake, path = env
    write(path, WANT)
    cli.main(["push", "--apply", "--prune"])
    assert [f["id"] for f in fake.filters] == ["f1"]


def test_push_is_idempotent(env, capsys):
    fake, path = env
    write(path, WANT)
    cli.main(["push", "--apply", "--prune"])
    capsys.readouterr()
    cli.main(["push", "--apply", "--prune"])
    assert "0 to create, 0 to delete, 1 unchanged" in capsys.readouterr().out
    assert len(fake.filters) == 1


def test_pull_writes_names_and_roundtrips(env):
    fake, path = env
    cli.main(["pull"])
    text = path.read_text(encoding="utf-8")
    assert "stale@x.com" in text and "- Old" in text
    assert cli.main(["push"]) == 0  # file matches live: nothing to do


def test_bad_file_exits_with_message(env):
    _, path = env
    write(path, "filters:\n  - criteria: {from: a@x.com}\n    actions: {}\n")
    with pytest.raises(SystemExit, match="no actions"):
        cli.main(["diff"])


# --- queue / resolve / backfill ----------------------------------------------

def seed_queue(fake):
    fake.msgs = {
        "m1": make_msg("m1", "Stale <stale@x.com>", "Weekly digest", "Your weekly digest is here", ["INBOX", "Label_8"]),
        "m2": make_msg("m2", "Shop <deals@shop.com>", "Autoship updated", "You updated your autoship date. " * 3, ["INBOX", "Label_8"]),
        "m3": make_msg("m3", "Bank <alerts@bank.com>", "Payment posted", "Your payment of $5 posted today ok", ["TRASH", "Label_9"]),
    }
    fake.q_results = {"from:(stale@x.com)": ["m1"]}


def test_queue_snapshot_includes_bodies_queues_and_matching_filters(env):
    fake, _ = env
    seed_queue(fake)
    assert cli.main(["queue"]) == 0
    snap = json.loads(cli.QUEUE_FILE.read_text(encoding="utf-8"))
    by_id = {m["id"]: m for m in snap["messages"]}
    assert snap["queue_labels"] == {"create": "Action/Create Filter", "bring_back": "Action/Bring Back In"}
    assert by_id["m1"]["queues"] == ["create"]
    assert by_id["m3"]["queues"] == ["bring_back"]
    assert by_id["m2"]["body"].startswith("You updated your autoship date.")
    assert by_id["m1"]["matched_filters"] == ["IF from='stale@x.com'  THEN labels=['Old']"]
    assert by_id["m2"]["matched_filters"] == []
    assert snap["remaining_after_this_batch"] == {"create": 0, "bring_back": 0}


def test_queue_limit_reports_remaining(env):
    fake, _ = env
    seed_queue(fake)
    cli.main(["queue", "--limit", "1"])
    snap = json.loads(cli.QUEUE_FILE.read_text(encoding="utf-8"))
    assert len(snap["messages"]) == 2  # 1 per queue
    assert snap["remaining_after_this_batch"] == {"create": 1, "bring_back": 0}


def test_resolve_dry_run_then_apply_removes_labels_and_snapshot(env, capsys):
    fake, _ = env
    seed_queue(fake)
    cli.main(["queue"])
    cli.main(["resolve"])
    assert fake.modified == [] and cli.QUEUE_FILE.exists()
    cli.main(["resolve", "--apply"])
    assert fake.modified == [(["m1", "m2"], [], ["Label_8"]), (["m3"], [], ["Label_9"])]
    assert not cli.QUEUE_FILE.exists()


def test_resolve_restore_moves_bring_back_mail_to_inbox(env):
    fake, _ = env
    seed_queue(fake)
    cli.main(["queue"])
    cli.main(["resolve", "--apply", "--restore"])
    assert (["m3"], ["INBOX"], ["Label_9", "TRASH", "SPAM"]) in fake.modified


def test_restore_does_not_move_sent_mail_to_inbox(env):
    fake, _ = env
    seed_queue(fake)
    fake.msgs["m4"] = make_msg("m4", "Me <me@x.com>", "Fwd: receipt", "forwarded body here ok", ["SENT", "Label_9"])
    cli.main(["queue"])
    cli.main(["resolve", "--apply", "--restore"])
    assert (["m4"], [], ["Label_9"]) in fake.modified
    assert (["m3"], ["INBOX"], ["Label_9", "TRASH", "SPAM"]) in fake.modified


def test_push_backfill_dry_run_then_apply(env, capsys):
    fake, path = env
    seed_queue(fake)
    fake.q_results["in:inbox from:(news@x.com)"] = ["m1", "m2"]
    write(path, WANT)
    cli.main(["push", "--backfill"])
    assert "backfill 2 inbox message(s)" in capsys.readouterr().out
    assert fake.modified == []
    cli.main(["push", "--apply", "--backfill"])
    assert fake.modified == [(["m1", "m2"], ["Label_5"], ["INBOX"])]


def test_push_backfill_shows_what_a_trash_rule_would_trash(env, capsys):
    fake, path = env
    seed_queue(fake)
    fake.q_results["in:inbox from:(deals@shop.com)"] = ["m2"]
    write(path, "filters:\n  - criteria: {from: deals@shop.com}\n    actions: {trash: true}\n")
    cli.main(["push", "--backfill"])
    assert "would trash: Shop <deals@shop.com> | Autoship updated" in capsys.readouterr().out
    cli.main(["push", "--apply", "--backfill"])
    assert fake.modified == [(["m2"], ["TRASH"], ["INBOX"])]


def test_pull_refuses_to_overwrite_without_force(env):
    _, path = env
    write(path, "filters: []\n")
    with pytest.raises(SystemExit, match="--force"):
        cli.main(["pull"])
    cli.main(["pull", "--force"])
    assert "stale@x.com" in path.read_text(encoding="utf-8")


def test_name_and_note_are_kept_but_do_not_affect_diff(env, capsys):
    fake, path = env
    write(path, "filters:\n  - name: Digests\n    note: low value\n    criteria: {from: stale@x.com}\n"
                "    actions: {labels: [Old]}\n")
    assert [s["name"] for s in cli.load_specs()] == ["Digests"]
    cli.main(["push"])
    assert "0 to create, 0 to delete, 1 unchanged" in capsys.readouterr().out


def test_backfill_false_opts_a_rule_out(env, capsys):
    fake, path = env
    seed_queue(fake)
    fake.q_results["in:inbox from:(news@x.com)"] = ["m1"]
    write(path, "filters:\n  - backfill: false\n    criteria: {from: news@x.com}\n    actions: {archive: true}\n")
    cli.main(["push", "--apply", "--backfill"])
    assert "skipping backfill" in capsys.readouterr().out
    assert fake.modified == []
    assert len(fake.filters) == 2  # the filter itself is still created


def test_queue_warns_and_suggests_when_label_was_moved(env, capsys):
    fake, _ = env
    seed_queue(fake)
    cli.main(["queue", "--create-label", "Create Filter"])  # old, un-nested name
    out = capsys.readouterr().out
    assert "'Create Filter' does not exist" in out and "Action/Create Filter" in out


def test_pull_merge_adopts_live_but_keeps_annotations(env, capsys):
    fake, path = env
    fake.filters.append({"id": "live2", "criteria": {"from": "keep@x.com"},
                         "action": {"removeLabelIds": ["INBOX"]}})
    write(path, "filters:\n"
                "  - name: Keeper\n    note: n\n    backfill: false\n"
                "    criteria: {from: keep@x.com}\n    actions: {archive: true}\n"
                "  - name: Gone from Gmail\n    criteria: {from: gone@x.com}\n    actions: {trash: true}\n")
    cli.main(["pull", "--merge"])
    specs = cli.load_specs()
    assert [s.get("name") for s in specs] == ["Keeper", None]          # kept first, live-only appended
    assert specs[0]["backfill"] is False and specs[1]["criteria"] == {"from": "stale@x.com"}
    assert all("gone@x.com" not in str(s) for s in specs)
    assert "1 kept with annotations, 1 removed" in capsys.readouterr().out
    cli.main(["push"])
    assert "0 to create, 0 to delete, 2 unchanged" in capsys.readouterr().out
