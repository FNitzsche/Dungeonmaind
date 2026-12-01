"""REST API router for exporting, importing, and managing saved sessions."""

import logging
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status

from app.api.mappers.player_mapper import player_to_out
from app.api.session_guard import resolve_for_write
from app.base_models.export_import_models import (
    Campaigns,
    DeleteRequest,
    ExportRequest,
    ImportRequest,
    RenameRequest,
    Sessions,
)
from app.base_models.schemas import PlayerOut
from app.core.bus import bus
from app.core.config import settings
from app.domain.session_state import LEGACY_TRANSCRIPT_UID, session_registry
from app.domain.store import store
from app.functions.embedding.embedding_model import retag_transcriptions
from app.functions.export_import.delete_session import delete_folder
from app.functions.export_import.export_session import (
    copy_chroma_db,
    export_group_to_json,
    export_settings_to_json,
    rename_folder,
)
from app.functions.export_import.import_session import (
    load_groups_from_json,
    load_settings_from_json,
    replace_chroma_db,
)
from app.functions.export_import.session_files import (
    SessionFileError,
    SessionFiles,
    apply_session_files,
    build_session_id,
    read_session_files,
    save_session_folder,
)

router = APIRouter()

logger = logging.getLogger(__name__)


def _bind_saved_transcriptions(session_files: SessionFiles, session_id: str) -> None:
    """Make the restored database copy's own chunks belong to this session.

    Two kinds of save need this. One made before Release 4 carries no session
    uid, and its chunks are tagged with the placeholder uid; one saved a second
    time under another name carries a uid that now belongs to the other
    session. In both cases only the chunks listed in this session's own
    transcript.json are re-tagged, so the rest of the copied database, which
    belongs to other sessions, is left exactly as it is.

    Nothing is deleted, and a failure here only costs retrieval for this one
    session, so it is logged instead of failing the import.

    Args:
        session_files: The files read from the saved session folder.
        session_id: Key of the session that was just loaded.
    """
    texts = [segment.text for segment in session_files.segments]
    if not texts:
        if session_files.session_uid is None:
            logger.warning(
                'Session %s was saved before transcripts were stored per session, so its '
                'recordings cannot be attributed to it. Questions and Generate Events will '
                'find nothing for it until it is recorded again.',
                session_id,
            )
        return

    source_uid = session_files.session_uid or LEGACY_TRANSCRIPT_UID
    target_uid = session_registry.uid_for(session_id)
    if source_uid == target_uid:
        return

    try:
        moved = retag_transcriptions(texts, from_uid=source_uid, to_uid=target_uid)
    except Exception as exc:
        logger.warning('Could not attach the transcript of %s to it: %s', session_id, exc)
        return
    logger.info('Attached %s transcript chunks to session %s', moved, session_id)


# Have to add error handling and finish the import stuff

SAVED_SESSIONS_DIR = os.path.join(settings.backend_root_path, 'data', 'SavedSessions')
DATA_DIR = os.path.join(settings.backend_root_path, 'data')


@router.post('/export')
async def export_session(req: ExportRequest) -> None:
    """Export the current session to a folder.

    Saves the group, settings and ChromaDB together with the session's
    transcript.json, timeline.json and map.json. The save is all-or-nothing:
    if any part fails, no session folder is created or changed.

    Args:
        req: ExportRequest with campaign and session names, and optionally the
            session key the transcript, timeline and map are currently held under
            (the active session by default).

    Raises:
        HTTPException 409: If the key is not the active session.
        HTTPException 500: If a session file could not be saved.
    """
    campaign_folder_path = os.path.join(SAVED_SESSIONS_DIR, req.campaign_name)
    try:
        if not os.path.exists(campaign_folder_path):
            os.makedirs(campaign_folder_path, exist_ok=True)
            print(f'Created campaign folder: {campaign_folder_path}')
    except PermissionError:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail=f'Can not create campaign folder at {campaign_folder_path}',
        )
    # What is if at this point not all transcriptions are calculated?
    try:
        await save_session_folder(
            campaign_folder_path,
            req.session_name,
            source_session_id=resolve_for_write(req.source_session_id),
            target_session_id=build_session_id(req.campaign_name, req.session_name),
            writers=(export_group_to_json, export_settings_to_json, copy_chroma_db),
        )
    except SessionFileError as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.post('/import')
