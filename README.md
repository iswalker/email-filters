# Email Filters

Gmail filters as code. Your filters live in `filters/filters.yaml`; a small CLI compares
that file with your live Gmail filters and applies the difference.

`filters/filters.yaml` is **personal and git-ignored**, like `config/credentials.json`: each
user keeps their own rules locally. [`filters/filters.example.yaml`](filters/filters.example.yaml)
shows the format.

## Setup

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Gmail API setup (one time)

A service account can't reach a personal Gmail account, so this uses OAuth as you.

1. In [Google Cloud Console](https://console.cloud.google.com/), create (or pick) a project.
2. **APIs & Services → Library** → enable the **Gmail API**.
3. **APIs & Services → OAuth consent screen** → set it up (External is fine) and add your
   Gmail address under **Test users**. Note: while the app is in *Testing*, Google expires
   the login every 7 days; the tool just asks you to log in again.
4. **Credentials → Create credentials → OAuth client ID → Desktop app**. Download the JSON
   and save it as `config/credentials.json`.
5. Run any command below. A browser opens for you to approve access; the token is saved to
   `config/token.json`.

Both files are git-ignored. Scopes requested: `gmail.settings.basic` (filters) and
`gmail.labels` (create labels). The tool cannot read your mail.

## Usage

```powershell
python -m email_filters pull                       # live Gmail -> filters/filters.yaml
python -m email_filters diff                       # what would push change?
python -m email_filters push                       # dry run (default)
python -m email_filters push --apply               # create missing filters/labels
python -m email_filters push --apply --prune       # ...and delete filters not in the file
```

Typical flow: `pull` once to import what you have (or copy the example file), then edit
the YAML and `diff` / `push --apply`. Back the file up yourself if you want history.

- `push` never deletes anything unless you pass `--prune`.
- Gmail filters can't be edited in place, so changing a filter is a create + delete. New
  filters are created before old ones are removed.
- Missing labels are created automatically. Nested labels use `Parent/Child`.
- `pull` regenerates the file, so YAML comments are not preserved.

## Format

```yaml
filters:
  - criteria:
      from: newsletter@example.com      # from, to, subject, query, negated_query,
      has_attachment: true              # has_attachment, exclude_chats,
    actions:                            # size + size_comparison (larger|smaller)
      labels: [Newsletters]             # add these labels (created if missing)
      archive: true                     # skip the inbox
      mark_read: true
      # also: star, trash, never_spam, always_important, never_important,
      #       remove_labels: [...], forward: someone@example.com
```

`forward` addresses must already be verified in Gmail.

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest
```
