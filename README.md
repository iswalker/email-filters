# Email Filters

Version-controlled Gmail filters.

## Layout

- `filters/` — Gmail filter exports (e.g. `mailFilters.xml`)

## Exporting / importing filters

Gmail → Settings (gear) → **See all settings** → **Filters and Blocked Addresses**:

- **Export:** tick the filters → *Export* → save the downloaded `mailFilters.xml` into `filters/`, then commit.
- **Import:** *Import filters* → choose the file from `filters/`.

Credentials and tokens are git-ignored; never commit them.
