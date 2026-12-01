"""REST API router for a session's map: places, links, and the full graph.

Locations and edges are read from MapStore once POST /map/generate has run
for a session. Until then, the read endpoints fall back to resolving them
live from the in-memory timeline event list, so Places/Links lookups keep
working standalone without requiring generation first.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.mappers.map_mapper import map_edge_to_out, map_location_to_out
from app.api.mappers.timeline_mapper import timeline_event_to_out
from app.api.routers.players import _require_leader
from app.api.session_guard import resolve_for_write
from app.base_models.map_base_models import (
    MapConnectionRequest,
    MapDeleteResponse,
    MapEdgeListResponse,
    MapGenerateRequest,
    MapGenerateResponse,
    MapGraphResponse,
    MapLocationListResponse,
    MapLocationOut,
    MapMentionListResponse,
    MapMentionOut,
    MapMergeRequest,
    MapRelationshipTagRequest,
    MapRenameRequest,
    MapSplitRequest,
    MapTranscriptLineOut,
    MapTranscriptResponse,
)
from app.base_models.timeline_base_models import TimelineEventListResponse
from app.core.bus import bus
from app.domain.map_edge import MapEdge, MapEdgeRelationship, parse_relationship
from app.domain.map_location import MapLocation
from app.domain.map_store import map_store
from app.domain.models import Player as DomainPlayer
from app.domain.models import TimelineEvent
from app.domain.session_state import session_registry
from app.domain.timeline_store import timeline_store
from app.domain.transcript_store import transcript_store
from app.functions.geo.build_map import generate_map, infer_session_edges
from app.functions.geo.link_builder import build_edges
from app.functions.geo.map_overrides import (
    apply_map_overrides,
    load_session_overrides,
    next_location_id,
    record_added_connection,
    record_merge,
    record_removed_connection,
    record_rename,
    record_split,
)
from app.functions.geo.place_mentions import find_place_mentions
from app.functions.geo.place_resolver import resolve_locations

router = APIRouter()

# Relationships a DM can tag by hand; travel and proximity come from the timeline.
_TAGGABLE_RELATIONSHIPS = frozenset(
    {
        MapEdgeRelationship.near,
        MapEdgeRelationship.inside,
        MapEdgeRelationship.north_of,
        MapEdgeRelationship.east_of,
    }
)


async def _raw_session_graph(
    session_id: str,
) -> tuple[list[TimelineEvent], list[MapLocation], list[MapEdge]]:
    """Get a session's auto-generated map graph, before DM corrections.

    Prefers the locations and edges saved by /map/generate; falls back to
    resolving and inferring them live from the in-memory timeline.
    """
    events = await timeline_store.get_session_events(session_id)
    stored_locations = await map_store.get_locations(session_id)
    if stored_locations is not None:
        locations = stored_locations
        stored_edges = await map_store.get_edges(session_id)
        edges = (
            stored_edges
            if stored_edges is not None
            else build_edges(locations, events, session_id=session_id)
        )
        return events, locations, edges
    locations = resolve_locations(events, session_id=session_id)
    return events, locations, await infer_session_edges(session_id, locations, events)


async def _session_graph(
    session_id: str,
) -> tuple[list[TimelineEvent], list[MapLocation], list[MapEdge]]:
    """Get a session's map graph with map_overrides.json corrections applied."""
    events, locations, edges = await _raw_session_graph(session_id)
    locations, edges = apply_map_overrides(locations, edges, load_session_overrides(session_id))
    return events, locations, edges


async def _session_events_and_locations(
    session_id: str,
) -> tuple[list[TimelineEvent], list[MapLocation]]:
    """Get a session's events and its resolved map locations.

    Prefers the locations saved by /map/generate; falls back to resolving
    them live from the in-memory timeline event list if nothing has been
    generated yet for this session. DM corrections from map_overrides.json
    are applied on top of the auto-generated places.
    """
    events, locations, _ = await _session_graph(session_id)
    return events, locations


async def _session_edges(session_id: str) -> tuple[list[MapLocation], list[MapEdge]]:
    """Get a session's resolved locations and inferred edges.

    Prefers the edges saved by /map/generate; falls back to inferring them
    live from the resolved locations if nothing has been generated yet.
    DM corrections from map_overrides.json are applied on top of the
    auto-generated links.
    """
    session_id = session_registry.resolve(session_id)
    _, locations, edges = await _session_graph(session_id)
    return locations, edges


