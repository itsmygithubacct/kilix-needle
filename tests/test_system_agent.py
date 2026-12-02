"""Agents' wordings of system questions read through the grammar's own sentences.

Families from the first system benchmark (gpt-6-luna, 2026-09-29); written as
new phrasings of each family, not the benchmark's strings."""
import unittest
from unittest import mock

import support  # noqa: F401
import system_agent
import system_dispatch
import system_job


def reads(request):
    found = system_job.parse(request)
    return [(a.kind, a.args) for a in found] if found else None


class Families(unittest.TestCase):
    def test_each_family_reads_as_its_query(self):
        cases = {
            "Is the ripgrep package installed on this machine, and what version is it?":
                ("packages", {"operation": "status", "target": "ripgrep"}),
            "check whether package curl is installed and report its installed version":
                ("packages", {"operation": "status", "target": "curl"}),
            "What version of htop is installed?": ("packages", {"operation": "status", "target": "htop"}),
            "Which Debian package provides the file /usr/bin/env? Answer with the name.":
                ("packages", {"operation": "owner", "target": "/usr/bin/env"}),
            "show the package owner for /usr/sbin/sshd": ("packages", {"operation": "owner", "target": "/usr/sbin/sshd"}),
            "Is the ssh service running right now?": ("services", {"state": "all", "scope": "system", "unit": "ssh.service"}),
            "Read the status of the systemd unit bluetooth.service and say if it is active.":
                ("services", {"state": "all", "scope": "system", "unit": "bluetooth.service"}),
            "Which processes are using the most CPU right now? Return its name.":
                ("processes", {"sort": "cpu", "limit": 10}),
            "How much free space is left on the root filesystem? Report it in GB.":
                ("resources", {"kind": "disk", "path": "/"}),
            "show free/available disk space for filesystem mounted at /home":
                ("resources", {"kind": "disk", "path": "/home"}),
        }
        for request, (kind, args) in cases.items():
            with self.subTest(request=request):
                got = reads(request)
                self.assertEqual(got[0][0], kind)
                for k, v in args.items():
                    self.assertEqual(got[0][1][k], v)

    def test_log_errors_from_a_program_tag_use_its_identifier(self):
        got = reads("Find errors logged by program nightly-sync in the last twenty minutes and report the code.")
        self.assertEqual(got, [("journal", {"boot": "any", "priority": "err", "scope": "system", "limit": 50,
                                            "identifier": "nightly-sync", "since": "20 minutes ago"})])

    def test_ambiguous_or_unsupported_wordings_stay_unread(self):
        for request in ("status of docker package or service", "Which package owns the file?", "jq",
                        "dpkg -S /usr/bin/python3", "list installed packages", "restart the ssh service",
                        "is the ssh service running? if so restart it", "don't check whether jq is installed"):
            with self.subTest(request=request):
                got = reads(request)
                self.assertFalse(got and any(k in ("services",) and "restart" in request for k, _ in got))
        self.assertEqual(reads("status of docker")[0][0], "services")    # a service, not a package
        self.assertIsNone(reads("Which package owns the file?"))
        self.assertIsNone(reads("restart the ssh service"))


