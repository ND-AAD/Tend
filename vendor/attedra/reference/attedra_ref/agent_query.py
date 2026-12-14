"""Small deterministic question planner and evidence renderer.

Questions select reads. Findings, values, changes and citations always come
from evaluated frames. Unknown questions return a scoped request for detail.
"""
from __future__ import annotations

import re

from .agent_protocol import PROFILE, digest, ensure, public, selector, selectors_in
from .errors import WriteError
from .values import to_json_text


def _normalized(text):
    return " ".join(re.findall(r"\w+", text.replace("_", " ").casefold()))


def _matching(agent, text, names):
    def matches(name):
        return any(f" {_normalized(v)} " in f" {text} " for v in (name, agent._label(name)))
    return sorted(name for name in names if matches(name))


def _unresolved_subject(agent, text, items):
    """Check every explicit subject, including lists such as 'doors 101 and 999'."""
    known = {_normalized(s) for name in items for s in (name, agent._label(name))}
    numbers = r"\d+[a-z]*\b"
    for kind, group in re.findall(rf"\b(door|room)s? ({numbers}(?: (?:(?:and|or) )?{numbers})*)", text):
        if any(f"{kind} {n}" not in known for n in re.findall(numbers, group)):
            return True
    return any(f"detail {letter}" not in known
               for group in re.findall(r"\bdetails? ([a-z]\b(?: (?:and|or) [a-z]\b)*)", text)
               for letter in re.findall(r"\b[a-z]\b", group))


def _properties(agent, text, items, matched):
    """Prefer the longest named property at each position. Keep separate requests."""
    terms = {}
    for name in matched:
        for spelling in (name, agent._label(name)):
            term = _normalized(spelling)
            if term:
                terms.setdefault(term, set()).add(name)
    if "acoustic_seal" in agent._props:
        for alias in ("acoustic", "acoustics", "seal", "seals"):
            terms.setdefault(alias, {"acoustic_seal"})
    # A subject such as Room 9 or Detail A may start with a property name.
    for name in items:
        for spelling in (name, agent._label(name)):
            term = _normalized(spelling)
            if term:
                terms[term] = set()
    selected = set()
    if terms:
        pattern = "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))
        for match in re.finditer(r"\b(?:" + pattern + r")\b", text):
            names = terms[match.group()]
            if len(names) > 1:
                return None
            selected.update(names)
    return sorted(selected)


def _unknown_property(agent, question, items, matched, properties):
    """Preserve list separators that normalization erases, including an Oxford comma."""
    parts = re.split(r",\s*(?:(?:and|or)\b)?|\b(?:and|or)\b", question, flags=re.I)
    for phrase in parts:
        part = _normalized(phrase)
        # A subject in "finish and lumens at Door 102" cannot account for "lumens".
        if part and ((len(parts) > 1 and properties) or
                     re.search(r"\b(?:over|involves?|involving|concerning)\b", part)):
            if not _properties(agent, part, items, matched):
                return True
    return False


def _property_reports(engine, items, properties, gaps=False):
    """Combine disjoint output properties without adding overlapping item totals."""
    from .chains import _envelope, _finish, _unique

    query = engine.chain_gaps if gaps else engine.chain_report
    if len(properties) < 2:
        return query(items=items or None, property=properties[0] if properties else None)
    reports = {p: query(items=items or None, property=p) for p in properties}
    frame = reports[properties[0]]["frame"]
    ensure(all(r["frame"] == frame for r in reports.values()), "unavailable")
    combined = _envelope(frame)
    for key in ("findings", "comparisons", "sides", "gaps", "ambiguous", "limitations", "absent", "excluded"):
        combined[key] = _unique(row for r in reports.values() for row in r[key])
    combined["coverage"] = dict(comparisons=len(combined["comparisons"]),
                                by_property={p: r["coverage"] for p, r in reports.items()})
    result = _finish(combined)
    if not all(r["complete"] for r in reports.values()):
        result["complete"] = False
        result["coverage"]["evaluation"] = "incomplete"
    return result


