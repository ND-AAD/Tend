"""Resolve Tend's bounded question forms against the agent's visible vocabulary."""

from __future__ import annotations

import re

from attedra_ref.agent import CoordinationAgent
from attedra_ref.agent_protocol import PROFILE


def _clarify(kind):
    return dict(
        profile=PROFILE,
        intent="clarify",
        answer=f"Please use one complete {kind} ID or label available at this cutoff.",
        complete=False,
        warnings=[f"unresolved_{kind}"],
        frames=[],
        data={"complete": False},
        citations=[],
    )


def _name(text):
    # Preserve punctuation within IDs. In particular, 'sync-99' is not 'sync'.
    return " ".join(text.casefold().split()).rstrip("?!.").strip()


class TendAgent(CoordinationAgent):
    """Keep explicit Tend names from becoming unfiltered Attedra queries."""

    def ask(self, question):
        if not isinstance(question, str) or not 0 < len(question) <= 4096:
            return super().ask(question)
        text = _name(question)
        ids = re.findall(r"\b(?:pr|issue):[^\s,;?!()]+", text)
        value = re.fullmatch(r"(?:what|which) (.+?) (?:is|are) (.+)", text)
        subject = re.fullmatch(
            r"(?:what (?:is|are) (?:the )?.+? (?:of|for)|what depends on|show work for) (.+)", text
        )
        conflict = re.fullmatch(
            r"(.*\b(?:conflicts?|disagreements?)(?: are there)?) "
            r"(?:involves?|involving|concerning|affect|at|for|on) (.+)", text
        )
        prepare = re.search(r"\b(prepare|recommend|choose|prefer)\b *:? *(.*)", text)
        if not (ids or value or subject or conflict or prepare):
            return super().ask(question)

        # The menu is already restricted to this participant, cutoff and grant.
        # Never consult all project labels to resolve a hidden subject.
        menu = self.menu()
        if "error" in menu:
            return dict(menu, answer=menu["error"]["message"])
        items = {k.removeprefix("item:") for k in menu["focus"] if k.startswith("item:")}
        if ids and not {_name(ref) for ref in ids} <= {_name(item) for item in items}:
            return _clarify("subject")
        names = {_name(alias) for item in items for alias in (item, menu["labels"][item])}
        properties = {
            _name(k.removeprefix("property:").replace("_", " "))
            for k in menu["focus"] if k.startswith("property:")
        }
        if value and value[1] in properties and value[2] not in names:
            return _clarify("subject")
        if subject and subject[1] not in names:
            return _clarify("subject")
        if conflict and conflict[2] in names:
            # The generic planner treats "involve" as a property list marker.
            question = f"{conflict[1]} at {conflict[2]}"
        elif conflict and not any(f" {prop} " in f" {conflict[2]} " for prop in properties):
            return _clarify("subject")
        # An unqualified ranking question may consider all options. Preparing
        # a draft always requires an explicit, complete option name.
        if prepare and (prepare[1] == "prepare" or prepare[2]):
            options = {k.removeprefix("option:") for k in menu["frames"] if k.startswith("option:")}
            aliases = {_name(alias) for option in options for alias in (option, menu["labels"][option])}
            if prepare[2] not in aliases and prepare[2].removeprefix("option ") not in aliases:
                return _clarify("option")
        return super().ask(question)