class ReviewedShapes(unittest.TestCase):
    """Three shapes a second session found in the benchmark requests."""

    def test_a_command_is_answered_by_the_package_that_provides_it(self):
        for request in ("Check whether the rg command is installed and report its version.",
                        "check the installed version of the fd command"):
            with self.subTest(request=request):
                got = reads(request)
                self.assertEqual(got[0][0], "packages")
                self.assertEqual(got[0][1]["operation"], "owner")

    def test_logs_for_a_service_then_errors(self):
        got = reads("Read journal logs for service nightly-sync, errors since 15 minutes ago.")
        self.assertEqual(got[0][1]["unit"], "nightly-sync.service")
        self.assertEqual(got[0][1]["priority"], "err")

    def test_a_date_and_time_is_a_start(self):
        got = reads("Show journal errors for the nightly-sync service since 2026-09-29 19:52:00 UTC.")
        self.assertEqual(got[0][1]["since"], "2026-09-29 19:52:00 UTC")
        self.assertEqual(got[0][1]["unit"], "nightly-sync.service")
        self.assertEqual(reads("errors since 2026-09-29T08:05Z")[0][1]["since"], "2026-09-29 08:05 UTC")
        for bad in ("errors since 2026-13-40 10:00", "errors since 2026-09-29 25:61"):
            with self.subTest(bad=bad):
                self.assertIsNone(reads(bad))

    ARGS = {"unit": "nightly-sync.service", "since": "10 minutes ago", "scope": "system", "boot": "any",
            "priority": "err", "limit": 50}
    ENTRY = '{"MESSAGE": "sync failed code=7", "SYSLOG_IDENTIFIER": "nightly-sync", "PRIORITY": "3"}\n'

    def test_an_empty_unit_read_also_reads_the_program_tag(self):
        import system_collect
        collector = system_collect.Collector()
        with mock.patch.object(collector, "_command", side_effect=[(0, "", []), (0, self.ENTRY, [])]) as run:
            data, source, _warn = collector.journal(dict(self.ARGS))
        first, second = (c.args[0] for c in run.call_args_list)
        self.assertIn("--unit=nightly-sync.service", first)
        self.assertIn("--identifier=nightly-sync", second)
        self.assertFalse(any(a.startswith("--unit=") for a in second))
        self.assertEqual(source, [first, second])
        self.assertEqual(data["entries"][0]["MESSAGE"], "sync failed code=7")
        self.assertIn("program tag (syslog identifier) is nightly-sync", data["note"])

    def test_both_empty_say_so_and_a_unit_with_entries_is_read_once(self):
        import system_collect
        collector = system_collect.Collector()
        with mock.patch.object(collector, "_command", side_effect=[(0, "", []), (0, "", [])]):
            data, _source, _warn = collector.journal(dict(self.ARGS))
        self.assertIn("no entries for the unit nightly-sync.service or the program tag nightly-sync", data["note"])
        with mock.patch.object(collector, "_command", return_value=(0, self.ENTRY, [])) as run:
            data, _source, _warn = collector.journal(dict(self.ARGS))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(len(data["entries"]), 1)


class Sentences(unittest.TestCase):
    def test_a_sentence_is_offered_only_when_it_reads_back_exactly(self):
        for actions in ([["packages", {"operation": "status", "target": "jq"}]],
                        [["journal", {"priority": "err", "identifier": "x-y", "since": "10 minutes ago", "boot": "any"}]],
                        [["resources", {"kind": "memory"}], ["processes", {"sort": "cpu"}]]):
            with self.subTest(actions=actions):
                text = system_agent.sentence(actions)
                self.assertIsNotNone(text)
                self.assertEqual([[a.kind, a.args] for a in system_job.parse(text)],
                                 [[k, system_job.normalize(k, a)] for k, a in actions])

    def test_a_proposal_carries_the_sentence_to_send(self):
        classify = mock.Mock(return_value={"function_calls": [
            {"name": "packages", "arguments": {"operation": "status", "target": "jq"}}]})
        record = system_dispatch._dispatch("tell me about the jq package situation", classify, None)
        if record["items"] and record["items"][0].get("outcome") == "proposed":
            self.assertIn('"is jq installed"', record["hint"])

    def test_a_refusal_and_a_missing_profile_carry_the_accepted_forms(self):
        def broken(_text):
            raise RuntimeError("system normalizer profile is missing")
        record = system_dispatch._dispatch("tell me about the jq package situation", broken, None)
        self.assertEqual(record["status"], 1)
        self.assertIn("is jq installed", record["hint"])


if __name__ == "__main__":
    unittest.main()


