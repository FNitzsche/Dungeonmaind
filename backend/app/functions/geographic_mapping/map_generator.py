"""Build the campaign map from the timeline (Release 3, issue #48).

Pipeline:

    timeline events (locations, timestamps, category)
        -> canonical place names          (alias map)
        -> nodes
        -> transcript sentences around each event that mention 2+ of its places
                                          (map_sources)
        -> stated relations               (spatial_relation_extractor)
        -> journey edges                  (explicit, source-confirmed party movement)
        -> MapData

The timeline has already decided what is a place - with exact-span checks and
filters for speaker names, time phrases and non-places - so nothing here
detects locations. Journey edges carry most of the map: real sessions describe
where the party goes far more often than how places sit relative to each other.
"""

import re
from datetime import datetime, timezone
from itertools import chain
from typing import Iterable

from app.base_models.map_models import (
    LocationKind,
    MapData,
    MapEdge,
    MapNode,
    SpatialRelation,
    make_edge_id,
    make_node_id,
)
from app.functions.geographic_mapping.map_sources import (
    collect_candidates,
    is_travel_event,
    load_timeline_events,
    load_transcript_documents,
    segments_from_documents,
)
from app.functions.geographic_mapping.spatial_relation_extractor import (
    INVERSE,
    extract_relations,
    travel_endpoints,
)
from app.functions.geographic_mapping.travel_evidence import (
    REPORTED_OR_ABORTED, advance_historical_context, party_context_after,
)
from app.functions.timeline.timeline_ai import transcript_sentences


DETERMINERS = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)

# Relations that describe where places are, as opposed to movement between them.
STATIC_RELATIONS = set(INVERSE) | {
    SpatialRelation.near,
    SpatialRelation.connected_to,
}


def _generic_location_words() -> set[str]:
    # The timeline module imports sentence-transformers at load time, so it is
    # only imported when a real generation runs, never by tests of this module.
    from app.functions.timeline.timeline_generator import GENERIC_LOCATION_WORDS

    return set(GENERIC_LOCATION_WORDS)


def location_kind(name: str, generic_words: set[str]) -> LocationKind:
    """
    Named if any word after the article is capitalised ("the Greyspine Mines"),
    generic otherwise - and always generic when the whole name is a generic
    place word, so a sentence-initial "Tavern" is not taken for a proper name.
    """

    core = DETERMINERS.sub("", name.strip())

    if core.casefold() in generic_words:
        return LocationKind.generic

    if any(word[:1].isupper() for word in core.split()):
        return LocationKind.named

    return LocationKind.generic


def build_alias_map(
    names: Iterable[str],
    generic_words: set[str],
    transcript_texts: Iterable[str] = (),
) -> dict[str, str]:
    """
    Map surface forms onto a canonical place name.

    A generic form is absorbed into a named one that contains it, so "the
    castle" merges into "Castle Ravenwatch" instead of becoming its own node.
    Deterministic on purpose: asking a model to cluster names produced
    containment errors ("the central ring" merged into "Kraghammer").
    """

    unique = {name.strip() for name in names if name and name.strip()}

    named = sorted(
        (n for n in unique if location_kind(n, generic_words) == LocationKind.named),
        key=lambda name: (-len(name), name),
    )

    alias_of: dict[str, str] = {}
    spaced: dict[str, list[str]] = {}
    for name in named:
        words = name.split()
        if len(words) > 1 and all(word.isalpha() and word[0].isupper() for word in words):
            spaced.setdefault("".join(words).casefold(), []).append(name)

    # ASR can write a proper name as one word. Use only spellings present in
    # the source, and only when they match a single established multiword name.
    joined = {key: names[0] for key, names in spaced.items() if len(names) == 1}
    alias_of.update(
        {name: joined[name.casefold()] for name in unique if name.casefold() in joined}
    )
    if joined:
        pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, joined)) + r")\b", re.IGNORECASE)
        for text in transcript_texts:
            for match in pattern.finditer(text):
                spelling = match.group()
                if spelling[0].isupper():
                    alias_of[spelling] = joined[spelling.casefold()]

    for candidate in unique:
        if candidate in named or candidate in alias_of:
            continue

        core = DETERMINERS.sub("", candidate).casefold()

        for full in named:
            if re.search(rf"\b{re.escape(core)}\b", full.casefold()):
                alias_of[candidate] = full
                break

    return alias_of


def _event_text(event) -> str:
    segments = getattr(event, "source_segments", None) or []
    return " ".join(segment.text for segment in segments) or event.description


