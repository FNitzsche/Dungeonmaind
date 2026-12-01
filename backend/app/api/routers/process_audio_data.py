"""REST API router for audio file upload and transcription."""

import logging

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.api.session_guard import resolve_for_write
from app.base_models.process_audio_data_base_models import (
    TranscriptionResponse,
    UploadAudioFileToDBResponse,
)
from app.functions.process_audio_data.extract_audio_metadata import extract_audio_metadata
from app.functions.process_audio_data.transcribe_audio import transcribe_audio_chunk

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post('/uploadAudioFileToDB', response_model=UploadAudioFileToDBResponse)
async def upload_audio_file(audio: UploadFile = File(...)) -> UploadAudioFileToDBResponse:
    """Upload an audio file and extract its metadata.

    Args:
        audio (UploadFile): The uploaded audio file.

    Returns:
        UploadAudioFileToDBResponse: UploadAudioFileToDBResponse with filename, content type, and size.
    """
    try:
        # Read file contents
        audio_bytes = await audio.read()

        # TODO change 'extract_audio_metadata' method to a 'save to DB logic' since this is just a placeholder
        # Extract metadata via helper
        metadata = extract_audio_metadata(
            audio_bytes, filename=audio.filename, content_type=audio.content_type
        )

        return UploadAudioFileToDBResponse(output='This is a placeholder output', **metadata)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception('Reading the uploaded audio failed')
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post('/transcribeAudioFile', response_model=TranscriptionResponse)
async def transcribe_audio_file(
    audio: UploadFile = File(...), session_id: str | None = Form(None)
) -> TranscriptionResponse:
    """Transcribe an uploaded audio file using WhisperX.

    Args:
        audio (UploadFile): The uploaded audio file.
        session_id: Session key. Transcript, events and map are stored under this id.
            Defaults to the active session.

    Raises:
        HTTPException 409: If the key is not the session the backend is running,
            which means this page is still on an earlier game.

    Returns:
        TranscriptionResponse: TranscriptionResponse with a list of transcribed segments
        and where this audio starts in the session recording.
    """
    resolved_session_id = resolve_for_write(session_id)

    try:
        audio_bytes = await audio.read()

        chunk = await transcribe_audio_chunk(
            audio_bytes, content_type=audio.content_type or '', session_id=resolved_session_id
        )
        return TranscriptionResponse(output=chunk.segments, audio_offset=chunk.audio_offset)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception('Transcribing the uploaded audio failed')
        raise HTTPException(status_code=500, detail=str(e)) from e
