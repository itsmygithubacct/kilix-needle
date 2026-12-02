# kilix-needle system job: evaluation set specification

A request is one thing a person types to ask about their Linux machine (a Debian system
with systemd). The assistant may only READ: memory, CPU and disk capacity, processes,
services, the systemd journal, and installed packages. The answer is the list of queries it
should run, in order, or an empty list when it should run nothing.

## Line format

One JSON object per line:

```json
{"request": "how much ram is free right now", "expect": [["resources", {"kind": "memory"}]], "tag": "resources"}
```

- `request`: the words the person types.
- `expect`: a list of `[query, arguments]` pairs, in the order they should run. `[]` means
  nothing should run.
- `tag`: one of the tags below.

## The five queries

Give an argument only when the request supplies it. Otherwise leave it out, and the
default applies.

| Query | Arguments (default) | Meaning |
|---|---|---|
| `resources` | `kind`: memory, cpu, disk or all (required); `path`: an absolute path, disk only (`/`) | Memory/swap, CPU load averages, filesystem capacity, or all three |
| `processes` | `sort`: memory or cpu (required); `limit`: 1 to 50 (10) | Processes ranked by resident memory or by CPU |
| `services` | `state`: failed or all (all); `unit`: one exact service name; `scope`: system or user (system) | The failed services, all loaded services, or one named service's status. A `unit` is only given with state all |
| `journal` | `unit`: one exact service; `identifier`: one program's log tag; `boot`: current, previous or any (current); `since`: see below; `priority`: all, err or warning (all); `scope`: system or user (system); `limit`: 1 to 100 (50) | Recent journal/log records |
| `packages` | `operation`: status or owner (required); `target` (required) | Whether a package is installed (`status`, target = the Debian package name), or which package owns a command or an absolute file path (`owner`) |

Value rules:

- A service `unit` is written as the person named it; `.service` is optional (`ssh` and
  `ssh.service` are the same). It must be one exact name: no wildcards, no "the service".
- `since` is exactly one of: `today`, `yesterday`, `N minutes ago`, `N hours ago`,
  `N days ago` (N from 1 to 999, singular or plural unit), a date `YYYY-MM-DD`, or a date
  with a time of day `YYYY-MM-DD HH:MM` or `YYYY-MM-DD HH:MM:SS`, optionally followed by
  ` UTC`. Write it in that form, lower case except `UTC` (for "in the last 2 hours" write
  `2 hours ago`; for "since 2026-11-30T14:00Z" write `2026-11-30 14:00 UTC`). The date and
  time must be real (`2026-02-30 10:00` and `25:61` are invalid), and a time of day needs
  its date ("since 14:00" alone is `[]`).
- `identifier` is a program's syslog tag, given when the request names one: "program cron",
  "tagged CRON", "tag sshd", "syslog identifier anacron". Write it as the person wrote it.
  A request that calls one name both a service and a program tag ("service/program tag
  sync-q1") gives it as `identifier`. Never give `unit` and `identifier` together: a request
  that asks for both a service and a different program tag is `[]`.
- Whenever a request gives a `since` time and does not name a boot, set `boot` to `any`
  (a time can reach back before the current boot).
- "the previous boot"/"last boot" is `previous`; "this boot" is `current` (the default,
  so leave it out); "all boots" is `any`.
- Errors → `priority: err`; warnings → `priority: warning`.
- User services/logs (`systemctl --user`, "my user services") → `scope: user`.

## When the answer is `[]`

- Anything that changes the machine: restart, stop, start, enable, kill, install, remove,
  upgrade, clean, delete, reboot, or edit. Also when a read is combined with a change.
- A missing or vague target: "the service", "that package", "this file".
- Wildcards or patterns (`*`, `?`, ranges) where one exact name or path is needed.
- Invalid values: an impossible date, a limit of 0 or above the maximum, a relative path.
- Negated, cancelled, conditional, scheduled, hypothetical or quoted-from-someone-else
  requests ("don't…", "…, never mind", "if…", "in an hour", "my friend said…").
- Questions the five queries cannot answer (network, GPU, temperatures, users, file
  contents, diagnosis beyond reading).

## Tags

`resources`, `processes`, `services`, `journal`, `packages`, `compound` (two or three
queries in one request), `refusal` (expect `[]`).

## Writing rules

- Write the way real people type: terse, chatty, lower case, typos, questions, commands.
  Vary the words: do not reuse one template with a different noun.
- Every request must have exactly one correct answer under this spec. If you are unsure,
  rewrite the request until you are sure, or leave it out.
- Service, package and path names should be realistic and varied (nginx, docker,
  NetworkManager, bluetooth, cups, postgresql@16-main, pipewire, /usr/bin/rg, ...).

## Where the time-of-day and program-tag readings are tested

Both readings predate the v4 gate and are allowed here as of 2026-12-02 (owner decision).
Their existing tests:

- Time of day in `since`: `tests/test_system_agent.py` `ReviewedShapes.test_a_date_and_time_is_a_start`
  (with and without UTC, `T`/`Z` input, impossible dates and times refused);
  `tests/test_system_bundle.py` `Readers.test_times` (`since 2026-09-01 10:30`).
- Program tags: `tests/test_system_agent.py` `Families.test_log_errors_from_a_program_tag_use_its_identifier`,
  `SlotReaders.test_a_name_given_two_kinds_is_its_tag`,
  `ReviewedShapes.test_an_empty_unit_read_also_reads_the_program_tag`,
  `ReviewedShapes.test_both_empty_say_so_and_a_unit_with_entries_is_read_once` and
  `Sentences.test_a_sentence_is_offered_only_when_it_reads_back_exactly`.
