"""CLI tests against an in-memory fake of the Gmail layer."""
import pytest

from email_filters import cli, gmail


class FakeGmail:
    def __init__(self, labels, filters):
        self.labels = labels
        self.filters = filters
        self.n = 0

    def install(self, monkeypatch):
        monkeypatch.setattr(gmail, "get_service", lambda: object())
        monkeypatch.setattr(gmail, "list_labels", lambda svc: list(self.labels))
        monkeypatch.setattr(gmail, "list_filters", lambda svc: list(self.filters))
        monkeypatch.setattr(gmail, "create_label", self.create_label)
        monkeypatch.setattr(gmail, "create_filter", self.create_filter)
        monkeypatch.setattr(gmail, "delete_filter", self.delete_filter)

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
    fake = FakeGmail(
        labels=[{"id": "INBOX", "name": "INBOX"}, {"id": "Label_1", "name": "Old"}],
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
    assert len(fake.labels) == 2


def test_push_apply_creates_label_and_filter_but_does_not_prune(env):
    fake, path = env
    write(path, WANT)
    cli.main(["push", "--apply"])
    assert {l["name"] for l in fake.labels} == {"INBOX", "Old", "Newsletters"}
    assert len(fake.filters) == 2  # stale one kept without --prune
    new = fake.filters[-1]
    assert new["criteria"] == {"from": "news@x.com"}
    assert new["action"]["removeLabelIds"] == ["INBOX"]
    assert new["action"]["addLabelIds"] == ["Label_3"]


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
