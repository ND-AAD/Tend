# Tend implementation contract

Updated 14 December 2026. Rule numbers refer to [Attedra 0.2.0](vendor/attedra/Attedra_Specification.md) and [design options](vendor/attedra/Design_Options.md). The [pinned reference](vendor/attedra/PINNED) is a local 0.3.2.dev1 build with guided queries. Its native storage, maintenance, chained comparisons and assistant are development profiles. Section 13 below defines how Tend uses them.

## 1. Scope

In scope:

1. A ledger (application tables) that is the source of truth for everything Tend extracted, and a projection into an Attedra store built from it.
2. Deterministic GitHub ingestion: pull request and issue events.
3. Mail ingestion through a frontier-model extractor, a deterministic audit, and entropy-based resolution confidence.
4. A morning list built from the `what_remains` read, with every line grounded in exact references.
5. Self-correction: rewrite of claims, merge of Items, rebuild of the projection.
6. The identity gardener's detection pass and merge application.
7. Your acts: snooze (ignore) and withdraw.
8. Local statement queries, opt-in native projects, typed links, option previews, owner decisions, issued capture, audit and recovery.

Slack, calendar, automatic detection of legacy conflict stories, remote hosting and sending messages are outside this contract.

## 2. Personal projection and application policies

| ID | Deviation | Where implemented |
|---|---|---|
| D1 | Tend rewrites its own extraction through the ledger and a rebuild; no correction record remains in the store | `ledger.py` (`supersede_claim`, `drop_claim`), `projector.py` (`rebuild`) |
| D2 | Items are merged through the identity map at rebuild, and a wrong merge is undone the same way | `ledger.py` (`merge_items`, `unmerge`), `projector.py` |
| D3 | Your acts survive a rebuild by meaning (target keys), not by Assertion reference; an act whose target no longer exists is dropped and logged | `projector.py` (`project_owner_act`), `app.py` (`owner_act`) |
| D4 | Tend does not delegate actions on personal requests. Project decisions require explicit owner review. | `app.py`, `projects.py` |
| D5 | The source of a message's statements is its producer's correspondence stream. A GitHub repository's event log is one source with many producers (the self-description's `@producer` is each event's actor) | `ingest_mail.py` (`record`), `projector.py` (`project_message`) |
| D6 | A rebuild erases what was known when. Each projection shows the ledger's current reading of every message as if it had been read that way from the start; the history of readings lives only in `revisions` | `projector.py` (`rebuild`), `ledger.py` (`revisions`) |
| D7 | The store is a filtered record. A proposal the audit refuses never reaches it, so if a sender revises a value and the revision is refused, the earlier position stays in force (5.2.1). A record a rebuild sets aside (quarantine, §8.2) is missing from the store until released. The list names both, so the filter is never silent | `ingest_mail.py` (`audit`), `projector.py` (`quarantine`), `brief.py` |
| D8 | A best reading is recorded as the source's statement. A `low_confidence` claim is asserted with the producer's stream as source like any other; the doubt is Tend's and lives in the ledger flag, not in the store | `ingest_mail.py` (`_write`) |

The personal projection uses `attedra_ref.api.Session` with its original triple storage and 0.1.0 wire grammar. All base references crossing the new JSON boundary go through `attedra_ref.adapter`. They include `option: null`, including nested selectors, and preserve the origin format. Missing options, non-base options and lossy compact conversions cannot be resolved against this projection. A project uses a separate native session (§13).

## 3. Identifiers

Personal Item ids are deterministic so that a rebuild reproduces the same store from the same ledger.

| Item | Id | Kind |
|---|---|---|
| Person with an email address | `person:<lowercased address>` | `person` |
| Person on GitHub | `person:gh:<login lowercased>` | `person` |
| The owner (you) | `config.owner_id`; every identifier in `config.owner_identifiers` maps to it | `person` |
| Correspondence stream of a person | `corr:<person id>` | `correspondence` |
| GitHub repository event log | `ghlog:<owner>/<repo>` | `event_log` |
| Event context of a message | `ev:<provider>:<provider message id>` | `event` |
| Mail thread | `thread:gmail:<thread id>` | `thread` |
| Pull request / issue | `pr:<owner>/<repo>/<n>` / `issue:<owner>/<repo>/<n>` (no `#` or `|` in any id: they are the compact-reference separators) | `pr` / `issue` |
| Item created by resolution | `<kind>:<slug of label>-<first 6 hex of sha256(message id + label)>` | from the proposal |
| Expectation context of a claim | `expctx:<claim id>` | `expectation_context` |
| Establishing act of a claim | `act:<claim id>` | `commitment` |
| Eligibility Item of a person | `elig:<person id>` | `eligibility` |
| Setup context / config source | `ev:setup` (at `config.setup_at`) / `src:tend-config` | `event` / `config` |
| Scope Item | `scope:owner` | `scope` |
| Your acts | item `act:human:<act id>`, context `ev:human:<act id>`, source `src:owner-review` | `owner_act` / `event` / `review_log` |