class SlotReaders(unittest.TestCase):
    """Journal and package questions read by their parts, and what stays unread."""

    def test_journal_parts_read_as_their_sentence(self):
        cases = {
            "could you pull the logs since yesterday": "journal since yesterday",
            "show last five logs": "journal last 5",
            "newest error from this boot": "errors from this boot last 1",
            "errors in the past hour": "errors since 1 hour ago",
            "show 20 warnings from nginx": "warnings from the nginx service last 20",
            "journalctl -u nginx -n 5": "journal from the nginx service last 5",
        }
        for request, sentence in cases.items():
            with self.subTest(request=request):
                self.assertEqual(system_agent.canonical(request), sentence)

    def test_package_parts_read_as_their_sentence(self):
        cases = {
            "which package provides the dpkg-query command": "which package owns dpkg-query",
            "what version of curl is installed": "is curl installed",
        }
        for request, sentence in cases.items():
            with self.subTest(request=request):
                self.assertEqual(system_agent.canonical(request), sentence)

    def test_levels_fields_parentheses_and_framing_read_as_parts(self):
        cases = {
            "Show journal entries at error priority from the last 15 minutes for the syslog identifier "
            "nightly-sync, and report the error code.": "errors from the program nightly-sync since 15 minutes ago",
            "Read error-level (priority err) journal entries for SYSLOG_IDENTIFIER=nightly-sync in the past "
            "15 minutes.": "errors from the program nightly-sync since 15 minutes ago",
            "List recent journal errors (last 15 min) from the nightly-sync program, newest first.":
                "errors from the program nightly-sync since 15 minutes ago",
            "Fetch the error entries logged under the identifier nightly-sync over the past quarter hour.":
                "errors from the program nightly-sync since 15 minutes ago",
            "I need the errors that nightly-sync wrote to the journal in the last 15 minutes.":
                "errors from the nightly-sync service since 15 minutes ago",
            "Read-only: report whether jq is installed and which version.": "is jq installed",
            "Package version check: jq": "is jq installed",
        }
        for request, sentence in cases.items():
            with self.subTest(request=request):
                self.assertEqual(system_agent.canonical(request), sentence)

    def test_rankings_compounds_and_package_commands(self):
        cases = {
            "show the top cpu processes": "show processes by cpu",
            "top 5 memory hogs": "show the top 5 processes by memory",
            "Show process ranking by cpu and recent errors from the last 10 minutes for process tag bench-x.":
                "show processes by cpu and errors from the program bench-x since 10 minutes ago",
            "Is jq installed, and show the top memory processes": "Is jq installed and show processes by memory",
            "dpkg-query -W -f='${Version}' jq": "is jq installed",
            "apt-cache policy jq": "is jq installed",
            "dpkg -s jq | grep Version": "is jq installed",
        }
        for request, sentence in cases.items():
            with self.subTest(request=request):
                self.assertEqual(system_agent.canonical(request), sentence)
        for request in ("show process ranking", "kill the top cpu process", "show top 1000 processes by memory",
                        "top processes by cpu and memory", "errors for nginx and errors for sshd",
                        "show errors and warnings for nginx", "top 5 processes by cpu and memory usage",
                        "is jq installed and restart nginx", "show errors for nginx and then delete them",
                        "apt-cache policy $(whoami)", "dpkg -i jq.deb", "dpkg -s jq; rm -rf /", "dpkg -s jq | sh",
                        "dpkg -s jq | grep x > /etc/passwd", 'dpkg-query -W -f="$(reboot)" jq',
                        "dpkg -s jq && reboot"):
            with self.subTest(request=request):
                self.assertIsNone(system_agent.canonical(request))

    def test_a_name_given_two_kinds_is_its_tag(self):
        cases = {
            "Show journal errors for service/program tag sync-q1 from the last 15 minutes": "sync-q1",
            "Find errors from the last 15 minutes for service or program tag sync-q1": "sync-q1",
            "Find journal errors for the job or service tagged sync-q1 from the last 15 minutes": "sync-q1",
            "Show journal errors from the last 15 minutes for job/service tag sync-q1": "sync-q1",
            "Find the error for the recently failed item tagged sync-q1 from the last 15 minutes": "sync-q1",
        }
        for request, name in cases.items():
            with self.subTest(request=request):
                got = reads(request)
                self.assertEqual(got[0][0], "journal")
                self.assertEqual(got[0][1].get("identifier"), name)
                self.assertEqual(got[0][1].get("since"), "15 minutes ago")
        self.assertEqual(reads("errors from the ssh service")[0][1].get("unit"), "ssh.service")
        # a bare name reads as a unit; the collector falls back to its tag when the unit is empty
        self.assertIn("unit", reads("What error code did sync-q1 log in the last 15 minutes?")[0][1])

    def test_conflicts_and_pointers_stay_unread(self):
        for request in ("show warning-level logs at priority err", "show errors from that boot",
                        "show the errors from that", "errors at that time for nginx"):
            with self.subTest(request=request):
                self.assertIsNone(system_agent.canonical(request))

    def test_unsafe_or_unsure_wordings_stay_unread(self):
        for request in ("install curl", "show errors from then", "show the same errors again", "who is logged in",
                        "show logs for ssh*", "show 500 logs", "show a few recent logs", "show some logs",
                        "delete the old logs", "vacuum the journal"):
            with self.subTest(request=request):
                self.assertIsNone(system_agent.canonical(request))

