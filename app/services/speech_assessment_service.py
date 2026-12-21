import asyncio
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.config import SETTINGS
from app.db import create_assessment
from app.error_handlers import AppError, ErrorType
from app.models.speech_assessment import (
    AssessmentCreateInput,
    SpeechAssessmentRequest,
    SpeechAssessmentResponse,
    SpeechAssessmentScores,
)
from app.utils import cefr, rate_limit
from app.utils.asa_client import ASAClient, ASAError
from app.utils.logger import get_logger
from app.utils.storage import user_audio_dir
from app.validators import audio, auth

logger = get_logger(__name__)

# One client for the whole app; the inference service serialises scoring anyway.
_asa = ASAClient(base_url=SETTINGS.asa_url, timeout=SETTINGS.asa_timeout)


async def _run_blocking[*Ts, T](func: Callable[[*Ts], T], *args: *Ts) -> T:
    """Run `func` in the threadpool.

    Waits for the thread even when cancelled, so cleanup never races with it.
    """

    task = asyncio.ensure_future(run_in_threadpool(func, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait([task])
        raise


def _save_recording(content: bytes, audio_path: Path) -> None:
    """Write the upload to disk and reject it if the audio is unusable."""

    audio_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    audio_path.write_bytes(content)
    audio_path.chmod(0o600)

    audio.validate_wav_structure(audio_path)
    audio.validate_audio_duration(audio_path)
    audio.validate_audio_contents(audio_path)


def _discard_recording(audio_path: Path) -> None:
    """Delete a recording that will not get an assessment row. Never raises."""

    try:
        audio_path.unlink(missing_ok=True)
    except OSError as err:
        logger.error("Could not delete rejected recording %s: %s", audio_path, err)


def _store_assessment(data: AssessmentCreateInput) -> int:
    """Insert the assessment row, or delete its recording if that fails.

    One step, so a cancelled request cannot leave a row without its recording.
    """

    try:
        assessment_id = create_assessment(data)
        if not assessment_id:
            raise sqlite3.DatabaseError(
                "Failed to create assessment record in the database")
    except Exception:
        _discard_recording(data.audio_path)
        raise

    return assessment_id


async def _score(content: bytes, data: SpeechAssessmentRequest) -> dict[str, Any]:
    """Send audio to the M-CASA inference service and map failures to AppError."""

    try:
        return await _asa.assess(
            content,
            task_id=data.task_id,
            filename=data.file.filename or "audio.wav",
        )
    except ASAError as err:
        if err.status == 404:
            raise AppError(
                status_code=400,
                error_type=ErrorType.BAD_REQUEST,
                message=f"Unknown task_id {data.task_id}.",
            ) from err

        logger.error("ASA scoring failed for user %s: %s", data.guid, err)

        # The client words and paces its retry by `reason`; see docs/FRONTEND.md.
        if err.timed_out:
            reason, retry_after = "busy", 60
            message = "Speech scoring is busy. Please try again shortly."
        elif err.status == 503:
            # The inference container answers but its model is still loading.
            reason, retry_after = "starting_up", 30
            message = "Speech scoring is starting up. Please try again in a moment."
        else:
            # Retrying will not help until the scorer is fixed, so no Retry-After.
            reason, retry_after = "unreachable", None
            message = "Speech scoring is unavailable right now. Please try again later."

        raise AppError(
            status_code=503,
            error_type=ErrorType.SCORING_UNAVAILABLE,
            message=message,
            extra={"reason": reason},
            headers={"Retry-After": str(retry_after)} if retry_after else None,
        ) from err


# An off_topic verdict does not change the scores. v1.2.0 zeroed them, but the judge turned out
# to track answer length and ASR quality more than topic. That hit A1 learners hardest, and
# destroyed the scores needed to notice the mistake. See docs/API.md.


def _apply_production_labels(result: dict[str, Any]) -> dict[str, Any]:
    """Re-derive every label from the numeric scores using the production banding.

    Replaces the inference container's labels, which use the research banding. See
    app/utils/cefr.py.
    """

    proficiency = result["scores"]["proficiency"]
    return result | {
        "cefr_label": cefr.label(proficiency),
        "cefr_label_fine": cefr.label_fine(proficiency),
        "dimension_labels": {
            dimension: cefr.labels(score)
            for dimension, score in result["scores"].items()
            if dimension != "proficiency"
        },
    }


async def assess_speech_request(
    data: SpeechAssessmentRequest,
) -> JSONResponse:
    """Validate, transcribe, and score uploaded speech for an authenticated user.

    Args:
        data: Speech assessment form payload with user GUID and WAV file.

    Returns:
        JSONResponse: 200 with generated scores and transcription result.
    """

    await _run_blocking(auth.validate_user_access, data.guid)
    rate_limit.enforce_for_user(rate_limit.SPEECH_PER_USER, data.guid)
    content = await audio.validate_file_size(data.file)
    audio.validate_wav_headers(content)

    audio_id = uuid4()
    audio_path = user_audio_dir(data.guid) / f"{audio_id}.wav"

    # Rejected uploads must not pile up on disk. Clients resend on retry.
    try:
        await _run_blocking(_save_recording, content, audio_path)

        result = await _score(content, data)

        relevance = result.get("content")
        if relevance:
            logger.info("Content relevance for user %s: %s (%.2f)",
                        data.guid, relevance["relevance"], relevance["confidence"])

        result = _apply_production_labels(result)

        # keys match the DB columns, except range -> range_score
        scores = result["scores"]

        assessment = AssessmentCreateInput(
            guid=data.guid,
            task_id=data.task_id,
            audio_id=audio_id,
            audio_path=audio_path,
            transcript=result["transcript"],
            accuracy=scores["accuracy"],
            fluency=scores["fluency"],
            proficiency=scores["proficiency"],
            pronunciation=scores["pronunciation"],
            range_score=scores["range"],
            content_relevance=relevance["relevance"] if relevance else None,
            content_confidence=relevance["confidence"] if relevance else None,
        )
    except BaseException:
        # BaseException also covers a cancelled request.
        _discard_recording(audio_path)
        raise

    assessment_id = await _run_blocking(_store_assessment, assessment)

    logger.info("Stored speech assessment %s for user %s",
                assessment_id, data.guid)

    results = SpeechAssessmentResponse(
        assessment_id=assessment_id,
        task_id=data.task_id,
        scores=SpeechAssessmentScores(
            accuracy=scores["accuracy"],
            fluency=scores["fluency"],
            proficiency=scores["proficiency"],
            pronunciation=scores["pronunciation"],
            range=scores["range"],
        ),
        transcript=result["transcript"],
        cefr_label=result["cefr_label"],
        cefr_label_fine=result["cefr_label_fine"],
        dimension_labels=result["dimension_labels"],
        clipped=result["clipped"],
        content=relevance,
    )
    return JSONResponse(content=jsonable_encoder(results), status_code=200)
