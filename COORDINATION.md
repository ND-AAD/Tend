# Project coordination in Tend

A presentation references an illustration. The editor says the deck uses version 2. The illustrator has issued version 1. Which file needs changing, and how will you know the change happened?

Run the [example](README.md#follow-a-decision) to see the disagreement, preview a version change and check the later issue. The source of each statement, each explicit link and each comparison rule is available in the report. A missing link can remove a comparison without resolving the disagreement.

## Start with your own records

```sh
tend items
tend ask "Show disagreements" --json
tend report --property version --at 2026-11-05Z
tend report --participant person:alex@example.com
```

Without a project, Tend builds a temporary design from the current, confidently placed mail and GitHub statements. A participant filter uses recorded distribution. It cannot establish what someone read, and it does not grant access. Use these commands only as the owner authorized to see the whole record. GitHub events typically have no recorded distribution.

A named project tracks the specific Tend items you choose and can also hold independently issued records. Use IDs from `tend items`. For example, save this file as `track.json` if the PR exists in your ledger.

```json
{"track":["pr:nd-aad/attedra/7"], "labels":{"pr:nd-aad/attedra/7":"Ledger changes"}}
```

```sh
tend import --project rollout track.json
tend ask --project rollout "What state is Ledger changes?"
tend report --project rollout --item pr:nd-aad/attedra/7
tend dependencies --project rollout --item pr:nd-aad/attedra/7
```

Imports add tracked IDs and update labels. New statements synchronize when you open a project or read your morning list. A later merge or correction updates the corrected account and preserves the original exact records. A decision retains its original basis. Check earlier option addresses when an identity changes. Best readings and quarantined statements stay outside automatic project capture. Tend lists the affected omissions. It keeps personal expectations, eligibility, snoozes, withdrawals and evidence on the base projection.

## Add links and alternatives

Use a trusted local file like [launch.json](examples/launch.json). The optional `entries` array is admitted in file order as one transaction. Each entry has an offset-bearing `at` and a `record` with exactly `item`, `context`, `source`, `option` and `values`. Always include the option, including JSON null on base. For a proposed replacement, name the affected source on its option only. Only the ingester may issue base correspondence or GitHub evidence. Use distinct context IDs for separate issues. Repeating the same submission is safe. A conflicting reuse fails the entire import.

- Connect the project to each comparison subject. A membership edge controls where comparisons can meet. It carries no fact by itself.
- Link a subject to a dependency with a typed Item reference. An explicit `@carry` rule supplies the link property, mapping, direction and receiving scope. Tend never infers this rule from a mail thread.
- A self-issuance can supply `{"@distribution":[{"@ref":"item","id":"person:alex"}]}` as its entire value. Use the same source and context for its statements. The source and item of the issuance must coincide.
- Use the [§13 controls](vendor/attedra/Design_Options.md) for sets, parent options, sub-options, combinations, selection registration, connection changes, consideration and retirement. The native profile accepts resolved records. A null `values` removes the whole item for that source. Omitting a property inherits it. Only an explicit owner decision can direct a proposal.
- Input uses exact JSON decimals. Native events use integer Unix nanoseconds at the stated interval's start. Cutoffs include the whole named interval. Equal starts stay tied. Coarse overlapping intervals lose their interval uncertainty on this clock. Use precise issue times for decisions. Finer than nanosecond input is refused for coordination. Keep ticks as integers in downstream clients.

## Inspect evidence

```sh
tend report --project launch --method sql --property version
tend report --project launch --option sync
tend compare --project launch --preview sync
tend report --project launch --design directed
tend ask --project launch "Which approved changes remain outstanding?" --json
tend ask --project launch --guided "Which conflicts involve Pitch deck?" --json
tend history --project launch
tend dependencies --project launch --property version --at 2026-11-05Z
tend exact --project launch '{"@ref":"assertion","item":"art","context":"rev-4","source":"artist","option":"sync","property":"version"}'
```

For focused questions, `ask --guided` builds an index within the authorized frame at the selected cutoff. In Python, use `study.agent(guided=True)`. Personal commitment questions keep using the base session. Use a complete visible item ID or label for a lookup and a complete option for “Prepare”. Tend asks for clarification when it cannot resolve an explicit PR or issue ID or a name in these supported forms. Check `complete`, warnings and citations before acting on a result. The local planner recognizes a limited set of phrasings.

The queue evaluator is the default. The SQL evaluator independently traverses the compiled relations. Check completeness, ambiguities, missing evidence, changed support and lost routes. A clear result with no comparisons proves no agreement. The dependency index returns historical candidates matching any supplied key. Use a report for current applicability. Exact reads return the original recorded assertion. Historical periods reconstruct the corrected account.

| View | Question |
|---|---|
| Base | What has actually been issued? |
| Preview | What would this selection change? Supply all applicable parent options. |
| Option | What is this line showing, including its inherited and frozen contributions? |
| Directed | What would the active requirements change? |
| Governing | Which directives still need qualifying issues? Use the morning list or ask about outstanding decisions. |

## Keep review and action separate

```sh
tend ask --project launch --at 2026-11-05Z --inbox reviews.sqlite --request-key launch-v1 "Prepare Sync files"
```

Run this before directing the example. The SQLite inbox receipt identifies a draft. Reusing a request key with different content fails. A local question cannot send mail, publish, approve, withdraw or issue a revision.

`tend review` computes a separate decision digest over the owner, account revision, labels, effective instant, proposed changes and comparison. Review every field, including ones outside a conflict. `tend direct` rechecks that digest and records the decision in the local owner account. It sends nothing. An identical retry returns the existing decision. A later issue from the owing source can capture a field while other duties stay open. To withdraw one decision's support or explicitly release one unmet duty, use the same digest.

```sh
tend cancel --project launch DIGEST --at 2026-11-05T16:00:00Z
tend release-duty --project launch DIGEST 1 --at 2026-11-05T16:00:00Z
```

These are independent alternatives. Duty numbers start at 1 in the decision response. A shared duty appears once in the brief. Use `supporting_decisions` in the JSON to find the number for each directive. A connection duty names both endpoints and says whether to connect or disconnect them. Release is refused if several directives share the same requirement. Withdrawing one directive leaves other support intact.

### Local tools and authorized hosts

```python
from tend.app import App
from tend.config import Config

app = App(Config.load("config.toml"))
try:
    task = app.study("launch", "2026-11-05Z").agent()
    menu = task.menu()
    task.begin_turn()
    reply = task.call("report", {
        "frame": menu["frames"]["base"],
        "focus": menu["focus"]["property:version"],
        "cursor": None,
    })
    print(reply)
finally:
    app.close()
```

`task.tools()` describes report, inspect, gaps, compare, evidence, candidates and simulate. Keep the snapshot, handle scope, call budget and all pages together. Use a fresh task after a grant or account change. The local planner is bounded. A provider bridge can use `task.run_model` only with authorization for the data involved. No model bridge runs in the local question command.

A trusted host can use [the tested approval flow](tests/test_projects.py) with `projects.proposal_host`. Supply an authenticated principal, a live operation-specific authorization callback and fresh proposal identifiers. The host installs its application table in the ledger. On upgrade, rerun `host.install()` to add `approval_scope`. Review older pending packages under a new request key before issuing anything. Make a human approval or rejection and a later issuance in separate transactions. The grant is bound to the current project. Only a reviewed new proposal communication can be issued. An existing option recommendation cannot authorize this path. Protect the decision table and inbox independently.

## Audit and recover

```sh
tend audit
tend audit --project launch
tend export --project launch launch.tend-archive.json
tend reindex --project launch
```

Export creates a new owner-only file and prints its SHA-256 receipt. Store that receipt separately in a trusted location. Project exports include the native account and tracking metadata. Back up the owner database, application decisions, config, external artifacts and inbox separately. To rehearse recovery in a separate database with the matching owner and tracked evidence, run `tend restore launch.tend-archive.json TRUSTED_SHA256`. Restore refuses an existing project name. It rebuilds derived indexes and audits replay before commit. Reindexing alone cannot repair altered authoritative records.

## Recover a dev2 export

Try ordinary restore first in an unused destination with the same owner and matching tracked ledger evidence. If a verified 0.3.0.dev2 export fails replay, keep the original database, archive, separate trusted SHA-256 receipt and previous reader. In a recovery database where the project name is unused, run the following commands with the original receipt.

```sh
tend restore --from-dev2 launch.tend-archive.json TRUSTED_SHA256
tend audit --project launch
tend history --project launch
tend brief --json
tend export --project launch launch-upgraded.tend-archive.json
```

The optional conversion checks both the owner bundle and the embedded native checksum. It replays the admissions and allows two specific changes. A generated carry rule can receive the current format tag if its body matches replay. The latest conflict history can close an option period at the exact handover to the corresponding directed period. Other unexplained differences fail verification. The normal restore must still read back every table and pass a replay audit before commit.

The ledger records the original receipt, resulting native checksum and change counts under `restore_dev2`. Compare the duties, evidence and history with the original reader before switching. Save the new export and its own receipt separately. If conversion fails, keep using the original database with its matching reader while investigating.