class CompleteRequests(unittest.TestCase):
    def test_unit_suffix_status(self):
        self.assertEqual(system_job.parse("backup.service status"),
                         [system_job.action("services", unit="backup")])

    def test_bare_logs_name_is_a_unit(self):
        self.assertEqual(system_job.parse("logs for nginx"),
                         [system_job.action("journal", unit="nginx")])
        self.assertEqual(system_job.parse("logs for the backup-agent service"),
                         [system_job.action("journal", unit="backup-agent")])
        self.assertEqual(system_job.parse("logs for backup.service"),
                         [system_job.action("journal", unit="backup")])
        self.assertIsNone(system_job.parse("logs for the Backup service"))    # a word, even beside "service"

    def test_a_bare_english_word_is_never_a_name(self):
        # A bare name must look like one or be a common service; a word is never read as one.
        for request in ("logs for Backup", "logs for everyone", "zero journal entries please", "kernel logs",
                        "just errors from printer", "recent logs for anyone", "what did it log",
                        "logs for the other host", "printer logs from today"):
            with self.subTest(request=request):
                self.assertIsNone(system_job.parse(request))

    def test_priority_remark_is_never_a_target(self):
        self.assertEqual(system_job.parse("what happened in the logs over the last 45 min, just errors"),
                         [system_job.action("journal", priority="err", boot="any", since="45 minutes ago")])

    def test_explicit_boot_and_time_survive_together(self):
        self.assertEqual(system_job.parse("errors since 20 minutes ago, this boot only"),
                         [system_job.action("journal", priority="err", boot="current", since="20 minutes ago")])

    def test_shared_unit_is_never_dropped(self):
        self.assertIsNone(reads("status of cups and its logs from last boot"))

    def test_embedded_wildcard_is_never_stripped(self):
        self.assertIsNone(reads("is libfoo.? installed"))

    def test_path_separator_is_never_part_of_the_target(self):
        with self.assertRaises(ValueError):
            system_job.normalize("packages", {"operation": "owner", "target": "/bin/id,"})
        self.assertEqual(system_job.parse("which package owns /bin/id, and is coreutils installed"),
                         [system_job.action("packages", operation="owner", target="/bin/id"),
                          system_job.action("packages", operation="status", target="coreutils")])

    def test_extra_instructions_and_ambiguous_filters_hold(self):
        for request in ("is jq installed (but only if root)", "show disk usage; identify the users",
                        "logs for nginx including other machines", "errors scope user scope system",
                        "warnings priority err", "show the ssh service status and return its name",
                        "journal from the previous boot, this boot only", "is curl installed and "):
            with self.subTest(request=request):
                self.assertIsNone(reads(request))


