# Command-line reference

Run every command from the repository folder. `python -m AeroScout.main` accepts the same options.

| Command | What it does | Searches? |
|---|---|---|
| `python AeroScout/main.py` | Checks every route on a loop. `RUN_ONCE=true` makes it stop after one cycle. | Yes |
| `... --once` | Checks once and prints a summary. | Yes |
| `... --plan` | Reads the sheet and shows which routes come next, and why. | No |
| `... history BOM-DXB` | Shows stored fares, one trip at a time. | No |
| `... replay BOM-DXB RULE` | Shows when a rule would have alerted. | No |

`RULE` is one of `--target PRICE`, `--drop PERCENT` or `--new-low`.

| Option | Meaning |
|---|---|
| `--demo` | Use made-up fares. Needs no keys, contacts no service and saves no history. |
| `--json` | Print one JSON object. For a price check, use it with `--once`. |
| `--depart YYYY-MM-DD` | For `history` and `replay`: only the trip leaving on this date. Without it, `history` shows every trip and `replay` uses the most recently checked one. |

Results go to stdout. Logs go to stderr, so JSON output can be piped.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Finished. |
| 1 | A route failed, every alert for a route failed, a service was down, or no fares are stored for the request. |
| 2 | A setting or option is wrong. |

## JSON fields

Every reply has these fields. `schema_version` changes if a field is renamed, removed or changes meaning. New fields may be added without a change.

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | text | `"1.0"` |
| `command` | text | `check`, `plan`, `history` or `replay` |
| `demo` | true/false | `true` when the fares are made up |
| `generated_at` | text | UTC time |
| `exit_code` | number | Same as the process exit code |
| `error` | text or null | What went wrong. The command's own fields are missing when this is set. |

A wrong option, such as an unknown flag, is reported by the option parser as plain text on stderr with exit code 2, not as JSON.

### check

`origin`, `depart_date`, `return_date` and `routes`. Each route has:

| Field | Meaning |
|---|---|
| `destination` | Airport code from the sheet |
| `status` | See below |
| `detail` | Explanation for a failed, skipped or deferred route, else null |
| `price`, `currency`, `stops` | The cheapest fare found, or null |
| `previous_lowest` | The price it was compared with, or null on a new row |
| `target_price` | From the optional sheet column, or null |
| `alert_reasons` | List of texts, empty when no rule fired |
| `verdict` | `label`, `reason`, `basis`, `sample_size`, or null |

| Status | Meaning |
|---|---|
| `alerted` | At least one channel accepted the alert. In demo mode nothing is sent. |
| `recorded` | A rule fired, but no alert channel is set up. |
| `baseline` | First fare on a row without a price, stored as the starting price. |
| `no_change` | No rule fired. |
| `no_fares` | The search returned no usable fare. |
| `deferred` | Not checked now, because of the search budget. |
| `skipped` | The sheet row is incomplete or invalid. |
| `failed` | A search or sheet update failed. |
| `alert_failed` | A rule fired and every channel failed. It is tried again next time. |

`verdict.label` is `Low`, `Typical`, `High` or `Not enough data`. `verdict.basis` is `google_range` (Google's typical range), `own_history` (at least 10 earlier checks of the same trip) or `none`. `verdict.sample_size` counts earlier checks of the same trip.

### plan

`budget` (null without a limit), `projected_30_day_searches` with `fewest` and `most`, and `routes` with `position`, `destination`, `score` and `reason`.

### history

`trips`, each with the trip's details, its `verdict`, `points` (`at`, `price`, `source`) and `alerts`. `source` is `observed` for your own checks and `google` for history that Google supplied.

### replay

`trip`, `rule`, `alerts`, `alert_count`, `lowest`, `first_alert_above_lowest` (null without an alert), `sample` (`size`, `observed`, `google`) and `caveat`.

## Example

```bash
python AeroScout/main.py replay BOM-DXB --target 21000 --demo --json
```
