import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from app.config import SETTINGS
from app.models.analytics import (
    AssessmentUnavailable,
    CohortSizeTooLow,
    ComparisonStats,
    ComparisonUnavailable,
    DayWindow,
    GetCohortStatsInput,
    NoRankAvailable,
)
from app.models.events import CreateEventsInput, CreateEventsResult
from app.models.feedback import CreateFeedbackInput
from app.models.onboarding import CEFRLevel, CreateUserInput
from app.models.speech_assessment import AssessmentCreateInput
from app.models.user_requests import (
    CreateUserRequestInput,
    DeleteUserDataInput,
    GetUserConsentInput,
    RequestStatus,
)
from app.models.user_tokens import StoredUserToken, UserTokenInput
from app.models.users import SetUserCEFRLevelInput
from app.utils.ranking import build_display


def _get_connection() -> sqlite3.Connection:
    """Create a SQLite connection with foreign keys enabled."""

    conn = sqlite3.connect(SETTINGS.database)
    conn.executescript("""
        PRAGMA foreign_keys = ON;
    """)
    return conn


def _window_filter_sql(days: DayWindow | None) -> tuple[str, tuple[str, ...]]:
    """Build optional SQL and params for a rolling assessment window."""

    if not days:
        return "", ()

    return " AND a.created_at >= datetime('now', ?)", (f"-{days.value} days",)


def _get_user_cefr_level(db: sqlite3.Connection, guid: str) -> str:
    """Return the level the user is working at now. Raises ValueError for an unknown user.

    `current_cefr_level` is NULL until they first move, hence the fallback.
    """

    row = db.execute(
        "SELECT COALESCE(current_cefr_level, cefr_level) FROM users WHERE guid = ? LIMIT 1",
        (guid,),
    ).fetchone()

    if not row:
        raise ValueError("User not found")

    level: str = row[0]
    return level


def _count_scored_assessments(
    db: sqlite3.Connection,
    guid: str,
) -> int:
    """Count a user's scored assessments."""

    query = """
        SELECT COUNT(*)
        FROM assessments a
        WHERE a.guid = ?
        AND a.proficiency IS NOT NULL
    """

    count: int = db.execute(query, (guid,)).fetchone()[0]
    return count


@contextmanager
def database() -> Iterator[sqlite3.Connection]:
    """Yield a DB connection and manage commit or rollback automatically."""

    conn = _get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize_database() -> bool:
    """Initialize the database from schema if the DB file is missing."""

    db_path = Path(SETTINGS.database)
    if db_path.exists():
        return False

    schema_sql = Path(__file__).with_name(
        "schema.sql").read_text(encoding="utf-8")

    with database() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(schema_sql)

    return True