async def import_session(req: ImportRequest, request: Request) -> PlayerOut:
    """Import a saved session from a folder.

    Restores the group, settings and ChromaDB, and loads transcript.json,
    timeline.json and map.json into their stores under the campaign/session
    key. The three session files are validated before anything is changed.

    Args:
        req: ImportRequest with campaign and session names.
        request: The incoming HTTP request.

    Returns:
        PlayerOut for the leader of the imported session.
    """
    folder_path = os.path.join(SAVED_SESSIONS_DIR, req.campaign_name, req.session_name)
    if not os.path.isdir(folder_path):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=f"Session folder '{req.session_name}' does not exist."
        )
    try:
        session_files = read_session_files(folder_path)
    except SessionFileError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc))

    file_path_settings = os.path.join(folder_path, 'settings.json')
    load_settings_from_json(file_path_settings)
    file_path_groups = os.path.join(folder_path, 'group.json')
    leader = load_groups_from_json(file_path_groups)

    replace_chroma_db(folder_path, DATA_DIR)
    session_id = build_session_id(req.campaign_name, req.session_name)
    await apply_session_files(session_files, session_id)
    _bind_saved_transcriptions(session_files, session_id)

    # Maybe the publishing has to be player by player, so that actually only those players are shown, which actually
    # newly logged in the loaded session
    await bus.publish(
        {
            'type': 'session_imported',
            'players': [p.name for p in store.group.players.values()],
            'session_id': session_id,
        }
    )

    return player_to_out(leader, request)


@router.get('/getSessions', response_model=Sessions)
def get_sessions() -> None:
    """List all saved session folders under SavedSessions directory.

    Returns:
        Sessions model with folder names.
    """
    base_path = Path(SAVED_SESSIONS_DIR)

    if not base_path.exists() or not base_path.is_dir():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f'Invalid path: {SAVED_SESSIONS_DIR}')

    folder_names = [
        item.name for item in base_path.iterdir() if item.is_dir() and not item.name.startswith('.')
    ]

    return Sessions(folders=folder_names)


@router.get('/getCampaigns', response_model=Campaigns)
def get_campaigns() -> Campaigns:
    """List all campaigns and their sessions.

    Returns:
        Campaigns: Campaigns model mapping campaign names to their sessions.
    """
    base_path = Path(SAVED_SESSIONS_DIR)

    if not base_path.exists() or not base_path.is_dir():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f'Invalid path: {SAVED_SESSIONS_DIR}')

    campaigns: dict[str, Sessions] = {}

    for campaign_dir in base_path.iterdir():
        if campaign_dir.is_dir():
            # List session subfolders inside each campaign
            # Hidden folders are in-progress saves, not sessions
            session_names = [
                s.name for s in campaign_dir.iterdir() if s.is_dir() and not s.name.startswith('.')
            ]

            campaigns[campaign_dir.name] = Sessions(folders=session_names)

    return Campaigns(campaigns=campaigns)


@router.post('/deleteCampaignsOrSessions')
def delete_campaigns_or_sessions(req: DeleteRequest):
    """Delete a campaign or session folder.

    Args:
        req: DeleteRequest with the name of the campaign or session to delete.
    """
    delete_folder(req.campaign_or_session_name)


@router.post('/renameSession')
def rename_session(req: RenameRequest):
    """Rename a saved session folder.

    Args:
        req: RenameRequest with campaign, old and new session names.
    """
    rename_folder(req.campaign_name, req.old_session_name, req.new_session_name)
