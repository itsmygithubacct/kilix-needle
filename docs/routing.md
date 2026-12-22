# Routing

Reference for [kilix-needle](../README.md).

## Routing: one entry point

For a person, Ask and the no-verb CLI first try the
[shared commands](ask-commands.md). They cover checked launches, opening
PDFs, waiting and messaging. A failure to verify a host or target stops
that command. Other requests use the jobs below. The MCP pair
`kilix_ask_plan` / `kilix_ask_act` retains its separate plan and act contract.
Routed history entries include a `route` block.

Complete pane and tab inventory requests such as `show tabs` or
`show pane 40 details` go to the Kilix snapshot reader. A list of
sessions, windows and panes names the tmux job, which requires the user
to supply a socket. An unqualified `list sessions` offers both the PTY
and tmux commands.

1. **Exact claims.** If exactly one job's grammar reads the whole request, it goes
   there, unless the classifier is sure of a different job. An apps reading that
   leaves another job's clause unread ("split right and open solitaire") is no claim.
2. **The router.** `router.py` is a local linear classifier: word and
   character n-grams, TF-IDF, and multinomial logistic regression. It is about
   2 MB of JSON and takes about 0.2 ms per request; with the grammar claims, a
   route takes about 1.5 ms (p95 under 5 ms). It reads only the request text.
   At probability 0.57 or above, the top job takes the request.
3. **Two jobs.** When no grammar reads the whole request and different clauses
   are each read by a different job, nothing runs, however sure the classifier
   is: the job it chose would act on its own clause and drop the other. The
   answer asks for one request per job. Clauses split at sentence ends,
   semicolons, dashes, line breaks, commas, "and" and "then" (full-width
   punctuation too, and a list's bullets are dropped), never inside quotes or
   in an agent's task after ": ". A clause's reading counts as it would at
   stage 0: not when the classifier is sure that clause is another job's. An
   apps reading that takes another job's clause as a button's name ("hide the
   clock then split right") is no claim either.
4. **Unsure.** Otherwise, below the threshold, the candidate jobs' plans run, and
   plans change nothing. If exactly one plan admits the request, its plan is
   shown, but an unsure route never acts. Otherwise the answer names the
   candidates, with one accepted phrasing each.

The Debian package uses the exact grammars and asks for clarification when
they cannot identify a job. A source checkout also uses the classifier.
An unavailable or altered classifier in a checkout, or a fault in a grammar,
stops routing. The explicit pane-log search syntax goes directly to its handoff.

`ask` runs only these jobs: panes, apps, agents, files and system. It names but
never runs the others:
- **tmux** needs a socket;
- **logs** takes structured arguments;
- **pty** and **desktop** have opt-in MCP tools. Inside WSL a desktop request
  names the **windows** job instead.
A routed request is never granted access that a job's own entry point would not give.

When the router is unsure, a person sees a plan or a clarification even
with `--yes`. The no-verb `--agent` interface keeps its compatibility
fallback to panes when that job alone admits a request. To name the job
yourself, use `kilix-needle panes "<request>"` or `kilix-needle ask --job JOB`.

```sh
kilix-needle ask --explain "show me htop so I can check the cpu"   # ranking and features
kilix-needle ask --interactive "close the logs pane"   # route, plan, then "Do it? [y/N]"
```

`--interactive` is what `kilix ask` runs. A single fully checked action
can run immediately under the [human consent rules](../README.md#what-runs-without-a-question).
For other admitted plans it shows what would happen and waits for a yes.
An unsure route never offers to act. Set `KILIX_ASK_CONFIRM=always` to
review each plan. A changed target or effect invalidates the review.

Use `--plan`, `--preview` or `--dry-run` to inspect a request. In the launcher,
`preview: close tab 2`, `plan: open calculator` and `split right, preview only`
stay in plan mode even with advance consent. A job label can precede the
directive. A scoped file preview such as `preview "notes.txt" in here` is a file
read. Quote literal tasks and messages when they end in a plan directive.

**Provenance.** The router's weights are checked in under `router-model/`, with
a training-data manifest: every source file's digest and row count, all of them
our own eval sets and agent-written rows. `router_train.py` retrains them
deterministically, and the test suite checks the retrained weights against the
checked-in ones. Current gate sets are never read. See `router-model/README.md`.