def _graph_response(
    session_id: str, locations: list[MapLocation], edges: list[MapEdge]
) -> MapGraphResponse:
    return MapGraphResponse(
        session_id=session_id,
        locations=[map_location_to_out(location) for location in locations],
        edges=[map_edge_to_out(edge) for edge in edges],
    )


async def _broadcast_map(
    session_id: str, locations: list[MapLocation], edges: list[MapEdge]
) -> MapGraphResponse:
    """Return the graph and push it to every connected player browser."""
    graph = _graph_response(session_id, locations, edges)
    await bus.publish({'type': 'map_updated', **graph.model_dump(mode='json')})
    return graph


def _require_place(locations: list[MapLocation], location_id: str) -> MapLocation:
    for location in locations:
        if location.id == location_id:
            return location
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail='Location not found')


@router.get('/locations', response_model=MapLocationListResponse)
async def list_locations(
    session_id: str = Query('default', description='Session identifier'),
) -> MapLocationListResponse:
    """List resolved map places for a session.

    Normalizes, dedupes, and alias-merges location_entities from the
    session's ordered timeline events. Reads MapStore when a map has been
    generated, otherwise resolves places live from the timeline.

    Args:
        session_id: Session identifier (default 'default').

    Returns:
        MapLocationListResponse with one MapLocationOut per resolved place.
    """
    session_id = session_registry.resolve(session_id)
    _, locations = await _session_events_and_locations(session_id)
    return MapLocationListResponse(
        session_id=session_id,
        locations=[map_location_to_out(location) for location in locations],
        total=len(locations),
    )


@router.get('/locations/{location_id}/events', response_model=TimelineEventListResponse)
async def list_location_events(
    location_id: str, session_id: str = Query('default', description='Session identifier')
) -> TimelineEventListResponse:
    """List timeline events linked to a resolved map place.

    Reads event_ids already stored on the MapLocation and fetches those
    TimelineEvents. Does not re-scan location names. Events recorded in an
    earlier session are included when the stored place lists them, so a
    tavern visited again in a later session still returns every visit.

    Args:
        location_id: Resolved place id (loc_1, loc_2, ...).
        session_id: Session identifier (default 'default').

    Returns:
        TimelineEventListResponse for the linked events.

    Raises:
        HTTPException 404: If the location is not found in the session.
    """
    session_id = session_registry.resolve(session_id)
    events, locations = await _session_events_and_locations(session_id)
    location = next((item for item in locations if item.id == location_id), None)
    if location is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail='Location not found')

    events_by_id = {event.id: event for event in events}
    linked: list[TimelineEvent] = []
    for event_id in location.event_ids:
        event = events_by_id.get(event_id)
        if event is None:
            event = await timeline_store.get_event(event_id)
        if event is not None:
            linked.append(event)
    return TimelineEventListResponse(
        session_id=session_id,
        events=[timeline_event_to_out(event) for event in linked],
        total=len(linked),
    )


@router.get('/locations/{location_id}/mentions', response_model=MapMentionListResponse)
async def list_location_mentions(
    location_id: str, session_id: str = Query('default', description='Session identifier')
) -> MapMentionListResponse:
    """List the moments in the recording where a place was mentioned.

    Scans transcript.json segments for the place's name and aliases (after
    DM renames and merges, so old spoken names still count). When no line
    names it, the timestamps of the timeline events linked to the place are
    returned instead. Used to jump the recording to a place on click.

    Args:
        location_id: Resolved place id (loc_1, loc_2, ...).
        session_id: Session identifier (default 'default').

    Returns:
        MapMentionListResponse with mentions ordered by start time.

    Raises:
        HTTPException 404: If the location is not found in the session.
    """
    session_id = session_registry.resolve(session_id)
    events, locations = await _session_events_and_locations(session_id)
    location = next((item for item in locations if item.id == location_id), None)
    if location is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail='Location not found')

    mentions = [
        MapMentionOut(
            start=segment.start, end=segment.end, text=segment.text, speaker=segment.speaker
        )
        for segment in await transcript_store.get_segments(session_id)
        if any(
            mention.location_id == location_id
            for mention in find_place_mentions(segment.text, locations)
        )
    ]
    if not mentions:
        events_by_id = {event.id: event for event in events}
        for event_id in location.event_ids:
            event = events_by_id.get(event_id)
            if event is not None:
                mentions.append(
                    MapMentionOut(
                        start=event.timestamp,
                        end=event.timestamp,
                        text=event.title,
                        speaker=event.speaker_name or 'unknown',
                        source='event',
                    )
                )
    mentions.sort(key=lambda item: item.start)
    return MapMentionListResponse(
        session_id=session_id, location_id=location_id, mentions=mentions, total=len(mentions)
    )


