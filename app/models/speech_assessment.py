from pathlib import Path
from typing import Annotated, Self
from uuid import UUID

from fastapi import File, Form, UploadFile
from pydantic import BaseModel, Field, field_validator

from app.validators import audio

# CEFR scale: 0 = below A1, 1 = A1, 2 = A2, 3 = B1, 4 = B2, 5 = C1, 6 = C2.
# The current model's calibrated output is capped at 3.5.
Score = Annotated[float, Field(ge=0, le=6)]


class SpeechAssessmentRequest(BaseModel):
    """Speech assessment request payload.

    Attributes:
        file (UploadFile): The uploaded WAV file.
        guid (UUID): The user's GUID.
        task_id (int): The task ID.
        description (str | None): The description of the assessment.
    """

    file: UploadFile
    guid: UUID
    task_id: int
    description: str | None = None

    @field_validator("file")
    @classmethod
    def validate_file(cls, file: UploadFile) -> UploadFile:
        """Validate that the uploaded file is a WAV audio file."""

        audio.validate_content_type(file)
        audio.validate_file_extension(file.filename or "")

        return file

    @field_validator("description")
    @classmethod
    def validate_description_length(cls, value: str | None) -> str | None:
        """Validate the description length when provided."""

        max_length = 512
        if value is not None and len(value) > max_length:
            raise ValueError(
                f"description must not exceed {max_length} characters.")

        return value

    @classmethod
    def as_form(
        cls,
        guid: Annotated[UUID, Form()],
        file: Annotated[UploadFile, File()],
        task_id: Annotated[int, Form()],
        description: Annotated[str | None, Form()] = None,
    ) -> Self:
        """Build the model from multipart form fields."""

        return cls(guid=guid, file=file, task_id=task_id, description=description)


class SpeechAssessmentScores(BaseModel):
    """Speech assessment scores."""

    accuracy: Score
    fluency: Score
    proficiency: Score
    pronunciation: Score
    range: Score


class DimensionLabel(BaseModel):
    """CEFR labels for one analytic dimension, same banding as the holistic score."""

    label: str
    label_fine: str


class ContentRelevance(BaseModel):
    """Whether the transcript answers the task. Never changes a score.

    Null in the response when the check did not run: that means "not checked", not
    "off topic".

    Attributes:
        relevance (str): "on_topic" | "partial" | "off_topic".
        confidence (float): The judge's probability for its verdict. An `off_topic` verdict
            below the server's threshold is returned as `partial`.
        reason (str | None): Fixed English explanation per verdict, null when on topic.
            Localise from `relevance`, not from this text.
        judge (str): Version of the prompt that produced the verdict.
    """

    relevance: str
    confidence: float
    reason: str | None = None
    judge: str | None = None


class SpeechAssessmentResponse(BaseModel):
    """Speech assessment response payload.

    Attributes:
        assessment_id (int): The created assessment ID.
        task_id (int): The task that was scored. Clients should check that it is the one
            they sent.
        scores (SpeechAssessmentScores): The individual scores. Only `proficiency`
            is calibrated.
        transcript (str): The transcribed text.
        cefr_label (str): CEFR label for `proficiency`: A1, A2 or B1. Show labels rather
            than scores, since "2.1" reads as a mark out of 5.
        cefr_label_fine (str): The same with the plus level: A1, A2, A2+ or B1.
        dimension_labels (dict[str, DimensionLabel]): The same labels for fluency,
            pronunciation, range and accuracy.
        clipped (bool): True when `proficiency` is a boundary of the calibrated range
            rather than a measurement.
        content (ContentRelevance | None): Topical relevance of the answer to the
            task. Null when the check did not run.
    """

    assessment_id: int
    task_id: int
    scores: SpeechAssessmentScores
    transcript: str
    cefr_label: str
    cefr_label_fine: str
    dimension_labels: dict[str, DimensionLabel]
    clipped: bool = False
    content: ContentRelevance | None = None


class AssessmentCreateInput(BaseModel):
    """Internal DB input for creating a speech assessment record.

    Null `content_*` values mean the relevance check did not run, not "on topic".
    """

    guid: UUID
    task_id: int
    audio_id: UUID
    audio_path: Path
    transcript: str
    accuracy: Score
    fluency: Score
    proficiency: Score
    pronunciation: Score
    range_score: Score
    content_relevance: str | None = None
    content_confidence: float | None = None
