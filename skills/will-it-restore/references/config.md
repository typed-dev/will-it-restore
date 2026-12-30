# Config

`.will-it-restore.json` in the repository root, or any file passed with `--config`. Every key is optional and unknown keys are rejected.

```json
{
  "max_backup_age_hours": 26,
  "max_data_age_hours": 48,
  "max_restore_seconds": 900,
  "min_size_bytes": 1000000,
  "image": "postgis/postgis:17-3.5",
  "tables": {
    "users": { "min_rows": 1000 },
    "billing.invoices": { "min_rows": 1 }
  },
  "allow_empty": ["password_resets"],
  "freshness": { "payments": "captured_at" },
  "required_paths": ["uploads"],
  "min_files": 100,
  "covered_elsewhere": ["search-index"]
}
```

| Key | Meaning | When broken |
|---|---|---|
| `max_backup_age_hours` | Oldest acceptable backup. Without it, 48 h gives a WARN | FAIL |
| `max_data_age_hours` | Oldest acceptable newest row | FAIL |
| `max_restore_seconds` | Your recovery time objective, measured on this machine | FAIL |
| `min_size_bytes` | Smallest plausible file | FAIL |
| `image` | Database image to restore into. `--image` wins over it | |
| `tables` | Tables that must exist, with a minimum row count | FAIL |
| `allow_empty` | Tables that are normally empty | silences the WARN |
| `freshness` | Timestamp column to use for a table, when it is not named like `created_at` | |
| `required_paths`, `min_files` | What a tar archive must contain | FAIL |
| `covered_elsewhere` | Compose volumes or services that are backed up another way, or need no backup | silences the WARN |

One config applies to every backup in the run. Use separate files with `--config` when two databases need different rules.