@router.get('/events/{event_id}/location', response_model=MapLocationOut)
async def get_event_location(
    event_id: str, session_id: str = Query('default', description='Session identifier')
) -> MapLocationOut:
    """Find the resolved map place linked to a timeline event.

    Reverse of GET /locations/{location_id}/events: scans resolved
    locations for the first whose event_ids contains this event.

    Args:
        event_id: Timeline event id (evt_4, ...).
        session_id: Session identifier (default 'default').

    Returns:
        MapLocationOut for the matching place.

    Raises:
        HTTPException 404: If no location lists this event.
    """
    session_id = session_registry.resolve(session_id)
    _, locations = await _session_events_and_locations(session_id)
    location = next((item for item in locations if event_id in item.event_ids), None)
    if location is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail='Location not found')
    return map_location_to_out(location)


@router.get('/events/{event_id}/locations', response_model=MapLocationListResponse)
async def list_event_locations(
    event_id: str, session_id: str = Query('default', description='Session identifier')
) -> MapLocationListResponse:
    """List resolved map places linked to a timeline event.

    Reverse of GET /locations/{location_id}/events: returns every location
    whose event_ids contains this event.

    Args:
        event_id: Timeline event id (evt_4, ...).
        session_id: Session identifier (default 'default').

    Returns:
        MapLocationListResponse with the matching places.

    Raises:
        HTTPException 404: If no location lists this event.
    """
    session_id = session_registry.resolve(session_id)
    _, locations = await _session_events_and_locations(session_id)
    matched = [item for item in locations if event_id in item.event_ids]
    if not matched:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail='Location not found')
    return MapLocationListResponse(
        session_id=session_id,
        locations=[map_location_to_out(item) for item in matched],
        total=len(matched),
    )


@router.get('/edges', response_model=MapEdgeListResponse)
async def list_edges(
    session_id: str = Query('default', description='Session identifier'),
) -> MapEdgeListResponse:
    """List inferred spatial links for a session.

    Resolves the session's places, then infers the travel and proximity
    edges between them from the ordered timeline. Reads MapStore when a map
    has been generated, otherwise infers links live from the timeline.

    Args:
        session_id: Session identifier (default 'default').

    Returns:
        MapEdgeListResponse with one MapEdgeOut per inferred link.
    """
    session_id = session_registry.resolve(session_id)
    _, edges = await _session_edges(session_id)
    return MapEdgeListResponse(
        session_id=session_id, edges=[map_edge_to_out(edge) for edge in edges], total=len(edges)
    )


@router.get('/locations/{location_id}/edges', response_model=MapEdgeListResponse)
async def list_location_edges(
    location_id: str, session_id: str = Query('default', description='Session identifier')
) -> MapEdgeListResponse:
    """List the inferred links that touch one resolved place.

    Returns every edge whose source or destination is this location, so the
    frontend can highlight the connections into and out of a single pin.

    Args:
        location_id: Resolved place id (loc_1, loc_2, ...).
        session_id: Session identifier (default 'default').

    Returns:
        MapEdgeListResponse with the edges touching this location (possibly
        empty if the place has no inferred links).

    Raises:
        HTTPException 404: If the location is not found in the session.
    """
    session_id = session_registry.resolve(session_id)
    locations, edges = await _session_edges(session_id)
    if not any(item.id == location_id for item in locations):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail='Location not found')

    touching = [
        edge for edge in edges if location_id in (edge.from_location_id, edge.to_location_id)
    ]
    return MapEdgeListResponse(
        session_id=session_id,
        edges=[map_edge_to_out(edge) for edge in touching],
        total=len(touching),
    )