A claim id is `c-<sha256 of (message id, ordinal of proposal in that message, extractor version)>`, first 16 hex.

## 4. Ledger

PostgreSQL schema `ledger`. All tables are mutable by the application; every mutation that changes what the projection would contain is written to `revisions` in the same transaction.

| Table | Columns | Notes |
|---|---|---|
| `meta` | `key text pk, value text` | `projection_schema` names the live projection, `projection_profile` records the transition profile, `legacy_projection_schema` identifies an audited older store |
| `projects` | `id text pk, schema_id uuid unique, settings jsonb, reader_profile text null` | Owner, tracked IDs, labels and synchronization signatures. Each UUID selects an isolated native schema |
| `items` | `id pk, kind, label, keys jsonb, merged_into text null, created_at` | `keys`: exact keys (URLs, PR refs, addresses). `merged_into` is the identity map |
| `names` | `item_id, name_norm, name, message_id, stream_id`, pk `(item_id, name_norm, message_id)` | Recorded names (§7.5) |
| `links` | `from_id, to_id, at`, pk `(from_id, to_id)` | Projected as Connections |
| `messages` | `id pk, provider, provider_id, thread_id, stream_id, producer_id, recipients jsonb, sent_at text, artifact jsonb` | `sent_at` is an instant in 4.2.1 form with the sender's offset |
| `claims` | `id pk, message_id, ordinal, kind, subject_id, property, value jsonb, form, obligated_id, party_id, deadline text null, quote text, confidence real, flags jsonb, status, extractor` | `kind`: `statement`, `commitment`. `form`: `value` or `ask`. `status`: `active`, `superseded`, `dropped` (an uncertain claim is `active` with flag `low_confidence`, §7.3) |
| `holds` | `claim_id pk, mention jsonb, options jsonb, hold_until text` | Held resolutions (§7.3). `mention` carries the excerpt (the claim's quote), so no message body is stored. `options` is the current q |
| `owner_acts` | `id pk, kind, target jsonb, at text, until text null, note text` | `kind`: `snooze`, `withdraw` |
| `revisions` | `id bigserial pk, at timestamptz, agent text, action text, reason text, detail jsonb` | The history D1 relies on |

## 5. Mapping to Attedra

### 5.1 Fixed records

At projection creation: Items `ev:setup`, `ev:eligibility`, `src:tend-config`, `scope:owner`, `src:owner-review`, the owner person.

### 5.2 A message

For message M with producer P, stream S = `corr:P` (or the repository log for GitHub), context E = `ev:<provider>:<id>`:

1. Create E with `{"@context": {"role": "event", "at": M.sent_at}}`.
2. Assert the self-description `(S, E, S)` with `@producer: P`, `@distribution: recipients`, `message_id`, `provider`. The artifact reference goes in `@basis` of acts only (3.2.1); the self-description carries `artifact` as an ordinary value.
3. Connect `thread → subject` for every subject of an active claim of M, and `scope:owner → subject`.

### 5.3 Statement claims

All active statement claims of M about one subject X form one Assertion `(X, E, S)` whose values are `{property: value}` for each claim. Two claims of M with the same subject and property: the claim with the lower ordinal wins and the other is set `dropped` with a revision (`reason: "duplicate property in one message"`).

### 5.4 Commitment claims

For commitment claim C (obligated O, instructing party A, subject X, property p, value v or ask, deadline d):

1. Ensure `elig:O` exists with `{"@eligibility": true}` and criteria `(elig:O, ev:eligibility, src:tend-config) {"@eligible": {"party": O}}`. `ev:eligibility` is dated `1970-01-01+00:00` so that evidence of any date qualifies (3.3.2); dated at `setup_at` it would reject evidence older than the installation.
2. Create `expctx:C` with `{"@context": {"role": "expectation", "timing": T, "fresh": true}}`. `fresh` (6.2.2) makes only evidence at or after this establishment count, so a review requested again after an earlier review is open again, T = `{"type": "by", "instant": d}` when d exists, else `{"type": "any"}`.
3. Assert the expectation `(X, expctx:C, elig:O)` with `{p: v}`, or `{p: {"@ask": true}}` for an ask.
4. Assert the establish act `(act:C, E, S)` with `@action: establish`, `@targets` the expectation, `@party: A`, `@issuance: E`, `@basis: [M.artifact]`.

### 5.5 GitHub events

Deterministic, no model. Source is `ghlog:<repo>`; the self-description's `@producer` is the actor.

| Event | Records |
|---|---|
| PR opened / reopened | statement `(pr, E, log) {state: "open", title, author}` |
| PR closed (merged / not merged) | statement `{state: "merged"}` / `{state: "closed"}` |
| PR opened by the owner, or assigned to the owner | commitment: property `resolved`, value `true`, listed as "Merge or close". Agents open pull requests under the owner's account, so an open PR of the owner's is waiting on the owner (found on real activity, 2026-11-11). The opened statement carries `resolved: false` |
| PR closed or merged by the owner | statement `{resolved: true}` fulfils it; other open commitments on the PR are withdrawn |
| Review requested of the owner | commitment: obligated owner, party the requester, subject the PR, property `review_by_owner`, value `"submitted"`, no deadline |
| Review submitted by the owner | statement `{review_by_owner: "submitted"}` |
| Review request of the owner removed | withdraw of the open review commitment, recorded as a `withdraw` act sourced from the log with `@party` the actor |
| PR closed or merged by someone else | statement `{resolved: true}`, and withdraw of every open commitment of the owner on the PR, `@party` the actor |
| Issue unassigned from the owner | withdraw of the open `resolved` commitment |
| Issue reopened | statement `{state: "open", resolved: false}` |
| Issue assigned to the owner | commitment: property `resolved`, value `true` |
| Issue closed | statement `{resolved: true}`, and `{state: "closed"}`. Closed by someone other than the owner: also withdraw the owner's open commitments on it, since the log's statement is not the owner's evidence |

An open commitment is an active commitment of the owner on the subject with no later owner statement of the same property and value and no withdrawal of it.

| PR or issue reopened, still assigned to the owner or with the owner's review still requested | the commitment returns: GitHub sends no new `assigned` or `review_requested` on reopen. What still stands is read from the payload's `assignees` / `requested_reviewers` when present, else from the ledger |

A comment on a pull request arrives as an `issue` carrying a `pull_request` link; it maps to the pull request's Item, never to an issue Item.

An open commitment is an active commitment of the owner on the subject with no later owner statement of the same property and value and no withdrawal of it.

Events not in this table are stored in `messages` and produce no claims.

Arrival order does not matter. Each event's payload is kept (`ledger.payloads`). An event dated before the latest stored event of its subject is mapped against the ledger as it stood at its time: the later events' claims are removed, the early event is mapped, and the later ones are mapped again from their payloads in event-time order, in one transaction (revision `rederived`; the store is marked stale). Claim ids are deterministic, so owner acts and withdrawals naming them still apply.

A ledger written before payloads were kept cannot be re-derived: a later event without a stored payload means its claims cannot be regenerated, so they are never deleted (revision `rederive_impossible`). The early event is mapped against the ledger as it stands, and when a later event of the subject states its `state`, the early event's withdrawals are left out, since the later state stands (a close arriving after the reopen does not end the review the reopen left requested). This is a heuristic for old ledgers only; there is no migration of missing payloads.

## 6. Mail extraction

### 6.1 Proposal format

The extractor returns JSON matching `llm.PROPOSAL_SCHEMA`: a list of proposals, each

```json
{"kind": "statement" | "commitment",
 "mentions": [{"text": "the deck", "resolution": "existing" | "new" | "unsure",
               "item_id": "...", "kind": "deliverable", "label": "Acme Q4 deck", "why": "..."}],
 "subject": 0,
 "property": "delivered", "value": true, "form": "value" | "ask",
 "obligated": "<person id>", "party": "<person id>",
 "deadline": {"text": "by Friday", "value": "2026-11-13"} | null,
 "quote": "I'll send the revised deck by Friday"}
```

`subject` indexes into `mentions`.

### 6.2 Context pack

Built per message, in this order, deduplicated, at most 40 Items:

1. Items linked from the message's thread.
2. Items hit by an exact key found in the body (URL, `owner/repo#n`, email address).
3. Items whose recorded names occur in the body (normalised, §7.5), longest name first.
4. Items that are subjects of claims in the last 30 days whose messages share a participant with M.

Each entry: id, kind, label, up to 5 recorded names, up to 3 latest claims (property and value), open expectations with their claim ids. The pack also carries the property schema (`schema.PROPERTIES`) for every kind present.

### 6.3 Audit

Applied to each proposal in order. Each refusal is logged to `revisions` with `action: "audit_refused"`, its code, and the proposal's quote, kind and party, in the same transaction as the message (a message whose model work fails stores nothing, so no orphan refusal is logged). The list shows refused requests (§10): an audit refusal is never silent.

| Check | Rule | Failure |
|---|---|---|
| `quote` | `quote` occurs in the message body after quoted-reply lines (`>` prefixed, and everything after an `On … wrote:` line) are removed, comparing with collapsed whitespace | drop |
| `kind` | `kind` and `form` take only the listed values; `form: ask` only on commitments | drop |
| `property` | `property` is in `schema.PROPERTIES[subject kind]`, and `value` matches its type | drop; log `vocabulary_gap` with the property and kind |
| `people` | on a commitment, `obligated` and `party` are person ids from the message's producer or recipients, or the owner. A bare address is read as `person:<address>`. On a statement both are ignored | drop |
| `existing` | `item_id` is in the pack | treat the mention as `unsure` |
| `new` | no Item has an exact key in the mention's text, and no Item of the same kind has a recorded name equal to the normalised `text` or `label` | first time: re-ask the resolver with the matching Item added; second time: treat as `unsure` |
| `deadline` | see §6.4 | drop the deadline, keep the claim, flag `deadline_unchecked`; log `deadline_refused` with the sender's words, which the list shows |
| `vocabulary, after resolution` | the property is checked again against the kind of the Item resolution actually chose (`MailIngest.fits`), on ingest and on every re-resolution | on ingest, refuse with `property_outside_schema`; on re-resolution, move nothing (`move_refused`) |

### 6.4 Deadlines

The value is an instant in 4.2.1 form. The audit converts the extractor's `value` with the message's UTC offset: a date `YYYY-MM-DD` becomes `YYYY-MM-DD±hh:mm`; a minute `YYYY-MM-DDTHH:MM` becomes `YYYY-MM-DDTHH:MM±hh:mm`. Checks on `text`:

- No digit followed by `:`, and none of `am`, `pm`, `noon`, `eod`, `morning`, `afternoon`, `evening`: the value must be a date.
- A weekday name: the value's weekday must equal it, and the value must fall within 13 days after the sent date.
- `today`, `tomorrow`: the value must be the sent date, or the next day.
- A month name with a day number, or `m/d`: the value must have that month and day.
- `eod`, `end of day`: date value, the same day as the check above implies.

## 7. Resolution

### 7.1 Mentions settled by code

A mention whose text contains an exact key of exactly one Item resolves to that Item with confidence 1, whatever the model said, including the kind it guessed. An exact key is identity; a property that Item's kind cannot carry is then refused by the vocabulary check of §6.3 and shown as "could not place", rather than written on a guessed Item of another kind.

### 7.2 Confidence

For every other mention, the resolver runs k = 5 times with the pack's candidate order shuffled with seeds 0 to 4 (`confidence.K`). Votes over candidates plus `new` give p. Structural support s for a candidate c is the share of the message's anchors that lie within two hops of c in the ledger graph. Anchors are: the thread, the producer, the recipients, and the Items linked from the thread. Edges are `links`, plus subject–producer and subject–thread pairs from active claims. `new` has s = 0.

```
q_i = p_i (ε + s_i) / Σ_j p_j (ε + s_j),    ε = 0.05
H   = −Σ q_i log2 q_i / log2 n,              n = number of options with p > 0, H = 0 when n = 1
```

Write when H ≤ 0.35 and either the winner is `new` or its s > 0. Otherwise hold.

Implementation rules that the formula leaves open:

- Candidates are the pack's Items of the mention's audited kind only, so a property is never written on an Item whose vocabulary lacks it.
- The winner is the option with the most votes; structural support shapes q and breaks ties among the most-voted, but never lets a minority win.
- Name check (your mechanism of flagging an existing Item and checking it against the nomenclature): a winning existing Item must share a word, other than articles and words such as "revised" or "draft", with one of its recorded names or its label, or already be linked from the message's thread. A pick that fails is logged `name_check_failed` and is not confident.
- The extractor's `resolution` is a hint carried into the resolver's input; the K votes decide. An `existing` hint whose id is not in the pack is downgraded to `unsure` before the votes.
- The `existing` and `new` audit checks of §6.3 apply to every vote. A vote naming an id outside the candidates is discarded and logged `invented_id`. Every informed vote counts: a `new` vote is set aside only when it collides (exact key or recorded name of the same kind) with an Item the resolver was not shown. Those Items are added to the candidates and all K votes are taken again; on that round every `new` vote counts. A `new` vote that collides only with Items already among the candidates counts on the first round: the resolver saw them and still said new (two things can share a name).
- No valid votes at all: a new Item from the extractor's label, as a best reading. A claim is never dropped for lack of a subject.
- The owner is excluded from the anchors and from the graph. The owner is adjacent to nearly every Item, so including the owner would give every candidate support and make s meaningless.
- The label and kind of a `new` winner are the most common pair among the `new` votes.

### 7.3 Best readings and holds

Every audited claim is written at once. A resolution that does not meet the rule of §7.2 is written as the best reading: the most-voted option, except that when it is an existing Item with no structural support or a failed name check and `new` received votes, the new Item is chosen (a duplicate is repaired by a merge; a wrong pick puts another thing's evidence on an Item). The claim carries flag `low_confidence`, is shown in the morning list with "(my best reading)", and gets a `holds` row (`hold_until` = sent time + 72 hours) and a revision `uncertain_write` with q.

Each new message in the same thread re-resolves the thread's open holds (§8.4). `release_holds(now)` only stops watching a thread after `hold_until`; the claim stays written and flagged and remains in the review queue.

### 7.4 Owner escalation

None in this slice. A `low_confidence` claim is marked in the morning list with "(my best reading)".

### 7.5 Names

`normalise(name)`: lowercase, strip punctuation, drop a leading `the`, `a`, `an`, `our`, `my`, collapse whitespace. Every written mention records `(item, normalise(text), text, message, stream)` in `names`. A new Item also records its label.

## 8. Self-correction and rebuild

### 8.1 Operations

| Operation | Ledger effect |
|---|---|
| `supersede_claim(id, new_fields, agent, reason)` | old claim `superseded`, a new claim with the new fields, revision logged |
| `drop_claim(id, agent, reason)` | claim `dropped`, revision logged |
| `merge_items(survivor, absorbed, agent, reason)` | `absorbed.merged_into = survivor`; names and links are copied to the survivor marked `via` the absorbed Item; exact keys stay where they were given (`items_by_key` returns roots); revision logged |
| `unmerge(item, agent, reason)` | `item.merged_into = NULL`; the rows marked `via` the item or any Item merged into it are removed from every Item above it; revision logged. Run when a confident re-resolution names an absorbed Item (§8.4), which also records the pair as judged different |

Any operation marks the projection stale. `rebuild()` runs after a batch of operations, not after each one.

### 8.2 Rebuild

Startup checks that the selected schema is a Tend projection. Under the exclusive lock, an unstamped projection or one marked `attedra-base/0.2.0` must pass a compact ID check and a transition audit before use. The current stamp is `attedra-base/0.3.2.dev1`. A personal exact read resolves the entire base assertion and verifies any property or establishment support against the recorded evidence. A clean account receives the profile stamp. A discrepant account is rebuilt strictly, retaining its original schema and failing the upgrade on any replay error. An unknown profile or unverifiable audit stops startup.

1. Allocate the next unused numeric `proj_<n>` schema and apply `vendor/attedra/reference/schema.sql` inside it.
2. Create the fixed records (§5.1).
3. Replay, in order of instant (ties by id): every message with its active claims, mapping every Item id through `merged_into` to its root; and every owner act (§8.3).
4. Create Connections from `links`, mapped through `merged_into`, at the earliest message instant that produced them.
5. Run `transition_check` on `scope:owner`. A difference or an unverified unit rolls back the replay and is logged.
6. Activate the verified projection, retain any designated legacy store and retire only the replaced Tend schema when safe.

Appending a new message (`append`) runs step 3 for that message only, against the live schema. Reads at "now" are then correct. Two cases also mark the ledger stale (`meta.stale`, with `stale_reason`): a message older than the latest one projected, whose live Connections would keep a later first-seen instant, and a failed append, which re-raises with the message kept in the ledger. Supersessions, drops, merges and unmerges mark it stale too. Nothing rebuilds inside ingestion: a rebuild costs a full replay. `refresh()` rebuilds when stale and runs before every morning list and at the end of the nightly batch. Any exception during a rebuild, not only a write error, restores the previous projection.

One command at a time. Every operation that writes the ledger, appends, rebuilds or reads the list runs inside `Projector.exclusive()`: a session-level PostgreSQL advisory lock (`LOCK_KEY`), re-entrant within a process and released by the server when a process is killed. A second command waits up to `TEND_LOCK_WAIT` seconds (default 300) and then raises `Busy` before recording anything, so it can simply be run again. On taking the lock a process follows `meta.projection_schema`, since another command may have swapped in a new projection and dropped the one it was using. Without this, an event appended into the old schema while another command rebuilt was dropped with that schema at the swap and missing from the list with nothing marking it (sixth review, Z1). Model calls of a mail ingest run before the lock is taken; the nightly review holds it throughout.

One transaction covers projection creation, replay, transition verification, schema activation, stale and unprojected markers, change entries, logging and retirement. A kill before commit preserves the prior projection. Cleanup uses restrictive drops of known objects in the immediately preceding projection. Extra objects and external dependencies retain the old schema. A matching name alone never authorizes cleanup.

The store is provably caught up with the ledger. `add_message` records each new message in `ledger.unprojected`, in the same transaction; a completed append, or a successful rebuild, clears it. A failure or an interruption (a kill, a reclaimed container, Ctrl-C) between the ledger commit and the end of the append therefore leaves a record that the store is behind, whether or not anything marked it stale. `refresh()` rebuilds when anything is unprojected, as well as when stale. `settle()` rebuilds only for unprojected messages and runs before every rewriter (the nightly review, a thread re-check, the gardener, a GitHub event) and before every list read through `refresh()`. Startup reconciles: an app opened on a ledger with unprojected messages rebuilds before serving anything. A retry of an unprojected message (the same mail or event ingested again) completes its projection instead of returning as a no-op replay. The premise is enforced at one point: `Ledger.require_caught_up`, called by every automated rewrite (`supersede_claim`, `drop_claim`, `merge_items`, `unmerge`, `delete_claims`), refuses with `BehindLedger` while anything is unprojected. The projector's own drops during a projection are exempt.

Invariant: no automated rewrite (re-check, correction, merge, unmerge, drop, a record set aside, a re-derived event) ends or moves an open obligation without a visible entry on the list saying what changed and why. It is enforced once, at the rebuild that applies the rewrites: no rewrite runs while the store is behind (above), so every recorded message and owner act is already in the old projection, so the open expectations at "now" before and after the rebuild differ exactly by what the rewrites did. Each request open before and not open after (closed), or open after on another Item (moved), is logged `obligation_changed` with the rewrites recorded since the previous rebuild, in words, and listed under "Changed by my re-checks" (§10). A request moved onto existing qualifying evidence names both subjects and states that it is no longer open. One whose message is set aside cannot be grounded and is shown as a note instead. Two differences are not rewrites and get no entry: a request ended while the same obligation (root subject, property, obligated, party) is opened by another claim, as a re-derived GitHub event does; and a request the owner withdrew. An owner act is recorded with its unprojected marker in one transaction, so a kill before its projection is repaired by the next command like a message.

Invariant: one record that cannot be projected costs that record, never the list. A rebuild that fails while replaying a message or owner act puts it in quarantine (`meta.quarantine`, revision `quarantined`) and tries again, up to `MAX_QUARANTINE` records. Quarantined records are skipped on replay and named on the list as set aside. `tend rebuild` releases the quarantine and retries everything (after a fix). A failure no record can be blamed for (the transition check, the fixed records) keeps the previous projection, and the list is served from it with the note "this list may be out of date".

### 8.3 Owner acts across rebuilds (D3)

An owner act's `target` is a key: `{"claim": <claim id>}` for an expectation. At replay the claim id is mapped to its current active successor (following `superseded` revisions). If none exists, the act is skipped and a revision `owner_act_dropped` is logged. A snooze is an `ignore` act with `@until`; a withdraw is a `withdraw` act targeting the whole expectation.

### 8.4 Noticing and rewriting errors

`reresolve(claim)` re-runs §7.2 for a claim's mention with a fresh pack.

Invariant: a re-check sees the store as if the claim had not been placed. Inside a transaction that is rolled back, the claim is hidden, its message's names on its subject are removed (unless another claim of the message is on that subject), and so is its thread's link to the subject (unless another claim from the thread is about it). Without this, the name a guess recorded makes the guess look named, and the link it made makes it look supported. The current subject is always among the candidates, on its other evidence, so that a move is a choice against it. An Item with no evidence besides the claim is offered too, and a vote for it counts as a vote for a new Item of its label, which is what it is.

Invariant: a confident reading is overturned only on positive contradicting evidence: the queue's `displaced`, `conflict` or `merged` (`EVIDENCE`). A re-check without it (the random sample, a shared name) that disagrees with a confident claim makes it a best reading and moves nothing; a later confident answer on changed evidence may then move it. A best reading may be moved by any confident answer. A statement that meets a request on its own Item among the same people is explained by that request and is not evidence of displacement for another, unless that request was already met before the statement arrived: a request met last week does not explain this week's delivery.

Outcomes:

- Confident, same subject: `low_confidence` is cleared (`resolution_confirmed`).
- Confident, another subject: the claim is superseded onto it (§8.1), unless the subject's kind cannot carry the property, or the mention shares more words with the current subject's label and its names from other messages than with the target's ("Acme deck v1" is not moved to v2). Both refusals are logged `move_refused`.
- Confident, naming an absorbed Item: the merge is undone (§8.1) and the claim stays on, or moves to, that Item.
- Not confident: a best reading keeps its hold, with q updated. A claim that was confident becomes a best reading (`doubted`): the evidence that queued it stands, and the list says so.

Triggers. Self-correction is triggered by evidence as well as doubt: a confident wrong pick has no doubt to be found by, so contrary evidence has to reopen it.

1. A new message in the thread of an open hold (§7.3).
2. The review queue, run nightly (`review(limit=20)`). `reasons()` gives why each active mail claim is open to re-check:
   - doubt: `best_reading` (flag `low_confidence`), `shared_name` (its resolving name is now on two active Items of its kind);
   - evidence, whatever the claim's confidence: `displaced` (an open request on A, and a later statement on another Item of A's kind that says what was asked, in the same thread or among the same non-owner people: the request may have been placed on the wrong Item, or the statement may have been), `conflict` (Attedra's `conflicts` read on the claim's subject finds sources disagreeing on its property), `merged` (its Item was absorbed by a merge).
   Evidence entries come first, then doubt; within each, lowest confidence first. After a change the queue is read again, since one correction can settle other entries.
3. Memory: every re-check logs `reviewed` with a signature of what it rested on (the reasons, the subject, the flags, the pack the resolver would be shown, and each candidate's structural support). A claim whose signature is unchanged is not re-checked, so the queue moves on instead of re-asking the same claims every night.
4. A backstop sample: each night `SAMPLE` = 2 confident mail claims never re-checked, chosen at random, are re-checked (without the power to move them, above). It finds wrong picks no evidence has reached yet, and gives a measured rate of confident errors.
5. The gardener's merges (§9).

The nightly batch is: `release_holds`, `review`, gardener `run`, then one `refresh`.

## 9. Gardener

`detect()` returns candidate pairs of active Items of one kind, ranked:

1. Shared recorded name (score 1.0).
2. Neighbourhood Jaccard ≥ 0.6 over two-hop neighbours (score = the Jaccard), only for pairs whose recorded names or labels share a rare word: not an article or a word such as "revised", and carried by at most `RARE_MAX` = 2 Items of the kind. Sharing a correspondent makes every Item from that person a neighbour of every other, and a client's name is shared by all of that client's Items, so neither is evidence of identity.
3. Each best reading (`uncertain_write`, `hold_released` revisions), as the pair (its subject, its runner-up option) (score 0.5).

Pairs with equal scores are ordered by the number of best readings (`low_confidence` claims) on the two Items, most first, so judge calls go where the store's identity is least certain.

`run(judge, limit=10)` asks `judge.same(a, b, evidence)` for the top pairs. On `same`, it merges into the older Item (smaller `created_at`, then smaller id), with the judge's reason. A pair judged different is not asked again until the evidence it was judged on changes: the signature of the two Items' names and neighbourhoods (revision `judged` records it). Another claim that adds no name and no neighbour does not reopen the pair. Merges mark the store stale; the batch `refresh` applies them.

## 10. Morning list

`brief(now)` runs `what_remains` on `scope:owner` at cutoff `now` with `attention_filter: "ignore"` (so a snooze in effect hides its line), and `upcoming` as returned. Sections, in order:

1. **Overdue**: expectation entries with `overdue: true`, obligated on the owner.
2. **Your commitments**: other open entries obligated on the owner (`elig:<owner>`), asks first.
3. **Waiting on others**: open entries obligated on anyone else.
4. **Coming up**: `upcoming` entries.
5. **Needs review** shows ambiguous or limited expectation standings, including uncertain snooze timing.
6. **Changed by my re-checks**: every request a rewrite ended or moved (§8.2), with what changed and why, for `RECENT_DAYS` from the rewrite.
7. **Closed on my best reading**: requests no longer open only because best-reading statements (`low_confidence`) said what was asked. The closing is real in the store; the line quotes the statement and who sent it.
8. **Could not place**: requests the audit refused (§6.3), with the sender's words, date and why. Refused statements are counted in a note, not listed. A request refused for `quote_not_in_body` is named by sender and date without the words, which are the extractor's, not the sender's.

Sections 7 and 8 show the last `RECENT_DAYS` = 14 days (rule `recent-v1`). Notes above the sections name records set aside by quarantine and say when the list may be out of date (§8.2). The list never hides what Tend read: an item is either open, closed on evidence, closed on a guess that says so, or could not be placed.

Quiet work (rule `quiet-v2`, `brief.QUIET_DAYS` = 7): a line whose subject no recorded message has touched for at least 7 days at the cutoff gets ", untouched for N days". A message touches a subject when it carries a claim about it or is in a thread linked to it (a review, a push or a reply that maps to no claim still counts). Activity is read once per list. It is derived at read time from the ledger, changes no section, and is never written to the store as a deadline; overdue stays the store's own standing.

Each line: label of the subject, the property in words, the deadline (or, when the audit could not check it, the sender's words with "(date not checked)"), who asked, and `(my best reading)` for low-confidence claims. Each open line cites the exact property and recorded beginning where available. Section 7 requires fulfilled standing and the actual qualifying evidence from `fulfilled_by`. A matching guess from a different party cannot close a snoozed request. Sections 6 and 8 cite the originating message. References that do not resolve are logged. The JSON brief exposes all selectors and claim IDs.

Named projects follow the personal sections. Each project reports unmet and ambiguous duties with support, proposed values and basis, along with requirement conflicts and pending combinations. The brief shows up to five disagreements on issued evidence and discloses the total. A missing project or failed project read produces a notice. The personal list remains available.

## 11. Configuration

`config.toml`: `owner_id`, `owner_identifiers` (addresses and logins), `database_url`, `setup_at`, `models.extractor`, `models.gardener`, `models.triage`, all `claude-opus-5-5` by default, and `models.effort` (`high`). The resolver uses the extractor model. Calls use structured JSON output, explicit effort, and server-side fallback on refusal (`fallbacks: "default"`); a refusal that survives the fallback raises and the message is retried later, never written partially. Cheaper models are a cost option to confirm after measuring the audit's refusal rate on real mail. The Anthropic key is read from `ANTHROPIC_API_KEY`; it is never stored.

## 12. Tests

Real PostgreSQL, no mocks of the engine. Model calls go through `llm.Resolver` and `llm.Extractor` interfaces with scripted fakes. Required cases:

1. The commitment walkthrough: a mail commitment opens an expectation; a later sent mail fulfils it; the brief shows it, then does not.
2. GitHub: review requested appears under your commitments; review submitted removes it.
3. Audit refusals: quote not in body, quote only in quoted text, property outside schema, invented id, `new` colliding with a recorded name.
4. Deadline checks of §6.4, both passing and failing.
5. Confidence: unanimous supported votes write; split votes are written at once as a flagged best reading shown in the list; a later message re-points it; a minority never wins.
6. Rebuild reproduces an identical store (same Items, Assertions and Connections) from an unchanged ledger.
7. Merge: two Items split across two threads are merged by the gardener; after rebuild one expectation is fulfilled by evidence that was attached to the other.
8. Owner acts survive a rebuild that supersedes the target claim, and are dropped when the target is dropped.
9. Rebuild failure of any kind keeps the previous projection; a failed append is repaired by the next refresh; a mail message arriving out of order gives the same store as a rebuild; GitHub events give the same list in any arrival order (§5.5).
10. The third review's findings (tests/test_third_review.py): reopened work returns; informed votes count; an exact key wins and the vocabulary refuses; a confident wrong pick is rewritten on evidence; a re-check does not see its own footprint; the queue remembers; a request closed on a guess, a refused request and an unchecked deadline are shown; a client's name is not identity; a poison record is quarantined; a wrong merge is undone; quiet counts every recorded message.
11. The fourth review (tests/test_fourth_review.py): the visibility invariant as a property over every rewrite path (a moved request, a statement moved onto a request, a merge, an unmerge, a drop, a set-aside record, an evidence re-check, the sample, a re-derived GitHub event); the sample never moves a confident request; a delivery that meets its own request is not evidence; a request with a non-verbatim quote is named; a comment on a pull request is the pull request; five arrival orders of one issue's events give one list; closed history costs the list nothing.
12. The fifth review (tests/test_fifth_review.py): a rewrite after a failed append is shown; a retry, a list read and a restart each complete an interrupted append; a rewrite while the store is behind is refused; the property of item 11 holds with a message whose append failed or was interrupted before each rewrite; a late GitHub event never deletes claims it cannot regenerate; an earlier met request does not explain a new delivery to a wrong pick.
13. The sixth review (tests/test_crash_and_concurrency.py, tests/crash/): a real child process killed before a sampled SQL statement (every statement with `TEND_SWEEP=all`) of a mail request, a GitHub review request, a late GitHub close, an owner withdraw and a nightly re-check leaves a true list for the next command and after a retry; an event ingested while another command rebuilds waits and is listed; a command that cannot get the ledger records nothing; a process follows a projection another command swapped in; a rebuild's change entries commit with its swap; a killed late GitHub event or owner withdraw leaves no contradictory or missing line.
14. From the second review: a re-requested review reappears; a merged PR, or an issue closed by someone else, leaves the list; a reopened and reassigned issue returns; evidence before `setup_at` qualifies; candidates are filtered by kind; a colliding name never drops a request; the review queue rewrites a confident pick made doubtful; the gardener ignores a shared correspondent and remembers its verdicts.


## 13. Coordination profile

### 13.1 Two accounts

The ledger is authoritative for personal messages, claims, identity and owner acts. The native account is authoritative for project submissions and decisions. Never run a triple session against a native schema or replace a personal projection with an archive conversion. A schema belongs to one trusted local owner and one complete dependency bundle. A project name, item filter or participant perspective confers no authority. The host must authorize the whole bundle.

### 13.2 Synchronization

Personal studies are detached and ephemeral. A project synchronizes selected statement claims before evidence reads, reviews and the morning list. Root resolution, active claims and event contexts follow §5. The stream and message context retain their original identifiers. Tend records membership separately. No thread edge implies a carry rule. Only explicit typed references and rules can transport a claim. Uncertain statements and quarantined messages are omitted with notice. Personal expectations and owner acts are never projected as project evidence.

A per-quad signature records the last synchronized content. New submissions, corrections, erroneous withdrawals of misread evidence and the signature update share one transaction. A correction changes the reconstructed reading, while exact reads preserve the submitted version. Repeated synchronization does not reissue unchanged evidence. The ledger retains every personal rewrite, even if several were batched together between project reads.

The clock maps the beginning of an offset-bearing event interval to integer Unix nanoseconds and uses its last nanosecond for an inclusive cutoff. Equal starts remain tied. Native readings with overlapping coarse instants have less temporal information than the personal engine. Unsupported precision is refused. No database admission number decides event order.

### 13.3 Review, recording and recovery

An owner file can import resolved records, never an automatic directive. Only an explicit owner command with a matching digest can freeze the reviewed difference. A recommendation, simulated change, inbox handoff or authorized proposal issuance leaves base duties unchanged. An obligation can be captured by qualifying issued evidence, explicitly released or deprived of support by cancellation. When several directives support the same unit, refuse a single-directive release. Historical cutoffs preserve prior standing.

The brief groups active duties by expectation identity. Each row retains the first directive and duty number for existing clients. `supporting_decisions` lists each supporting directive, its option, original duty number, status, proposal and evidence. Connection duties expose `act.kind` as `connect` or `disconnect` and name both endpoints.

New projects carry the reader profile `attedra-native/0.3.2.dev1`. First access to an unstamped project locks the row and rebuilds the derived indexes and version 5 checkpoint. A successful replay audit, profile change and revision log share the transaction. A failed upgrade rolls back before synchronization. An unknown profile is refused.

All native writes run through `NativeSession`. Indexed reads supply dependency candidates. The maintained periods and replay audit establish the comparison history. Full replay remains available when incremental maintenance cannot prove that work is reusable. Restore requires an independently trusted digest, matching owner and tracked ledger evidence, and an unused project name. Approval logs and inboxes have independent retention requirements.

See [Project coordination](COORDINATION.md) for input examples, application boundaries, commands and known limits. The tests in `test_native_upgrade.py`, `test_shared_work.py`, `test_question_scope.py`, `test_projects.py`, `test_coordination_cli.py`, `test_upgrade.py`, `test_wire.py` and `test_current_inputs.py` exercise this contract.