def _scoped_answer(agent, intent, text, report, items, properties, warnings=()):
    """Keep evidence coverage distinct from successful execution of the read."""
    frame = report["frame"]
    count = len(report["comparisons"])
    excluded = len(report["excluded"])
    absent = len(report["absent"])
    gaps = len(report["gaps"])
    unresolved = report["coverage"]["unresolved"]
    labels = ", ".join(agent._label(x) for x in items) or "all subjects in scope"
    fields = ", ".join(p.replace("_", " ") for p in properties) or "all properties"
    heading = (f"{frame['design']['mode'].capitalize()} at tick {frame['cutoff']} · "
               f"{frame['perspective']} · {labels} · {fields} · {count} "
               f"{'comparison' if count == 1 else 'comparisons'} · {excluded} excluded · "
               f"{absent} absent · {gaps} gaps · {unresolved} unresolved. ")
    reply = _response(agent, intent, heading + text, report, [frame], warnings)
    missing = []
    if intent == "report":
        compared = {row["property"] for row in report["comparisons"]}
        missing = [p for p in properties if p not in compared]
        if not count or missing:
            reply["complete"] = False
            reply["warnings"].append("no_comparable_evidence")
            where = " for " + ", ".join(p.replace("_", " ") for p in missing) if missing else ""
            reply["answer"] += f" No comparable pair was established{where}. Agreement is unverified."
    reply["question_scope"] = dict(items=items, properties=properties, comparisons=count,
                                   excluded=excluded, absent=absent, gaps=gaps,
                                   unresolved=unresolved, uncompared=missing)
    if frame["perspective"] != "record":
        reply["warnings"].append("participant_coverage")
    return reply


def _options(agent, text):
    """Resolve complete names in question order, preserving ambiguous aliases."""
    aliases = {}
    for name in agent._lines:
        for spelling in (name, agent._label(name)):
            term = _normalized(spelling)
            if term:
                aliases.setdefault(term, set()).add(name)
    if not aliases:
        return [], False
    # Prefer an entire identifier over a prefix that is another option's
    # name. Find both labels and IDs using the same offsets.
    choices = "|".join(map(re.escape, sorted(aliases, key=len, reverse=True)))
    lines, ambiguous = [], False
    for match in re.finditer(r"\b(?:" + choices + r")\b", text):
        matches = aliases[match.group()]
        ambiguous |= len(matches) > 1
        lines.extend(line for line in sorted(matches) if line not in lines)
    return lines, ambiguous


def _place(agent, row):
    return agent._label(row["item"]) + " " + row["property"].replace("_", " ")


def _value(agent, value):
    if isinstance(value, dict) and value.get("@ref") == "item":
        return agent._label(value["id"])
    return to_json_text(public(value))


def _finding(agent, row):
    sides = []
    for position in row["sides"]:
        ref = position["end"]
        ground = agent._label(ref["item"])
        via = [row["support"][i]["link"]["source"] for i in position["route"]]
        route = " via " + " → ".join(via) if via else ""
        value = _value(agent, position["value"])
        prefix = "required " if position.get("origin_kind") == "required" else ""
        sides.append(f"{prefix}{value} on {ground} [{ref['source']} · {ref['context']}]{route}")
    return f"{_place(agent, row)} — " + " versus ".join(sides) + "."


def _delta(agent, delta):
    parts = []
    for k, label in (("cleared", "Cleared"), ("introduced", "Introduced"),
                     ("persisting", "Still present"), ("changed", "Changed")):
        entries = delta[k]
        if entries:
            names = []
            for e in entries:
                place = _place(agent, e.get("after", e.get("before", e)))
                if e.get("reason") == "lost_applicability":
                    place += " (the earlier comparison no longer applies)"
                if e.get("support_changed"):
                    place += " (evidence changed)"
                names.append(place)
            parts.append(label + " — " + ", ".join(names) + ".")
        elif k in ("cleared", "introduced") and delta["complete"] and not delta["ambiguous"]:
            parts.append(label + " — none among the recorded comparisons.")
    return " ".join(parts)


