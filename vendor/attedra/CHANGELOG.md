# Changelog

## 0.3.2.dev1 · 14 December 2026 · In development

- Apply same-tick issue order across subjects and options. Keep a withdrawal tied to its original statement. Reject contradictory issue order before recording a change.
- Hand over an adopted chain conflict once. Keep reviews attached to their original evidence and let sub-options inherit matching work.
- Preserve one expectation identity across explicit and generated directives, including historical reads, support and release.
- Resolve a registered preview at the requested cutoff and keep the registration in the chain report. Earlier answers use its canonical members.
- Report the full set of requested properties, comparison counts and exclusions. Ask for clarification when part of a list cannot be identified. Distinguish a value lookup from evidence of agreement.
- Use [checkpoint version 5](conformance/MAINTENANCE.md#verification-failure-and-rollback) for native histories. Preserve original accounts for comparison and rollback.

## 0.3.1 · 14 December 2026

- Reopen affected work when a correction or withdrawal changes who qualifies to fulfill it. Protect supporting criteria in removal plans even when a submission gives the wrong value.
- Validate a directive’s issuer binding against the active proposal, including its option, context and property. This also applies when the issuer already agrees.
- Keep tied statement corrections ambiguous when they imply different outcomes. Propagate revised values through nested corrections.
- Respect explicit order through intervening records for tied events. Report conflicting dates and preserve uncertainty when connection order can change the work in scope.
- Reject ambiguous base IDs and refuse whole-record reads and removal plans that would silently drop a selector. Check the [compact reference rules](conformance/README.md#4-references-in-results-and-steps) before upgrading.
- Check the task deadline again after the authorization callback. If the task expired while waiting, keep the coordination menu away from the provider.

## 0.3.0 · 13 December 2026

- Follow chained assertions across documents. Compare the queue and SQL evaluators against 164 schedules with known feasible orders. Keep the evidence for each possible outcome and leave disputed endings open.
- Store native decisions, exact duties, admission receipts and historical periods in PostgreSQL. Verify archives in a separate store and compare incremental updates with full replay.
- Add an offline coordination assistant and a separate proposal host. Check access before model delivery and bind approvals to the reviewed task and account.
- Include the North Quay walkthrough, independent review suite and recovery checks. See [verification and limits](CONFORMANCE.md) and [upgrade instructions](conformance/MAINTENANCE.md#verification-failure-and-rollback).

The common rules and design options remain at specification version 0.2.0. The 0.3.0 reference implementation extends the executable examples. Full §10.5 conformance remains unverified.

## 0.2.0 · 13 December 2026

**Specification**

- Add the option coordinate, including explicit null for base, qualified exact references and a versioned legacy boundary.
- Define base, preview, directed, option and governing designs. Cover sparse inheritance, additions, whole-Item removal, structural capture, partial decisions and work by address in [§13](Design_Options.md).
- Separate issued evidence from a decision and its projection. Give withdrawn unmet duties an explicit release outcome. Preserve historical periods before a frozen directive.
- Clarify mixed-cause endings and exact input validation. Keep the three deferred topics in §11.2 open.

**Software and evidence**

- Add a versioned wire adapter, separate native storage DDL, direct decision model and [option checks](conformance/OPTIONS.md). The SQL Session remains base-only. This package makes no full 0.2.0 implementation claim.
- Correct mixed fulfillment and withdrawal ordering, malformed enumerations, and instant parsing. Add six regression fixtures while preserving all original files.
- Protect caller transactions and existing database schemas. Limit temporary ports to loopback. Match unordered patterns one-to-one, reject empty selections of fixtures and preserve full results on subset runs.
- Use a separate store for any native conversion. Retain the original records and matching reader. Audit existing transition records before relying on historical mixed-cause endings.

**Review fixes**

- Include references buried in Item definitions in exact reads and removal checks. Reject selectors as deletion targets, expire stale plans and protect opaque adapter evidence.
- Serialize base writes before validation. Reject native references at the triple interface, including on retries. Keep zero and fractional lateness exact.
- Preserve a source withdrawal when a sub option takes it. Retain later base fields that were never part of a removal. Validate wire identities, JSON containers, numeric bounds, selectors and issuer bindings.
- Cover fixture names ending in `results.json` in the package digest. Publish the result file atomically and keep previous evidence if a source change is detected during the fixture run.
- Require READ COMMITTED for base writes and preserve competing removal duties in directed views.

## 0.1.0 (preliminary)

This is the first public release of the Attedra specification, its fixture contract, its conformance suite and its reference implementation.

**Specification**
- Three primitives: Items, Connections and Assertions. Assertion identity is `(item, context, source)`, and references are exact.
- Source attribution, evidence and eligibility.
- Contexts, instants, milestones, distribution and evaluation frames.
- Values: omission and carry-forward, explicit emptiness, structured replacement, and comparison.
- Expectations: support, qualification, fulfillment and explicit withdrawal.
- Stories of changes and conflicts, recorded review, related stories, reconciliation and reconstructed history.
- Recorded beginnings and endings for every unit of work, ending policies, and project-wide normalizations.
- Writes, revision versus correction, permanent removal of misrecorded entries, and the Connection lifecycle.
- Required reads, including "what remains" and the transition check.
- Integrity rules, validation, extension boundaries and conformance.
- Version, stability and declared limitations (§11).

**Conformance and reference**
- The fixture contract: `conformance/README.md`.
- 421 fixtures in 18 families, T01–T18.
- A reference library over PostgreSQL that uses three tables only.
- A runner that checks recorded beginnings and endings after every fixture.
- Locality and scale measurements, recorded in `CONFORMANCE.md`.

**Known limitations and deferred capabilities**
- See the specification, §11.2 and §11.7.