def _same_spot(a: str, b: str) -> bool:
    """True when one name sits inside the other as whole words."""

    shorter, longer = sorted((a, b), key=len)
    return bool(re.search(rf"\b{re.escape(shorter)}\b", longer))



def _endpoint_names(names: list[str]) -> list[str]:
    """Drop longer ASR variants when the same spot has a shorter name."""
    return [name for name in dict.fromkeys(names) if not any(
        len(other) < len(name) and _same_spot(name.casefold(), other.casefold())
        for other in names
    )]


def _fact_key(source: str, relation: SpatialRelation, target: str) -> tuple:
    """
    One key per fact however it was phrased: "A north_of B" and "B south_of A"
    are the same fact, as are "A near B" and "B near A". Movement keeps its
    direction. Used only for merging - edges keep their first phrasing.
    """

    if relation in STATIC_RELATIONS and source > target:
        return target, INVERSE.get(relation, relation), source

    return source, relation, target


def generate_map(
    events: list | None = None,
    documents: list | None = None,
    relation_llm=None,
    generic_words: set[str] | None = None,
) -> MapData:
    """
    Build the map from the stored timeline and transcript.

    Every argument is a seam: tests pass events, transcript documents, a fake
    relation validator and the generic-word set so the pipeline runs offline.
    """

    if events is None:
        events = load_timeline_events()

    generated_at = datetime.now(timezone.utc).isoformat()
    located = [event for event in events if getattr(event, "locations", None)]

    if not located:
        return MapData(source_segment_count=len(events), generated_at=generated_at)

    if documents is None:
        documents = load_transcript_documents()

    if generic_words is None:
        generic_words = _generic_location_words()

    segments = segments_from_documents(documents)
    alias_of = build_alias_map(
        (place for event in located for place in event.locations),
        generic_words,
        chain(
            (segment.text for segment in segments),
            (
                source.text
                for event in located
                for source in getattr(event, "source_segments", None) or []
            ),
        ),
    )

    def canonical(name: str) -> str:
        return alias_of.get(name.strip(), name.strip())

    # ---- nodes -------------------------------------------------------
    nodes: dict[str, MapNode] = {}
    aliases: dict[str, list[str]] = {}
    for spelling, name in sorted(alias_of.items()):
        aliases.setdefault(name, []).append(spelling)

    for event in sorted(located, key=lambda e: e.start_time):
        for name in dict.fromkeys(canonical(raw) for raw in event.locations):
            node_id = make_node_id(name)
            node = nodes.get(node_id)

            if node is None:
                nodes[node_id] = MapNode(
                    id=node_id,
                    name=name,
                    kind=location_kind(name, generic_words),
                    first_seen=event.start_time,
                    last_seen=max(event.start_time, event.end_time),
                    source_event_ids=[event.id],
                )
            else:
                node.mentions += 1
                node.last_seen = max(node.last_seen, event.end_time)
                node.source_event_ids.append(event.id)

    for node in nodes.values():
        node.aliases = aliases.get(node.name, [])

    # ---- edges: stated relations ---------------------------------------
    candidates = collect_candidates(located, segments, canonical, aliases)

    found = extract_relations(
        {index: (c.text, c.places) for index, c in enumerate(candidates)},
        llm=relation_llm,
        # Neighbour windows find static facts, not party movement. Routes below
        # must come from the travel event's own source, never its neighbours.
        travel=set(),
    )

    facts: dict[tuple, MapEdge] = {}

    for index, relations in sorted(found.items()):
        candidate = candidates[index]

        for source_name, relation, target_name in relations:
            source_id = make_node_id(canonical(source_name))
            target_id = make_node_id(canonical(target_name))

            if source_id == target_id or {source_id, target_id} - nodes.keys():
                continue

            key = _fact_key(source_id, relation, target_id)

            if key in facts:
                facts[key].count += 1
                facts[key].source_event_ids.extend(candidate.event_ids)
                continue

            facts[key] = MapEdge(
                id=make_edge_id(source_id, relation, target_id),
                source=source_id,
                target=target_id,
                relation=relation,
                evidence=candidate.text[:2000],
                timestamp=candidate.timestamp,
                source_event_ids=candidate.event_ids.copy(),
            )

    # Conflicting descriptions of one pair (north_of here, inside there): keep
    # the most repeated, then the earliest.
    by_pair: dict[frozenset, list[MapEdge]] = {}
    for edge in facts.values():
        if edge.relation in STATIC_RELATIONS:
            by_pair.setdefault(frozenset((edge.source, edge.target)), []).append(edge)

    dropped = {
        edge.id
        for group in by_pair.values() if len(group) > 1
        for edge in group
        if edge is not max(group, key=lambda e: (e.count, -e.timestamp))
    }

    edges: dict[str, MapEdge] = {
        edge.id: edge for edge in facts.values() if edge.id not in dropped
    }

    # ---- edges: source-confirmed party journeys (issue #80) ---------------
    # An arrival is not an implicit departure for the next travel event. Keep
    # only an explicit, unconsumed departure for split departure/arrival text.
    pending_departure: tuple[str, str, str] | None = None
    seen_trips: set[tuple] = set()
    historical_context = False
    party_context = False

    def record_trip(source_id, target_id, evidence, timestamp, event_ids, occurrence):
        if source_id == target_id or {source_id, target_id} - nodes.keys():
            return
        if occurrence in seen_trips:
            return
        seen_trips.add(occurrence)
        edge_id = make_edge_id(source_id, SpatialRelation.travelled_to, target_id)
        if edge_id in edges:
            edges[edge_id].count += 1
            edges[edge_id].source_event_ids.extend(event_ids)
        else:
            edges[edge_id] = MapEdge(
                id=edge_id, source=source_id, target=target_id,
                relation=SpatialRelation.travelled_to,
                evidence=evidence[:2000], timestamp=timestamp,
                source_event_ids=event_ids,
            )

    for event in sorted(events, key=lambda e: e.start_time):
        event_names = list(dict.fromkeys(canonical(place) for place in event.locations))
        places = list(event_names)
        for name in event_names:
            places.extend(aliases.get(name, []))
        # A generated summary is not transcript evidence. Prefer attached
        # transcript segments; fall back only to overlapping original documents.
        sources = getattr(event, "source_segments", None) or []
        if sources:
            text = " ".join(source.text for source in sources)
        else:
            text = " ".join(segment.text for segment in segments
                            if segment.start <= event.end_time
                            and segment.end >= event.start_time)
        # Non-travel source can open/close a flashback or cancel a pending leg.
        if not text and not is_travel_event(event):
            text = _event_text(event)
        if not text and is_travel_event(event):
            pending_departure = None
            party_context = False
        for sentence in transcript_sentences(text):
            historical_context = advance_historical_context(sentence, historical_context)
            if historical_context or REPORTED_OR_ABORTED.search(sentence):
                pending_departure = None
                party_context = False
                continue
            if not is_travel_event(event):
                continue
            endpoints = list(travel_endpoints(sentence, places, party_context=party_context))
            if not endpoints:
                pending_departure = None
                party_context = False
                continue
            party_context = True
            for origins, destinations in endpoints:
                origins = _endpoint_names([canonical(name) for name in origins])
                destinations = _endpoint_names([canonical(name) for name in destinations])
                # Multiple alternatives are ambiguous. Never choose an endpoint
                # simply because it was the first/last place mentioned.
                if len(origins) > 1 or len(destinations) > 1:
                    pending_departure = None
                    continue
                if origins and destinations:
                    source_id, target_id = make_node_id(origins[0]), make_node_id(destinations[0])
                    event_ids = [event.id]
                    evidence = sentence
                    if pending_departure and pending_departure[0] == source_id:
                        event_ids.insert(0, pending_departure[2])
                        evidence = pending_departure[1] + " " + sentence
                    record_trip(source_id, target_id, evidence, event.start_time, event_ids,
                                (source_id, target_id, sentence, event.start_time))
                    pending_departure = None
                elif origins:
                    pending_departure = (make_node_id(origins[0]), sentence, event.id)
                elif destinations:
                    if pending_departure:
                        source_id, departure, source_event_id = pending_departure
                        target_id = make_node_id(destinations[0])
                        record_trip(source_id, target_id, departure + " " + sentence,
                                    event.start_time, [source_event_id, event.id],
                                    (source_id, target_id, sentence, event.start_time))
                    pending_departure = None

            party_context = party_context_after(sentence, party_context)
            if not party_context:
                pending_departure = None

    for item in chain(nodes.values(), edges.values()):
        item.source_event_ids = sorted(set(item.source_event_ids))

    return MapData(
        nodes=sorted(nodes.values(), key=lambda node: (-node.mentions, node.name)),
        edges=sorted(edges.values(), key=lambda edge: edge.timestamp),
        source_segment_count=len(events),
        generated_at=generated_at,
    )