def _response(agent, intent, answer, data, frames, warnings=()):
    warnings = list(warnings)
    if data.get("limitations") or data.get("complete") is False and intent not in ("clarify", "perspective"):
        warnings.append("incomplete_coverage")
        answer += " Coverage is limited. Some comparisons remain unresolved."
    if data.get("ambiguous"):
        warnings.append("ambiguous")
        answer += " Evidence supports multiple outcomes. Inspect the alternatives."
    if data.get("gaps"):
        warnings.append("gaps")
        answer += f" {len(data['gaps'])} evidence gap(s) need review."
    refs = sorted(set(selectors_in(public(data))), key=repr)
    return dict(profile=PROFILE, intent=intent, answer=answer, frames=frames,
                complete=data.get("complete", True), warnings=warnings, data=data, citations=refs)


def _approval(agent, items, options):
    frame = agent._frames["governing"]
    data, _, _, _ = agent._work(frame)
    if items or options:
        decisions = []
        for dec in data["decisions"]:
            named = agent._design.exact(dec["directive"]).data.named
            if options and not named.intersection(options):
                continue
            duties = [d for d in dec["duties"] if not items or d["field"].item in items]
            if items and not duties:
                continue
            decisions.append(dict(dec, duties=duties))
        requests = [q for q in data["requests"] if not options and q["request"].item in items]
        data = dict(decisions=decisions, requests=requests,
                    options={k: v for k, v in data["options"].items() if k in options})
    lines = []
    for dec in data["decisions"]:
        text = f"{agent._label(dec['option'])} [{dec['directive'].context}] is {dec['standing']}."
        lines.append(text)
        for task in sorted(dec["duties"], key=lambda d: d["status"] != "outstanding"):
            f = task["field"]
            field = f.prop.replace("_", " ") if f.prop else ("connection" if f.edge else "whole item")
            seen = ", ".join(r.ref.context for r in sorted(task["evidence"], key=repr))
            proposed = task["proposed"]
            value = _value(agent, proposed.value) if proposed.state == "stated" else proposed.state
            due = f"{f.source} · {agent._label(f.item)} · {field} → {value} — {task['status']}"
            lines.append(due + (f" [{seen}]" if seen else "") + ".")
    for row in data["requests"]:
        ref = row["request"]
        lines.append(f"{ref.source} · {ref.item} · {row['property']} — {row['answer']['state']}.")
    if not lines:
        names = ", ".join(agent._label(n) for n in items + options)
        lines.append("No matching directive or direct request is recorded" +
                     (f" for {names}" if names else "") + " by this cutoff.")
    return _response(agent, "work", " ".join(lines), data, [agent._frame(agent._get(frame, "frame"))])


def _audience(agent):
    design = agent._design
    decisions = [e for e in design._through(agent.at, "direct") if e.data.project == agent.project]
    if not decisions:
        return _response(agent, "perspective", "No decision is recorded by this cutoff.",
                         {"complete": False}, [], ["no_directive"])
    latest = max(e.at for e in decisions)
    spec = dict(mode="governing", project=agent.project)
    ensure(hasattr(design, "participant"), "unsupported")
    read = design.participant(latest, "architect", **spec)
    frame = dict(agent._frame(spec), cutoff=latest, perspective="architect")
    report = agent._new_engine(read["positions"], frame).chain_report()
    explanation = " ".join(_finding(agent, f) for f in report["findings"])
    exclusions = (" Some records had no demonstrated distribution at that cutoff."
                  if read.get("excluded") else "")
    text = (f"At decision tick {latest}, the architect's distributed record shows "
            f"{len(report['findings'])} disagreement(s). {explanation}{exclusions} "
            "Distribution cannot establish what a person actually read.")
    return _response(agent, "perspective", text,
                     {**report, "visible_directives": public(read["directives"])}, [frame],
                     ["distribution_only"])


