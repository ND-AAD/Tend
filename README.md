# Tend 0.3.2.dev1

**Based on [Attedra 0.3.2.dev1](vendor/attedra/PINNED)** · [Snapshot checksums](vendor/attedra/SHA256SUMS)

Tend turns mail and GitHub activity into a morning list with evidence. A request stays open until a qualifying reply, a withdrawal or a correction changes its standing. You can also trace a disagreement across related records, compare alternatives and follow a decision through to the issue that satisfies it.

Tend’s version follows the bundled Attedra reference. This development build includes the guided query changes from 14 December 2026. The [specification](vendor/attedra/Attedra_Specification.md) and [design options](vendor/attedra/Design_Options.md) remain at 0.2.0. Project coordination is experimental.

## Run locally

Use Python 3.12, uv and PostgreSQL. The native project schema needs PostgreSQL 15 or newer. Use a dedicated owner database. Before opening an existing database, read [Upgrading](#upgrading).

```sh
uv venv --python 3.12 .venv
uv pip install -p .venv -e vendor/attedra -e '.[test]'
source .venv/bin/activate
cp config.example.toml config.toml
```

Set your owner ID, identifiers, setup instant and database URL in the local config. Use a role with schema creation privileges. Both installations above are editable so the reference can find its SQL files.

```sh
tend init
tend github pull_request payload.json
tend brief
tend brief 2026-11-12Z --json
tend ask "What am I waiting on?"
tend ask "Show disagreements" --json
tend report --property status
tend items
```

The exact question planner recognizes “What remains?”, “What do I owe?”, “What is overdue?” and “What am I waiting on?”. Use `tend brief --json` for claim IDs and exact citations. Pass one citation as a quoted JSON object to `tend exact`. Use `tend snooze CLAIM UNTIL` or `tend withdraw CLAIM` for an owner act. All input times need an explicit UTC offset or Z.

The local commands above need no model credentials. Mail, garden and nightly use the configured Anthropic models and require `ANTHROPIC_API_KEY`. Only use them with correspondence you are authorized to submit. A mail file supplies `id`, `thread_id`, `from`, `to`, `cc`, `sent_at`, `body` and `url`. Tend retains evidence quotes, identifiers and extraction records. It discards the full mail body. GitHub event payloads remain in the ledger for replay.

```sh
tend mail message.json
tend nightly
tend brief
```

## Follow a decision

Try the [pitch deck example](examples/launch.json) in an empty test database. The editor's deck references artwork at a different version. Attedra traces both positions to the deck, including the attachment link and the rule that makes the versions comparable.

```sh
tend import --project launch examples/launch.json
tend ask --project launch "What depends on Artwork?"
tend ask --project launch --guided "Which conflicts involve Pitch deck?" --json
tend ask --project launch "Which conflicts disappear under Sync files?"
tend compare --project launch --preview sync
tend review --project launch sync --at 2026-11-05T10:00:00Z
```

Inspect the whole proposal. Only to record your own decision in the example, substitute the review's digest for DIGEST.

```sh
tend direct --project launch sync DIGEST --at 2026-11-05T10:00:00Z
tend brief 2026-11-05Z
tend report --project launch --design directed
tend import --project launch examples/revision.json
tend ask --project launch "What has been captured?"
tend audit --project launch
```

On November 5 the directed design agrees, the base evidence still differs and the artist owes a revision. The [November 6 issue](examples/revision.json) captures the change. The earlier list remains reproducible. [Project coordination](COORDINATION.md) covers real mail and GitHub tracking, the seven local tools, participant perspectives, human review, history, dependencies and recovery.

## What changed since Tend’s 0.1.0 integration

The earlier Tend checkout pinned Attedra at `74b3fea`. Its three-part assertion addresses are still valid inside the personal store. They cannot distinguish alternate versions of the same statement. The [Attedra changelog](vendor/attedra/CHANGELOG.md) and [Tend’s integration contract](SPEC.md#13-coordination-profile) explain the two storage formats.

| Attedra change | What it means in Tend | Where to check |
|---|---|---|
| 0.2.0 adds the option coordinate and qualifies references | A personal citation explicitly names the base design. A project citation can point to a proposed version. Tend rejects ambiguous conversions. | [Citation tests](tests/test_wire.py) |
| 0.2.0 tightens instant validation and corrects mixed withdrawal and fulfillment | A legacy ledger gets a transition check before use. A stale projection is replaced atomically, with the original retained. | [Upgrade tests](tests/test_upgrade.py) and [input tests](tests/test_current_inputs.py) |
| 0.2.0 distinguishes proposals, decisions and issued changes | Previewing a proposal leaves the morning list alone. An owner decision adds duties. A qualifying issue can close just one field. | [Project tests](tests/test_projects.py) |
| 0.3.0.dev1 adds native persistence, chained comparisons and local tools | A named project can follow a discrepancy across linked records, show the proof and hand a draft to a reviewer. | [Command walkthrough](tests/test_coordination_cli.py) |
| 0.3.0.dev2 adds indexed dependencies and replay checkpoints | Inspect historical candidates, rebuild indexes and audit the result. A restored account rebuilds its derived data from the archive. | [Recovery and maintenance](COORDINATION.md#audit-and-recover) |
| 0.3.1 tightens reference validation and approval scope | Tend checks the exact property and support behind each personal citation. Unknown or ambiguous addresses cannot silently resolve to a different record. | [Reference tests](tests/test_wire.py) |
| 0.3.2.dev1 unifies shared work and updates conflict history | A shared duty appears once with all its supporting decisions. Try optional guided queries and check history when moving an old project. | [Shared duties](tests/test_shared_work.py) and [recovery tests](tests/test_native_upgrade.py) |

## Upgrading

1. Stop older Tend processes. Preserve the database, config, matching checkout and old environment. With the old reader, export each project and keep its trusted receipt separately. Rehearse the upgrade on a database copy with one owner.
2. Install the pinned dependencies above. Run `tend init`. An unstamped personal projection or one stamped `attedra-base/0.2.0` gets an ID check and transition audit. Resolve IDs containing `|`, `#`, `^support:` or `->` with the old reader before upgrading. A clean projection is reused. A difference triggers atomic replay into a fresh schema with the old schema retained. An unverifiable upgrade stops startup.
3. Run `tend audit`, then `tend projects` and `tend audit --project NAME` for each project. First access to an unstamped project rebuilds its indexes and verifies replay before new evidence can synchronize. If a project fails, preserve the original and follow [recovery for dev2 exports](COORDINATION.md#recover-a-dev2-export). A personal rebuild leaves project accounts intact.
4. Compare `tend brief --json`, outstanding duties and project history with your originals. If you host proposal approvals, rerun `host.install()` and review pending older approvals again under fresh request keys. For rollback, use the backup with its original reader in a separate database and preserve newer records for reconciliation.

## Verification and limits

```sh
(cd vendor/attedra && shasum -a 256 -c SHA256SUMS)
TEND_TEST_DSN=postgresql://ROLE:PASSWORD@127.0.0.1:5432/test_admin python -m pytest -q
```

Use a disposable PostgreSQL server and a test role with CREATE DATABASE. The suite creates a separate database per test. The default crash checks interrupt real processes at sampled SQL statements. `TEND_SWEEP=all` checks every statement. The tests use scripted model responses. Live provider compatibility and extraction quality on real mail remain unverified.

Nightly review and the gardener hold the ledger lock during model calls. Retry a `Busy` command. Project reads can replay a whole account and broad changes can be expensive. Keep each project limited to its actual dependencies.

[Implementation contract](SPEC.md) · [Apache 2.0](LICENSE) · [Notices](NOTICE)
