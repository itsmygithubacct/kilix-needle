PYTHON ?= python3

.PHONY: all test eval
# What the Kilix catalog runs after fetching a pinned checkout (submodules
# included). Nothing is compiled: this proves the checkout can run.
all:
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "kilix-needle needs Python 3.11 or newer")'
	@test -f third_party/kilix-content/src/kilix_content/__init__.py || \
		{ echo "third_party/kilix-content is missing: run git submodule update --init"; exit 1; }
	@test -f third_party/kilix-tui-utils/src/kilix_rollout/records.py || \
		{ echo "third_party/kilix-tui-utils is missing: run git submodule update --init"; exit 1; }
	@test -f third_party/kilix-transcript-clean/src/kilix_transcript_clean/__init__.py || \
		{ echo "third_party/kilix-transcript-clean is missing: run git submodule update --init"; exit 1; }
	@$(PYTHON) -B -c 'import needle_cli, mcp_server, tuning, workflows, desktop_cli, desktop_control, desktop_grammar, windows_cli, windows_grammar, desktop_windows, admin_cli, commands_ask, commands_models, commands_runtime, commands_needle3, compact_runner' && echo "kilix-needle: ready"

test:
	$(PYTHON) -B -m unittest discover -s tests -v

# Needs the installed engine (kilix-needle install); scores dev and test.
eval:
	$(PYTHON) -B evaluate.py evals/dev.jsonl
	$(PYTHON) -B evaluate.py evals/test.jsonl