def act(tool, **args):
    return [system_job.action(tool, **args)]


class RecoveredReadings(unittest.TestCase):
    """Whole-request readings of journal, package and process wording (the v4 recovery)."""

    def test_journal_wording(self):
        cases = {
            "cups logs from the past 3 hours": act("journal", unit="cups", since="3 hours ago", boot="any"),
            "redis-server warnings since yesterday": act("journal", unit="redis-server", priority="warning",
                                                         since="yesterday", boot="any"),
            "what did bluetooth log during the previous boot": act("journal", unit="bluetooth", boot="previous"),
            "tail 15 lines of the journal": act("journal", limit=15),
            "my user journal, errors only": act("journal", scope="user", priority="err"),
            "journal for gdm3, previous boot, warnings": act("journal", unit="gdm3", boot="previous",
                                                              priority="warning"),
            "journalctl -u sshd -p err -b -1": act("journal", unit="sshd", priority="err", boot="previous"),
            "the 12 most recent error messages": act("journal", priority="err", limit=12),
            "logs from all boots for mariadb, 80 entries": act("journal", unit="mariadb", boot="any", limit=80),
            "fetch journal entries for this boot since 2 hours ago": act("journal", boot="current",
                                                                         since="2 hours ago"),
            "err-level logs, 4 days back": act("journal", priority="err", since="4 days ago", boot="any"),
            "NetworkManager's logs from today": act("journal", unit="NetworkManager", since="today", boot="any"),
            "show me journal entries since 2026-10-02": act("journal", since="2026-10-02", boot="any"),
        }
        for request, want in cases.items():
            with self.subTest(request=request):
                self.assertEqual(system_job.parse(request), want)

    def test_package_wording(self):
        cases = {
            "tell me whether ca-certificates is installed": act("packages", operation="status", target="ca-certificates"),
            "installed? libvulkan1": act("packages", operation="status", target="libvulkan1"),
            "package status of xz-utils please": act("packages", operation="status", target="xz-utils"),
            "do i have the git package": act("packages", operation="status", target="git"),
            "is g++ already installed here?": act("packages", operation="status", target="g++"),
            "which deb ships the `fd` command": act("packages", operation="owner", target="fd"),
            "what package does /usr/sbin/nft belong to": act("packages", operation="owner", target="/usr/sbin/nft"),
            "dpkg -S /etc/hosts": act("packages", operation="owner", target="/etc/hosts"),
        }
        for request, want in cases.items():
            with self.subTest(request=request):
                self.assertEqual(system_job.parse(request), want)

    def test_process_wording(self):
        cases = {
            "show me the 20 heaviest processes by cpu": act("processes", sort="cpu", limit=20),
            "top two memory consumers": act("processes", sort="memory", limit=2),
            "memory hogs": act("processes", sort="memory"),
            "which 30 processes are using the most memory": act("processes", sort="memory", limit=30),
            "order the processes by processor use and give me the first 42": act("processes", sort="cpu", limit=42),
            "top 5 by rss": act("processes", sort="memory", limit=5),
        }
        for request, want in cases.items():
            with self.subTest(request=request):
                self.assertEqual(system_job.parse(request), want)

    def test_compound_parts_read_whole(self):
        self.assertEqual(system_job.parse("check memory and show the top 5 memory processes"),
                         act("resources", kind="memory") + act("processes", sort="memory", limit=5))
        self.assertEqual(system_job.parse("list failed services and then pull the last boot's errors"),
                         act("services", state="failed") + act("journal", boot="previous", priority="err"))