def _impact(agent, item, question):
    frame = agent._frames["base"]
    engine = agent._read(frame)
    found = engine.chain_report()
    ground = {selector(s["end"]): (f, s) for f in found["findings"] for s in f["sides"]
              if s["end"]["item"] == item}
    if not ground:
        for comparison in found["comparisons"]:
            if not any(s["end"]["item"] == item for s in comparison["sides"]):
                continue
            trace = engine.chain_trace(comparison["item"], comparison["property"])
            for f in trace["comparisons"]:
                for side in f["sides"]:
                    if side["end"]["item"] == item:
                        ground[selector(side["end"])] = (f, side)
    rows = agent._design.read(agent.at)
    refs = sorted({r for field, values in rows.items() if field.item == item and field.prop
                   for p in values for r in p.origins if r.prop}, key=repr)
    results = [engine.reach(r) for r in refs]
    affected = sorted({s["item"] for report in results for s in report["sides"] if s["distance"]})
    places = ", ".join(agent._label(x) for x in affected)
    explanation = f"{agent._label(item)} reaches {places}." if places else (
        "No carried destinations are established by the selected evidence.")
    data = dict(reach=results, affected=affected, complete=all(r["complete"] for r in results),
                ambiguous=[x for r in results for x in r["ambiguous"]])
    if len(ground) == 1 and any(w in question.split() for w in ("change", "simulate", "draft", "flip")):
        target, (finding, side) = next(iter(ground.items()))
        if (type(side["value"]) is bool and agent._projected and agent._perspective == "record"
                and not found["ambiguous"] and found["complete"]):
            entry = agent._entry(frame, finding)
            chosen = not side["value"]
            if "true" in question.split() or "false" in question.split():
                chosen = "true" in question.split()
            if chosen == side["value"]:
                explanation += (f" {target.ref.source} already states {to_json_text(chosen)}. "
                                "There is no change to simulate.")
                return _response(agent, "impact", explanation, data, [found["frame"]])
            draft = dict(kind="value", entry=entry["handle"], option=agent._study,
                         target=agent._put("citation", (frame, target)), subject=None, property=None,
                         candidate=None, value_json=to_json_text(chosen), basis=[entry["proof"]],
                         mode="projected", reason="test_alternative")
            simulation, _, complete, _ = agent._simulate(draft)
            conditional = simulation["projected"]
            data.update(simulation=simulation, complete=data["complete"] and complete,
                        ambiguous=data["ambiguous"] + conditional["ambiguous"])
            explanation += (f" Assume {target.ref.source} changes {target.prop.replace('_', ' ')} "
                            f"to {to_json_text(chosen)}. "
                            + _delta(agent, conditional)
                            + " The proposal alone leaves the issuer's position intact. No record changed.")
        else:
            explanation += " Select an exact supported value before simulating a replacement."
    return _response(agent, "impact", explanation, data, [found["frame"]])