@router.post('/generate', response_model=MapGenerateResponse)
async def generate_session_map(
    req: MapGenerateRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGenerateResponse:
    """Rebuild a session's map from the timeline, then reapply DM overrides.

    Leader-only. Other players may view the saved map but cannot regenerate it.

    Ignores any previously saved graph. Places and links are inferred
    again from the current timeline, map_overrides.json corrections for
    this session are applied, and the result is saved to MapStore.

    Args:
        req: MapGenerateRequest with the session_id to generate.

    Returns:
        MapGenerateResponse with the counts and full contents of the
        generated graph.
    """
    session_id = resolve_for_write(req.session_id)
    locations, edges = await generate_map(session_id)
    await _broadcast_map(session_id, locations, edges)
    return MapGenerateResponse(
        session_id=session_id,
        locations_generated=len(locations),
        edges_generated=len(edges),
        locations=[map_location_to_out(location) for location in locations],
        edges=[map_edge_to_out(edge) for edge in edges],
    )


@router.get('', response_model=MapGraphResponse)
async def get_map(
    session_id: str = Query('default', description='Session identifier'),
) -> MapGraphResponse:
    """Get the full map graph for a session.

    Returns the locations and edges saved by POST /map/generate; falls back
    to resolving them live if nothing has been generated yet for this
    session.

    Args:
        session_id: Session identifier (default 'default').

    Returns:
        MapGraphResponse with the session's locations and edges.
    """
    session_id = session_registry.resolve(session_id)
    locations, edges = await _session_edges(session_id)
    return _graph_response(session_id, locations, edges)


@router.get('/transcript', response_model=MapTranscriptResponse)
async def list_transcript(
    session_id: str = Query('default', description='Session identifier'),
) -> MapTranscriptResponse:
    """List a session's transcript lines with the places each line names.

    Lets the DM pick a line to tag a spatial relationship on. Place names
    are matched against the session's places after DM corrections, so a
    renamed place still matches its old spoken name.

    Args:
        session_id: Session identifier (default 'default').

    Returns:
        MapTranscriptResponse with one line per transcript segment.
    """
    session_id = session_registry.resolve(session_id)
    _, locations = await _session_events_and_locations(session_id)
    segments = await transcript_store.get_segments(session_id)
    lines = [
        MapTranscriptLineOut(
            start=segment.start,
            end=segment.end,
            text=segment.text,
            speaker=segment.speaker,
            location_ids=list(
                dict.fromkeys(
                    mention.location_id for mention in find_place_mentions(segment.text, locations)
                )
            ),
        )
        for segment in segments
    ]
    return MapTranscriptResponse(session_id=session_id, lines=lines, total=len(lines))


async def _validated_tag(req: MapRelationshipTagRequest) -> str:
    """Check a relationship tag against the session's places.

    Returns:
        The resolved session id.

    Raises:
        HTTPException 409: If the key is not the session the backend is running.
        HTTPException 422: If the relationship is not taggable or both ends
            are the same place.
        HTTPException 404: If either place is not on the session map.
    """
    parsed = parse_relationship(req.relationship)
    if parsed is None or parsed[0] not in _TAGGABLE_RELATIONSHIPS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='Relationship must be near, inside, north_of, south_of, east_of or west_of',
        )
    if req.from_location_id == req.to_location_id:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail='A place cannot relate to itself'
        )
    session_id = resolve_for_write(req.session_id)
    _, locations = await _session_events_and_locations(session_id)
    known = {location.id for location in locations}
    if req.from_location_id not in known or req.to_location_id not in known:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail='Location not found')
    return session_id


@router.post('/overrides/rename', response_model=MapGraphResponse)
async def rename_map_location(
    req: MapRenameRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGraphResponse:
    """Rename a place. Leader-only, and only in the session the backend is running.

    Stored in map_overrides.json and reapplied on regenerate.

    Raises:
        HTTPException 409: If the key is not the active session.
    """
    session_id = resolve_for_write(req.session_id)
    name = req.canonical_name.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail='Name is required')
    locations, edges = await _session_edges(session_id)
    _require_place(locations, req.location_id)
    record_rename(session_id, req.location_id, name)
    locations, edges = await _session_edges(session_id)
    return await _broadcast_map(session_id, locations, edges)


@router.post('/overrides/merge', response_model=MapGraphResponse)
async def merge_map_locations(
    req: MapMergeRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGraphResponse:
    """Fold source places into a surviving target. Leader-only."""
    session_id = resolve_for_write(req.session_id)
    locations, edges = await _session_edges(session_id)
    _require_place(locations, req.target_location_id)
    sources = [item.strip() for item in req.source_location_ids if item and item.strip()]
    sources = [item for item in sources if item != req.target_location_id]
    if not sources:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail='Choose a place to merge')
    for source_id in sources:
        _require_place(locations, source_id)
    record_merge(session_id, sources, req.target_location_id)
    locations, edges = await _session_edges(session_id)
    return await _broadcast_map(session_id, locations, edges)


