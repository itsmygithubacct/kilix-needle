# The admin job

Reference for [kilix-needle](../README.md).

`kilix-needle admin "…"` changes this machine. It has four tools, and nothing
else: no reboot, no files, users, firewall, cron, repositories, dist-upgrade or
autoremove.

| Tool | What it does |
| --- | --- |
| `service` | start, stop, restart, reload, enable or disable one systemd service, in system or user scope |
| `process` | send TERM, KILL or HUP to one PID or one exact program name |
| `packages` | install, remove or purge Debian packages |
| `updates` | `apt-get update` or `apt-get upgrade` |

```sh
kilix-needle admin "restart the nginx service"
kilix-needle admin "enable and start docker"
kilix-needle admin "restart the pipewire user service"
kilix-needle admin "kill process 4312"               # TERM; "force kill" is KILL
kilix-needle admin "install curl, jq and htop"
kilix-needle admin "update the package lists and upgrade"
kilix-needle admin --dry-run "purge vim"            # look and show; run nothing
```

It is an explicit verb: Ask and the router never choose it, it has no tuned
model and no MCP tool. It works outside Kilix too.

## Reading

The checks (`admin_job.py`) read the whole request into actions or into
nothing; every word must be a verb, a filler or the target they know. A target
is a name the request spells out. Negated, cancelled, conditional, scheduled,
reported or hypothetical requests, alternatives ("or"), questions, other
machines, shell syntax, "it" or "that", and targets chosen by a property
("whatever uses the memory") run nothing.

A list item is one name, and a list joined by commas ends with "and NAME"
("install curl, jq and htop"). A remark after a comma ("reload apache2, i just
added a vhost") is not read, so the request runs nothing rather than guess which
words are names. Options are read only in the typed `kill -9|-HUP|-TERM PID`
form. The rules are in [evals/admin/SPEC.md](../evals/admin/SPEC.md).

Wording the checks do not read, and that none of those rules refuses, goes to
the base Needle model over the four tools. Its proposal must name every target
as the request writes it, and it is only offered: a person at a terminal may
confirm it, and the reply carries the accepted form, which the checks read.

## Looking first

Before asking, kilix-needle checks each target on the machine. A refusal
anywhere in a request prevents the whole plan from running.

- For a service it checks the systemd unit, its canonical name and its aliases
  in the requested scope. It protects the login and desktop services, D-Bus,
  getty and user managers. It refuses to stop or disable remote access and
  networking. It also refuses to enable a static or masked unit.
- A program name is literal, even when it contains a dot or plus sign. For a
  long name, the runner checks the full executable name against the shortened
  Linux task name. Use a PID if the full name is unavailable. More than five
  matches require a PID. The caller, its ancestors, the terminal broker,
  the display manager and the desktop are protected, including by PID.
- Each requested install must appear by its own name in the apt simulation
  or already be installed. An install or upgrade may not remove anything.
  A removal that would take more than ten other packages with it is refused.
  Every removal, including a dependency, is checked for Essential or required
  status and against the list of packages that keep the system usable. That
  list includes the kernel, boot loader, networking, sudo and the desktop.

## Consent

A person types `y` once for the whole plan, which shows each command exactly.
`--yes` answers in advance for an agent, but only for start, restart, reload or
enable of a service, TERM or HUP to a PID, an install and a refresh. Stop,
disable, a forced kill, a program by name, a removal, an upgrade and every model
proposal wait for a person.

## Running

Fixed executables, argv only, no shell, a minimal environment, bounded time and
output. A system-scope change runs through `sudo`: with its own password prompt
for a person at a terminal, `sudo -n` otherwise, which works only where sudo
allows it. kilix-needle never reads or stores a password. Noninteractive apt
commands set `DEBIAN_FRONTEND=noninteractive` after sudo. Use `--agent --dry-run`
at a terminal to see the exact noninteractive command, including sudo.

Before each change the runner checks the service identity, the process owner
and start time, or the simulated package list again. It stops if they changed.
After a service command it verifies the requested active or enabled state.
A refresh reports a failure if a repository could not be fetched.

Steps run in order. A failure stops later steps and leaves any earlier changes
in place. For example, refreshing the package lists can change a proposed
upgrade. In that case, review the new upgrade plan separately. The request
history records the request, actions and outcomes without command output.

## Scoring

`evaluate.py SET --job admin --baseline` scores the checks on a set.
`evals/admin/dev.jsonl` and `test.jsonl` are authored fixtures, not evidence.
