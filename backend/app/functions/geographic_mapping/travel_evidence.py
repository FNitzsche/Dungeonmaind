"""Conservative source-text guards for the party journey (issue #80).

A timeline category or an LLM answer is not movement evidence. Keep these
checks map-local: NPC history can still be useful in the campaign timeline.
"""

import re

from app.functions.timeline.timeline_ai import occurring_clauses


HISTORICAL = re.compile(
    r"\b(?:flashbacks?|remember(?:s|ed|ing)?|recall(?:s|ed|ing)?|reminisc\w*|"
    r"previously|earlier|yesterday|last night|long ago|back then|used to|once upon|in the past|"
    r"last (?:session|year|month|week)|(?:years?|months?|weeks?) (?:ago|earlier|before))\b",
    re.IGNORECASE,
)
REPORTED_OR_ABORTED = re.compile(
    r"\b(?:said|says|told|heard|recounts?|recounted|cancel(?:led|ed|lation)?|"
    r"abort(?:ed)?|abandon(?:ed)?|turned back|turn back|"
    r"called off|gave up|give up|failed to|instead of)\b",
    re.IGNORECASE,
)
UNCERTAIN = re.compile(r"\b(?:maybe|perhaps|possibly|probably|apparently|supposedly|either|or)\b", re.I)
PRESENT_RESET = re.compile(r"^\s*(?:now\b|today\b|back (?:in|to) the present\b)", re.I)

_ACTION = (
    r"(?:travell?(?:ed|ing)?|travels?|go|goes|went|walk(?:s|ed|ing)?|"
    r"head(?:s|ed|ing)?|arriv(?:e[ds]?|ing)|reach(?:es|ed|ing)?|"
    r"enter(?:s|ed|ing)?|return(?:s|ed|ing)?|made|"
    r"leav(?:e[sd]?|ing)|left|depart(?:s|ed|ing)?|exit(?:s|ed|ing)?|"
    r"fle(?:e|es|eing|d)|escap(?:e[ds]?|ing)|cross(?:es|ed|ing)?)"
)
_ADVERBS = r"(?:(?:all|have|has|had|are|were|then|finally|eventually|already|just|now|quickly|slowly|immediately|together|onward)\s+){0,5}"
# Explicit party narration establishes the actor. Third-person "they" only
# inherits that actor after confirmed party movement; a travel label cannot
# identify an otherwise unknown NPC or group.
PARTY_ACTION = re.compile(
    rf"\b(?:we|you|the (?:party|group|adventurers|heroes))\s+{_ADVERBS}{_ACTION}\b",
    re.IGNORECASE,
)
IMPLICIT_PARTY_ACTION = re.compile(rf"\bthey\s+{_ADVERBS}{_ACTION}\b", re.I)
ACTOR_BOUNDARY = re.compile(
    rf"\s*(?:;|\b(?:and|but|while|then)\b)\s+(?="
    rf"(?:we|you|they|he|she|the (?:[\w'-]+\s+){{1,3}}|(?-i:[A-Z])[\w'-]+\s+)"
    rf"\s*{_ADVERBS}{_ACTION}\b)",
    re.IGNORECASE,
)


def party_movement_clauses(sentence: str, *, party_context: bool = False) -> list[str]:
    """Only present-play, affirmative movement attributed to party narration.

    Plans/negations use the timeline's existing clause guard. Retrospective,
    reported and aborted actions are rejected even if a travel label exists.
    Split explicit actor changes before binding any place names to movement.
    """
    if HISTORICAL.search(sentence) or REPORTED_OR_ABORTED.search(sentence) or UNCERTAIN.search(sentence):
        return []
    return [
        clause
        for part in ACTOR_BOUNDARY.split(sentence)
        for clause in occurring_clauses(part)
        if PARTY_ACTION.search(clause) or (party_context and IMPLICIT_PARTY_ACTION.search(clause))
    ]


def advance_historical_context(sentence: str, historical: bool) -> bool:
    """A flashback lasts until the transcript explicitly returns to the present."""
    if PRESENT_RESET.search(sentence):
        historical = False
    return historical or bool(HISTORICAL.search(sentence))


def party_context_after(sentence: str, known_party: bool) -> bool:
    """A final NPC clause cannot lend its following 'they' to the party."""
    last_part = ACTOR_BOUNDARY.split(sentence)[-1]
    return bool(party_movement_clauses(last_part, party_context=known_party))