@router.post('/overrides/split', response_model=MapGraphResponse)
async def split_map_location(
    req: MapSplitRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGraphResponse:
    """Carve a new place out of an existing one. Leader-only."""
    session_id = resolve_for_write(req.session_id)
    name = req.canonical_name.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail='Name is required')
    locations, edges = await _session_edges(session_id)
    source = _require_place(locations, req.source_location_id)
    overrides = load_session_overrides(session_id)
    new_id = (req.new_location_id or '').strip() or next_location_id(locations, overrides)
    event_ids = [item for item in req.event_ids if item in source.event_ids]
    record_split(session_id, req.source_location_id, new_id, name, event_ids=event_ids)
    locations, edges = await _session_edges(session_id)
    return await _broadcast_map(session_id, locations, edges)


@router.post('/overrides/connect', response_model=MapGraphResponse)
async def connect_map_locations(
    req: MapConnectionRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGraphResponse:
    """Add a link between two places. Leader-only."""
    session_id = resolve_for_write(req.session_id)
    if req.from_location_id == req.to_location_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail='Choose two different places')
    locations, edges = await _session_edges(session_id)
    _require_place(locations, req.from_location_id)
    _require_place(locations, req.to_location_id)
    record_added_connection(
        session_id, req.from_location_id, req.to_location_id, req.relationship or 'travel'
    )
    locations, edges = await _session_edges(session_id)
    return await _broadcast_map(session_id, locations, edges)


@router.post('/overrides/disconnect', response_model=MapGraphResponse)
async def disconnect_map_locations(
    req: MapConnectionRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGraphResponse:
    """Remove a link between two places. Leader-only."""
    session_id = resolve_for_write(req.session_id)
    locations, edges = await _session_edges(session_id)
    _require_place(locations, req.from_location_id)
    _require_place(locations, req.to_location_id)
    record_removed_connection(
        session_id, req.from_location_id, req.to_location_id, req.relationship
    )
    locations, edges = await _session_edges(session_id)
    return await _broadcast_map(session_id, locations, edges)


@router.post('/relationships', response_model=MapGraphResponse)
async def tag_relationship(
    req: MapRelationshipTagRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGraphResponse:
    """Tag a spatial relationship between two places by hand (Leader only).

    Saved in map_overrides.json as an added connection, together with the
    transcript line it was tagged on, so it survives regenerate.

    Args:
        req: The places, relationship and optional transcript line.

    Returns:
        MapGraphResponse with the session's updated graph.
    """
    session_id = await _validated_tag(req)
    record_added_connection(
        session_id,
        req.from_location_id,
        req.to_location_id,
        req.relationship,
        segment_start=req.segment_start,
    )
    locations, edges = await _session_edges(session_id)
    return await _broadcast_map(session_id, locations, edges)


@router.delete('/relationships', response_model=MapGraphResponse)
async def untag_relationship(
    req: MapRelationshipTagRequest, _leader: DomainPlayer = Depends(_require_leader)
) -> MapGraphResponse:
    """Remove a spatial relationship between two places (Leader only).

    Removes a hand-tagged relationship and also hides a matching one that
    was read automatically from the transcript.

    Args:
        req: The places and relationship to remove.

    Returns:
        MapGraphResponse with the session's updated graph.
    """
    session_id = await _validated_tag(req)
    record_removed_connection(
        session_id, req.from_location_id, req.to_location_id, req.relationship
    )
    locations, edges = await _session_edges(session_id)
    return await _broadcast_map(session_id, locations, edges)


@router.delete('', response_model=MapDeleteResponse)
async def delete_map(
    session_id: str = Query('default', description='Session identifier'),
    _leader: DomainPlayer = Depends(_require_leader),
) -> MapDeleteResponse:
    """Clear a session's saved map. Leader-only.

    Args:
        session_id: Session identifier (default 'default').

    Returns:
        MapDeleteResponse indicating whether a saved map was removed.
    """
    session_id = resolve_for_write(session_id)
    deleted = await map_store.clear_session(session_id)
    locations, edges = await _session_edges(session_id)
    await _broadcast_map(session_id, locations, edges)
    return MapDeleteResponse(deleted=deleted, session_id=session_id)