def create_assessment(data: AssessmentCreateInput) -> int | None:
    """Insert an assessment row and return its ID."""

    query = """
        INSERT INTO assessments (
            guid,
            task_id,
            audio_id,
            audio_path,
            transcript,
            accuracy,
            fluency,
            proficiency,
            pronunciation,
            range_score,
            content_relevance,
            content_confidence
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    params = (
        str(data.guid),
        data.task_id,
        str(data.audio_id),
        str(data.audio_path),
        data.transcript,
        data.accuracy,
        data.fluency,
        data.proficiency,
        data.pronunciation,
        data.range_score,
        data.content_relevance,
        data.content_confidence
    )

    with database() as db:
        cur = db.execute(query, params)
        assessment_id = cur.lastrowid

    return assessment_id


def get_cohort_stats(
    data: GetCohortStatsInput,
) -> ComparisonStats | ComparisonUnavailable:
    """Return cohort stats and rank for the user within their CEFR cohort."""

    target_guid = str(data.guid)

    with database() as db:
        cefr_level = _get_user_cefr_level(db, target_guid)

        assessment_count = _count_scored_assessments(
            db, target_guid
        )

        if assessment_count < SETTINGS.min_user_assessments:
            return AssessmentUnavailable(
                status="USER_ASSESSMENT_DATA_INSUFFICIENT",
                message=(
                    "User does not have enough scored assessments "
                    "for comparison statistics"
                ),
                cefr_level=CEFRLevel(cefr_level),
                required_assessments=SETTINGS.min_user_assessments,
                current_assessments=assessment_count,
            )

        # Ordered by score only: ties are resolved by competition rank below.
        cohort_query = """
            SELECT a.guid, AVG(a.proficiency) AS avg_score
            FROM assessments a
            WHERE guid IN (
                -- The level they work at now, as in _get_user_cefr_level.
                SELECT guid FROM users
                WHERE COALESCE(current_cefr_level, cefr_level) = ?
            )
            AND proficiency IS NOT NULL
            GROUP BY a.guid
            ORDER BY avg_score DESC
        """

        cohort_rows = db.execute(
            cohort_query, (cefr_level,)).fetchall()

    cohort_size = len(cohort_rows)

    if cohort_size < SETTINGS.min_cohort_size:
        return CohortSizeTooLow(
            status="COHORT_SIZE_TOO_SMALL",
            message=(
                "Comparison statistics are not available for your cohorts size at this time."
            ),
            cohort_size=cohort_size,
            cefr_level=CEFRLevel(cefr_level)
        )

    # Competition rank: ties share the best rank (1, 2, 2, 4). Rounded so float noise cannot
    # split a tie.
    scores = {guid: round(score, 6) for guid, score in cohort_rows}
    target_score = scores.get(target_guid)

    if target_score is None:
        return NoRankAvailable(
            status="RANK_UNAVAILABLE",
            message=(
                "Unable to determine rank for the user within the cohort at this time."
            ),
        )

    rank = 1 + sum(1 for score in scores.values() if score > target_score)

    percentile = (cohort_size - rank) / cohort_size

    return ComparisonStats(
        cefr_level=CEFRLevel(cefr_level),
        cohort_size=cohort_size,
        percentile=round(percentile, 2),
        rank=rank,
        display=build_display(rank, cohort_size),
    )


def create_user(data: CreateUserInput) -> None:
    """Insert a user row from onboarding data, with their first token."""

    consent_timestamp = data.consent_timestamp.isoformat()

    query = """
        INSERT INTO users(
            guid,
            consent_accepted,
            consent_timestamp,
            app_version,
            gender,
            age_group,
            native_languages,
            other_languages,
            moved_to_finland,
            finnish_learning_duration,
            cefr_level
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    params = (
        str(data.guid),
        int(data.consent_accepted),
        consent_timestamp,
        data.app_version,
        data.gender,
        data.age_group,
        # json.dumps(None) would store 'null', which fails the array CHECK.
        json.dumps(
            data.native_languages) if data.native_languages is not None else None,
        json.dumps(
            data.other_languages) if data.other_languages is not None else None,
        data.moved_to_finland,
        data.finnish_learning_duration,
        data.finnish_self_assessment
    )

    with database() as db:
        db.execute(query, params)
        # Start the history at the level the learner signed up with.
        db.execute(
            "INSERT INTO user_cefr_history (guid, cefr_level, source) VALUES (?, ?, ?)",
            (str(data.guid), data.finnish_self_assessment, "self_report"),
        )
        db.execute(
            "INSERT INTO user_tokens (guid, token_hash) VALUES (?, ?)",
            (str(data.guid), data.token_hash),
        )


def issue_user_token(data: UserTokenInput) -> bool:
    """Store a new token hash, replacing an unconfirmed one.

    Returns False if the user has already confirmed a token. Raises sqlite3.IntegrityError
    for an unknown user.
    """

    query = """
        INSERT INTO user_tokens (guid, token_hash) VALUES (?, ?)
        ON CONFLICT (guid) DO UPDATE SET
            token_hash = excluded.token_hash,
            created_at = CURRENT_TIMESTAMP
        WHERE confirmed_at IS NULL
    """

    with database() as db:
        return db.execute(query, (str(data.guid), data.token_hash)).rowcount == 1


def confirm_user_token(data: UserTokenInput) -> bool:
    """Mark a token as held by the client. Returns False if it is not the user's token."""

    query = """
        UPDATE user_tokens SET confirmed_at = COALESCE(confirmed_at, CURRENT_TIMESTAMP)
        WHERE guid = ? AND token_hash = ?
    """

    with database() as db:
        return db.execute(query, (str(data.guid), data.token_hash)).rowcount == 1


def get_user_token(guid: UUID) -> StoredUserToken | None:
    """Return the user's stored token, or None if they have none."""

    with database() as db:
        row = db.execute(
            "SELECT token_hash, confirmed_at IS NOT NULL FROM user_tokens WHERE guid = ?",
            (str(guid),),
        ).fetchone()

    return StoredUserToken(token_hash=row[0], confirmed=bool(row[1])) if row else None


def user_exists(guid: UUID) -> bool:
    """Check whether a user exists, with or without consent."""

    with database() as db:
        row = db.execute("SELECT 1 FROM users WHERE guid = ?", (str(guid),)).fetchone()

    return row is not None


def set_user_cefr_level(data: SetUserCEFRLevelInput) -> bool:
    """Set the level a user is working at and log it. Returns False for an unknown user.

    `users.cefr_level`, the onboarding self-assessment, is never changed.
    """

    with database() as db:
        updated = db.execute(
            "UPDATE users SET current_cefr_level = ? WHERE guid = ?",
            (data.cefr_level, str(data.guid)),
        ).rowcount

        if not updated:
            return False

        db.execute(
            "INSERT INTO user_cefr_history (guid, cefr_level, source) VALUES (?, ?, ?)",
            (str(data.guid), data.cefr_level, "self_report"),
        )

    return True


# Finished requests are stamped with `processed_at`; open ones leave it NULL.
_INSERT_OPEN_REQUEST = """
    INSERT INTO user_requests (guid, type, status, admin_notes)
    VALUES (?, ?, ?, ?)
"""

_INSERT_PROCESSED_REQUEST = """
    INSERT INTO user_requests (guid, type, status, processed_at, admin_notes)
    VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?)
"""

_PROCESSED_STATUSES = (RequestStatus.COMPLETED, RequestStatus.DENIED)


def create_user_request(data: CreateUserRequestInput) -> int | None:
    """Insert a user data request row and return its ID.

    Logs refer to the ID, since the guid means nothing once the user is deleted.
    """

    query = (_INSERT_PROCESSED_REQUEST if data.status in _PROCESSED_STATUSES
             else _INSERT_OPEN_REQUEST)

    params = (
        str(data.guid),
        data.type,
        data.status,
        data.admin_notes,
    )

    with database() as db:
        cur = db.execute(query, params)
        request_id = cur.lastrowid

    return request_id


def delete_user_data(data: DeleteUserDataInput) -> None:
    """Delete a user row and rely on FK cascades for related data."""

    query = """
        DELETE FROM users WHERE guid = ?
    """

    params = (str(data.guid),)

    with database() as db:
        db.execute(query, params)


def create_feedback(data: CreateFeedbackInput) -> None:
    """Insert feedback, or update the learner's existing answer to the same question.

    Only feedback with an assessment_id is updated: NULLs are distinct in the unique index,
    so app-scoped feedback is always inserted. `comment` is overwritten even with NULL,
    because the client sends the whole answer every time.
    """

    query = """
        INSERT INTO feedback (
            guid,
            assessment_id,
            type,
            reaction_value,
            comment
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (guid, assessment_id, type) DO UPDATE SET
            reaction_value = excluded.reaction_value,
            comment = excluded.comment,
            updated_at = CURRENT_TIMESTAMP
        """

    params = (
        str(data.guid),
        data.assessment_id,
        data.feedback_classification,
        data.reaction_value,
        data.comment
    )

    with database() as db:
        db.execute(query, params)


def get_user_consent(data: GetUserConsentInput) -> bool:
    """Check whether a user has an accepted consent record."""

    query = """
        SELECT 1 FROM users WHERE guid = ? AND consent_accepted = 1 LIMIT 1
    """

    params = (str(data.guid),)

    with database() as db:
        row = db.execute(query, params).fetchone()

    return row is not None


def _get_owned_assessment_ids(
    db: sqlite3.Connection,
    guid: str,
    assessment_ids: set[int],
) -> set[int]:
    """Return which of `assessment_ids` belong to `guid`, in one query.

    Ids are bound as a JSON array, so the SQL text never depends on the request.
    """

    if not assessment_ids:
        return set()

    rows = db.execute(
        """
        SELECT id FROM assessments
        WHERE guid = ? AND id IN (SELECT value FROM json_each(?))
        """,
        (guid, json.dumps(sorted(assessment_ids))),
    ).fetchall()

    return {row[0] for row in rows}


def user_owns_assessment(guid: UUID, assessment_id: int) -> bool:
    """Check whether `assessment_id` exists and belongs to `guid`."""

    with database() as db:
        return bool(_get_owned_assessment_ids(db, str(guid), {assessment_id}))


def create_events(data: CreateEventsInput) -> CreateEventsResult:
    """Insert a batch of validated events in one transaction.

    Events referencing another user's assessment are skipped and returned by index.
    A repeated (guid, event_id) is skipped as a duplicate. Any other constraint failure,
    such as the user being deleted mid-request, rolls back the batch.
    """

    guid = str(data.guid)
    referenced = set().union(*(e.assessment_ids for e in data.events))

    query = """
        INSERT INTO user_events (
            guid,
            event_id,
            asa_session_id,
            name,
            properties,
            app_version,
            occurred_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (guid, event_id) DO NOTHING
    """

    with database() as db:
        owned = _get_owned_assessment_ids(db, guid, referenced)

        to_insert = [
            e for e in data.events if e.assessment_ids <= owned]
        foreign = [e.index for e in data.events
                   if not e.assessment_ids <= owned]

        inserted = 0
        if to_insert:
            cur = db.executemany(query, [
                (
                    guid,
                    str(e.event_id),
                    str(data.asa_session_id),
                    e.name,
                    e.properties_json,
                    data.app_version,
                    e.occurred_at,
                )
                for e in to_insert
            ])
            # Summed over all rows. A skipped duplicate counts 0.
            inserted = cur.rowcount

    return CreateEventsResult(
        inserted=inserted,
        duplicates=len(to_insert) - inserted,
        foreign_reference_indices=foreign,
    )