def _recommend(agent, options):
    """Rank complete previews by collateral conflicts, then clearings.

    No tie is decided by line name. A draft covers the complete option
    difference, including changes that do not affect a chain comparison.
    """
    from .chains import _identity, _source_roles, compare_chains

    ensure(agent._perspective == "record", "unsupported")
    before = agent._read(agent._frames["base"]).chain_report()
    passing = ("match", "compatible")
    existing = {_identity(f) for f in before["comparisons"] if f["kind"] in passing}
    rows = []
    for line in options or sorted(agent._lines):
        if agent._design.standing(line, agent.at) != "open":
            continue
        frame = agent._previews[(line,)]
        after = agent._read(frame).chain_report()
        delta = compare_chains(before, after)
        try:
            changes = agent._design.difference(line, agent.at)
        except WriteError:
            changes = None
        # A passing comparison that already existed cannot explain why a
        # different pair disappeared. Require new agreement in each family.
        resolved = {_source_roles(f) for f in after["comparisons"]
                    if f["kind"] in passing and _identity(f) not in existing}
        unresolved = {tuple(f["family"]) for f in after["findings"]}
        missing = [f["before"]["family"] for f in delta["cleared"]
                   if _source_roles(f["before"]) not in resolved
                   or tuple(f["before"]["family"]) in unresolved]
        ok = (changes and delta["complete"] and not delta["ambiguous"] and
              not delta["gaps"] and not missing)
        rows.append(dict(option=line, delta=delta, changes=changes, eligible=bool(ok),
                         missing_confirmation=missing))
    if not rows or any(not r["eligible"] for r in rows):
        reason = ("A comparison disappeared without matching evidence in the proposed design."
                  if any(row["missing_confirmation"] for row in rows)
                  else "No complete comparison of open options is available for review.")
        return _response(agent, "recommend", reason,
                         dict(alternatives=rows, complete=False), [])
    def score(row):
        return (len(row["delta"]["introduced"]), -len(row["delta"]["cleared"]))
    best = min(map(score, rows))
    leaders = [row for row in rows if score(row) == best]
    summary = " ".join(agent._label(r["option"]) + ". " + _delta(agent, r["delta"]) for r in rows)
    data = dict(alternatives=rows, complete=True, selected=None)
    frames = [rows[0]["delta"]["before"]] + [row["delta"]["after"] for row in rows]
    if len(leaders) != 1 or best[0] or not best[1]:
        return _response(agent, "recommend", summary + " No single option clears a finding without "
                         "introducing another, or the leading options tie. Refer to the reviewer.", data, frames)
    winner, = leaders
    line = winner["option"]
    changes = [dict(field=f, value=v.value, origins=v.origins, state=v.state)
               for f, v in sorted(winner["changes"].items(), key=lambda x: repr(x[0]))]
    package = public(dict(profile=PROFILE, kind="existing_option_review", project=agent.project,
                          revision=agent._revision, option=line, changes=changes,
                          alternatives=rows, frames=frames,
                          decision="pending_human_review"))
    data.update(selected=line, changes=changes, review=dict(handle=agent._put("review", package),
                digest=digest(package), status="human_review_required"))
    tasks = " ".join(f"{c['field'].source} · {agent._label(c['field'].item)} · "
                     f"{(c['field'].prop or 'whole item').replace('_', ' ')} → {_value(agent, c['value'])}." for c in changes)
    text = (f"Recommend {agent._label(line)} for review. It clears an issued disagreement without "
            f"introducing another in the recorded comparisons. {tasks} {summary} No decision was recorded.")
    return _response(agent, "recommend", text, data, frames, ["human_review_required"])