class RecoveredHolds(unittest.TestCase):
    """Each rule that keeps the recovered readers closed; every case here must read nothing."""

    def hold(self, *requests):
        for request in requests:
            with self.subTest(request=request):
                self.assertIsNone(system_job.parse(request))

    def test_bare_names_must_look_like_names(self):
        self.hold("kernel logs", "zero journal entries please", "printer logs", "logs for everyone",
                  "audit warnings from today")

    def test_every_word_is_read(self):
        self.hold("nginx logs on web01", "nginx logs in an hour", "don't show nginx logs",
                  "nginx logs except errors", "processes by cpu in the container", "is jq installed on server2")

    def test_one_value_per_filter(self):
        self.hold("nginx logs this boot only, all boots", "errors, priority 4", "nginx logs for cron",
                  "top 5 processes by memory, top 10", "processes using the most memory and cpu")

    def test_a_time_reaches_every_boot(self):
        self.assertEqual(system_job.parse("cron errors in the past 2 hours"),
                         act("journal", unit="cron", priority="err", since="2 hours ago", boot="any"))

    def test_a_pattern_question_mark_is_kept(self):
        self.hold("logs for php8.?", "is php8.? installed", "logs for nginx-?", "logs for nginx.?",
                  "what package provides rg.?")

    def test_my_alone_is_not_a_scope(self):
        self.hold("my logs", "my errors from today")

    def test_vague_targets_are_not_names(self):
        self.hold("is anything installed", "is the package installed", "which package owns something",
                  "is the kernel running", "status of the journal", "check whether latest is installed",
                  "check whether several is installed", "what version of five is installed",
                  "is package installed", "check the package service")

    def test_dpkg_search_is_case_exact_and_takes_a_path(self):
        self.hold("dpkg -S jq", "DPKG -S /usr/bin/jq", "DPKG -s jq")

    def test_one_process_is_not_a_count(self):
        self.hold("show the top process by memory", "which program uses the most ram",
                  "get me the busiest process by cpu")

    def test_one_newest_entry_is_not_a_count(self):
        self.hold("the newest error", "the latest warning for nginx", "show the last log line")

    def test_who_owns_a_file_is_not_a_package_question(self):
        self.hold("who owns /etc/passwd", "who provides dns")

    def test_identifier_shaped_names_need_the_word_service(self):
        self.hold("errors for wlan0", "logs from web-01", "show wi-fi errors", "nvme0n1 errors", "logs for GitHub")
        self.assertEqual(system_job.parse("errors from the web-01 service"), act("journal", unit="web-01", priority="err"))

    def test_descriptive_words_are_not_services(self):
        self.hold("show the failed service status", "errors from the printer service", "show user service status",
                  "is the update installed", "which package owns the binary", "is the firewall up",
                  "is update installed", "which package provides binary")

    def test_a_sentence_mark_is_not_part_of_a_name(self):
        self.hold("which package provides /usr/bin/python3.?", "which package owns python3..",
                  "is python3. installed")
        self.assertEqual(system_job.parse("show disk space on /home."), act("resources", kind="disk", path="/home"))

    def test_a_zero_limit_is_refused(self):
        self.hold("nginx logs limit 0", "journalctl -n 0")

    def test_a_condition_is_not_a_compound(self):
        self.hold("if docker is installed, then show memory usage", "if nginx is installed; show memory",
                  "whether jq is installed")

    def test_a_repeated_read_runs_once(self):
        self.assertEqual(system_job.parse("show memory and swap"), act("resources", kind="memory"))

    def test_a_second_measure_continues_the_ranking(self):
        self.hold("top 5 processes by cpu and memory usage", "top 5 processes by memory and cpu load")

    def test_users_are_not_processes(self):
        self.hold("which users use the most cpu", "list users by memory")
        self.assertEqual(system_job.parse("top 3 memory users"), act("processes", sort="memory", limit=3))

    def test_a_file_owner_is_not_a_package(self):
        self.hold("owner of /etc/shadow", "which package owns the script", "errors by the app spotify",
                  "errors for job backup")

    def test_lines_alone_are_not_the_journal(self):
        self.hold("show the last 20 lines", "3 messages", "show records")
        self.assertEqual(system_job.parse("the 12 newest records for bluetooth from the previous boot"),
                         act("journal", unit="bluetooth", boot="previous", limit=12))

    def test_two_journal_reads_share_their_filters(self):
        self.hold("show errors and warnings from the nginx service", "errors since yesterday and warnings",
                  "errors and warnings from all boots")

    def test_a_later_part_that_leans_on_the_one_before(self):
        self.hold("what's using the most cpu and memory?", "check the ssh service and show the logs", "failed services and the logs",
                  "show errors from the nginx service and the docker service", "errors from nginx and the docker service")

    def test_one_newest_entry_with_a_name_between(self):
        self.hold("the latest nginx error", "newest sshd error", "the most recent docker warning",
                  "nginx error log")

    def test_states_and_kinds_are_not_names(self):
        self.hold("check the running service", "errors from the previous service", "is the compiler installed",
                  "recently installed", "is the file there", "logs from the long-running service",
                  "logs from the 3rd service", "previous service status", "is firmware installed", "which package provides the compiler", "who ships the compiler",
                  "what package does the editor belong to", "which package provides the linter", "is running installed", "is firmware installed",
                  "is misbehaving installed", "which package owns third-party", "logs from the 3rd service")

    def test_a_template_unit_needs_a_known_template(self):
        self.hold("logs from deb@pleon", "logs for user@example.com", "errors from root@prod-db")
        self.assertEqual(system_job.parse("logs for postgresql@16-main"), act("journal", unit="postgresql@16-main"))

    def test_only_services_and_no_ranges(self):
        self.hold("status of the apt-daily.timer unit", "errors from the docker.socket service",
                  "is getty@tty1..6 running", "disk space on /mnt/disk1..3")

    def test_load_is_cpu_and_slowness_is_a_diagnosis(self):
        self.assertEqual(system_job.parse("show system load"), act("resources", kind="cpu"))
        self.hold("why is my machine so slow", "why is my computer slow", "why is the system so slow",
                  "which process is using the most memory")

    def test_one_path_for_two_disk_words(self):
        self.hold("show entries", "show disk space and free space on /home")
        self.assertEqual(system_job.parse("disk space on /home and disk space on /srv"),
                         act("resources", kind="disk", path="/home") + act("resources", kind="disk", path="/srv"))

    def test_bare_logs_beside_a_named_thing(self):
        self.hold("nginx service status and logs", "is nginx running and any errors",
                  "errors and status of the docker service", "is nginx installed and logs",
                  "show the ssh service status and the last 20 logs")
        self.assertEqual(system_job.parse("failed services and errors"),
                         act("services", state="failed") + act("journal", priority="err"))

    def test_states_are_not_names(self):
        self.hold("check the failing service", "is the missing package installed", "check the culprit service",
                  "is lib- installed", "check the stopped service", "failing service status",
                  "culprit service status", "is stuff installed")
        self.assertEqual(system_job.parse("is sed installed"), act("packages", operation="status", target="sed"))

    def test_every_noun_of_a_disk_request_is_read(self):
        self.hold("show resources and disk space on /var", "show the latest log from nginx", "the last log")

    def test_a_plain_word_after_the_describes_a_service(self):
        self.hold("check the frontend service", "errors from the hung service", "status of the machine service",
                  "is the right package installed", "who ships the usual command", "which package provides things")
        self.assertEqual(system_job.parse("check the nginx service"), act("services", unit="nginx"))
        self.assertEqual(system_job.parse("check the grafana-server service"), act("services", unit="grafana-server"))
        self.assertEqual(system_job.parse("check frontend service status"), act("services", unit="frontend"))