def answer(agent, question):
    ensure(isinstance(question, str) and 0 < len(question) <= 4096)
    q = _normalized(question)
    words = set(q.split())
    if words & {"email", "send", "publish", "approve", "delete", "execute", "certify", "transmit"}:
        raise WriteError("unsupported")
    if agent._vocabulary is not None:
        items, property_names = agent._vocabulary.match(q)
    else:
        items = _matching(agent, q, agent._items)
        property_names = _matching(agent, q, agent._props)
    if _unresolved_subject(agent, q, items):
        return _response(agent, "clarify", "I could not identify every subject. Please check the names.",
                         dict(items=items, complete=False), [], ["unresolved_subject"])
    if "architect" in words and words & {"know", "knew", "seen", "receive", "received", "aware", "see"}:
        ensure(agent._perspective == "record", "unsupported")
        return _audience(agent)
    lines, ambiguous = _options(agent, q)
    if ambiguous or len(lines) > 2 or len(items) > 1:
        return _response(agent, "clarify", "Please select one subject or a pair of options.",
                         dict(items=items, options=lines, complete=False), [])
    ranking = {"recommend", "best", "choose", "prefer", "recommended"}
    if q.split().count("option") > len(lines) or (not lines and words & (ranking | {"prepare"})):
        # Only an unqualified ranking request may consider every option. An
        # unrecognized label must never select an unrelated review package.
        generic = {"which", "what", "option", "options", "the", "an", "is", "should", "would",
                   "could", "can", "do", "you", "we", "i", "to", "please", "of", "these", "one"}
        if not lines and words & ranking and words <= ranking | generic:
            return _recommend(agent, [])
        return _response(agent, "clarify", "Select an option available at this cutoff.",
                         dict(options=list(agent._lines), complete=False), [])
    if words & {"approved", "outstanding", "capture", "captured", "released", "directives", "requests",
                "remaining", "work", "pending", "duties", "obligations"}:
        return _approval(agent, items, lines)
    if words & (ranking | {"prepare"}):
        return _recommend(agent, lines)
    if lines:
        first = agent._previews[(lines[0],)] if len(lines) == 2 else agent._frames["base"]
        second = agent._previews[(lines[-1],)]
        delta, _, _, _ = agent._compare(first, second, "submitted", [])
        name = agent._label(lines[-1])
        prior = agent._label(lines[0]) if len(lines) == 2 else "issued base"
        explanation = f"{name} preview compared with {prior}. " + _delta(agent, delta)
        return _response(agent, "compare", explanation, delta, [delta["before"], delta["after"]])
    if "revise" in words:
        words.add("change")
        q += " change"
    conflicts = {"report", "conflicts", "conflict", "disagreements", "disagreement", "findings",
                 "issues", "compare", "summary"}
    if items and (words & {"change", "simulate", "draft", "flip"} or
                  not words & conflicts and words & {"impact", "affected", "affect", "reach", "uses", "share", "depends"}):
        return _impact(agent, items[0], q)
    properties = _properties(agent, q, items, property_names)
    if properties is None:
        return _response(agent, "clarify", "More than one property matches that name. Please use a property ID.",
                         dict(items=items, properties=property_names, complete=False), [])
    if len(words & {"base", "governing", "directed"}) > 1:
        return _response(agent, "clarify", "Select one design frame for the report.",
                         dict(items=items, properties=properties, complete=False), [])
    if _unknown_property(agent, question, items, property_names, properties):
        return _response(agent, "clarify", "I could not identify every requested property. "
                         "Please use the property names.",
                         dict(items=items, properties=properties, complete=False), [],
                         ["unresolved_property"])
    mode = "directed" if "directed" in words else "governing" if "governing" in words else "base"
    frame = agent._frames[mode]
    engine = agent._read(frame)
    prop = properties[0] if len(properties) == 1 else None
    trace = None
    if (items and prop and not words & (conflicts | {"gaps", "missing"})
            and words & {"which", "where", "what", "use", "used", "points", "linked"}):
        trace = engine.chain_trace(items[0], prop)
        if trace["sides"] and not trace["findings"] and not trace["ambiguous"]:
            values = []
            for side in trace["sides"]:
                reference = side["end"]
                values.append(f"{_value(agent, side['value'])} [{reference['source']} · {reference['context']}]")
            text = f"{agent._label(items[0])} · {prop.replace('_', ' ')} — " + ", ".join(values) + "."
            return _scoped_answer(agent, "trace", text, trace, items, properties)
    if not (items or properties or words & (conflicts | {"gaps", "missing", "directed", "governing"})):
        return _response(agent, "clarify", "Ask for a conflict report, an item trace, an option comparison, "
                         "a change to a shared detail or outstanding decisions.", {"complete": False}, [])
    if words & {"gaps", "missing"}:
        report = _property_reports(engine, items, properties, gaps=True)
        missing = [g.get("input", g) for g in report["gaps"]]
        text = "Inspect " + ", ".join(_place(agent, g) for g in missing) + "." if missing else (
            "No gap was established by this query.")
        return _scoped_answer(agent, "gaps", text, report, items, properties)
    report = (trace or engine.chain_trace(items[0], prop)) if items and prop else _property_reports(
        engine, items, properties)
    findings = report["findings"]
    summary = " ".join(_finding(agent, row) for row in findings[:10])
    warnings = []
    if not findings and report["comparisons"] and report["complete"] and not report["ambiguous"] and not report["gaps"]:
        summary = "No disagreement found among the recorded statements in this frame."
    elif not findings:
        summary = "The available evidence is inconclusive."
    if len(findings) > 10:
        summary += " Showing the first ten. The full structured report accompanies this answer."
        warnings.append("summary_only")
    if mode == "directed":
        summary += " This view includes projected requirements. Check issued evidence for capture."
    total = f"{len(findings)} {'disagreement' if len(findings) == 1 else 'disagreements'}."
    return _scoped_answer(agent, "report", total + " " + summary,
                          report, items, properties, warnings)
