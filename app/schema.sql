-- guid, consent_accepted, consent_timestamp and cefr_level are required. The other columns are
-- research metadata and nullable, so a dropped question never blocks account creation. NULL
-- means "not collected". See docs/FRONTEND.md "Onboarding".
CREATE TABLE
  IF NOT EXISTS users (
    guid TEXT PRIMARY KEY, -- pseudonymous user ID (GUID)
    consent_accepted INTEGER NOT NULL CHECK (consent_accepted IN (0, 1)),
    consent_timestamp TEXT NOT NULL, -- ISO 8601 timestamp
    app_version TEXT, -- app version shown during consent
    gender TEXT CHECK (
      gender IS NULL
      OR gender IN ('woman', 'man', 'other', 'prefer_not_to_answer')
    ),
    age_group TEXT CHECK (
      age_group IS NULL
      OR age_group IN (
        'age_18_28',
        'age_29_39',
        'age_40_50',
        'age_51_61',
        'age_62_plus'
      )
    ),
    -- Store multi-select fields as JSON text arrays, e.g. '["Vietnamese","English"]'
    native_languages TEXT CHECK (
      native_languages IS NULL
      OR (
        json_valid (native_languages)
        AND json_type (native_languages) = 'array'
        AND json_array_length (native_languages) > 0
      )
    ),
    other_languages TEXT CHECK (
      other_languages IS NULL
      OR (
        json_valid (other_languages)
        AND json_type (other_languages) = 'array'
      )
    ),
    moved_to_finland TEXT CHECK (
      moved_to_finland IS NULL
      OR moved_to_finland = 'before_2015'
      OR (
        length (moved_to_finland) = 4
        AND moved_to_finland GLOB '[0-9][0-9][0-9][0-9]'
        AND CAST(moved_to_finland AS INTEGER) >= 2015
        AND CAST(moved_to_finland AS INTEGER) <= 2100 -- * make sure it's a reasonable year
      )
    ), -- e.g. '2025', '2024', ... '2015', 'before_2015'
    finnish_learning_duration TEXT CHECK (
      finnish_learning_duration IS NULL
      OR finnish_learning_duration IN (
        'months_0_3',
        'months_3_6',
        'months_6_9',
        'months_9_12',
        'years_1_1.5',
        'years_1.5_2',
        'years_2_2.5',
        'years_2.5_3',
        'years_3_5',
        'years_5_7',
        'years_7_10',
        'years_10_plus'
      )
    ),
    -- The onboarding self-assessment. Never updated: it is the only record of how learners
    -- judge themselves before using the app.
    cefr_level TEXT NOT NULL CHECK (cefr_level IN ('A1', 'A2', 'B1', 'B2', 'C1_plus')),
    -- The level the learner works at now, set by PATCH /users/level. NULL means never moved, so
    -- read COALESCE(current_cefr_level, cefr_level). Cohort ranking follows this value.
    current_cefr_level TEXT CHECK (
      current_cefr_level IS NULL
      OR current_cefr_level IN ('A1', 'A2', 'B1', 'B2', 'C1_plus')
    ),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  );

CREATE TABLE
  IF NOT EXISTS assessments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, -- assessment_id
    guid TEXT NOT NULL,
    task_id INTEGER NOT NULL, -- speaking task ID
    audio_id TEXT NOT NULL UNIQUE, -- unique ID for audio file
    audio_path TEXT NOT NULL, -- persistent storage path / object key
    transcript TEXT, -- optional ASR transcript
    -- ASA model outputs
    accuracy REAL CHECK (
      accuracy IS NULL
      OR (accuracy BETWEEN 0 AND 6)
    ),
    fluency REAL CHECK (
      fluency IS NULL
      OR (fluency BETWEEN 0 AND 6)
    ),
    proficiency REAL CHECK (
      proficiency IS NULL
      OR (proficiency BETWEEN 0 AND 6)
    ),
    pronunciation REAL CHECK (
      pronunciation IS NULL
      OR (pronunciation BETWEEN 0 AND 6)
    ),
    range_score REAL CHECK (
      range_score IS NULL
      OR (range_score BETWEEN 0 AND 6)
    ),
    -- Topical relevance of the transcript to the task. NULL means the check did not run, not
    -- on_topic.
    content_relevance TEXT CHECK (
      content_relevance IS NULL
      OR (
        content_relevance IN ('on_topic', 'partial', 'off_topic')
      )
    ),
    content_confidence REAL CHECK (
      content_confidence IS NULL
      OR (content_confidence BETWEEN 0 AND 1)
    ),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (guid) REFERENCES users (guid) ON DELETE CASCADE
  );

CREATE TABLE
  IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT NOT NULL,
    assessment_id INTEGER,
    type TEXT NOT NULL CHECK (
      type IN (
        'self_assessment',
        'result_accuracy',
        'result_understanding',
        'comparison_ui',
        'overall_experience'
      )
    ),
    reaction_value INTEGER NOT NULL CHECK (reaction_value BETWEEN 1 AND 5),
    comment TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- When the learner last changed this answer. Equal to created_at until they do.
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (guid) REFERENCES users (guid) ON DELETE CASCADE,
    FOREIGN KEY (assessment_id) REFERENCES assessments (id) ON DELETE CASCADE
  );

-- The record of every data request. Deliberately no foreign key to users: the row must outlive
-- a deleted user, to prove the deletion and to say which GUIDs in earlier exports may no longer
-- be used. Holds nothing else about the user.
CREATE TABLE
  IF NOT EXISTS user_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, -- request_id
    guid TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('delete', 'export')), -- type of user request
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
      status IN ('pending', 'approved', 'denied', 'completed')
    ), -- request processing status
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    processed_at TEXT, -- timestamp when admin processed the request
    admin_notes TEXT -- optional notes from admin
  );

-- Append-only trail of every level a user has been at, including the first.
CREATE TABLE
  IF NOT EXISTS user_cefr_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT NOT NULL,
    cefr_level TEXT NOT NULL CHECK (cefr_level IN ('A1', 'A2', 'B1', 'B2', 'C1_plus')),
    -- 'self_report' is the learner's own choice. 'model' is reserved; nothing writes it.
    source TEXT NOT NULL CHECK (source IN ('self_report', 'model')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (guid) REFERENCES users (guid) ON DELETE CASCADE
  );

-- Each user's access token. Not a column of `users`, so that exports of `users` do not carry it.
CREATE TABLE
  IF NOT EXISTS user_tokens (
    guid TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL, -- hex SHA-256, never the token itself
    -- When the client proved it holds the token. Until then the token can be replaced, and
    -- SERVER_DELETE_KEY still deletes the user, for app versions that know nothing of tokens.
    confirmed_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (guid) REFERENCES users (guid) ON DELETE CASCADE
  );

-- In-app behaviour events for POST /events. Only validated values are stored.
-- No CHECK on `name`: it is validated in app/models/events.py, so new events need no
-- migration. Erased with the user by the cascade.
CREATE TABLE
  IF NOT EXISTS user_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT NOT NULL,
    -- Client-generated, so retries are stored once. Unique per guid, not globally.
    event_id TEXT NOT NULL,
    -- Client-generated when the ASA session starts (asa_session_started), cleared when it
    -- ends (asa_session_ended).
    asa_session_id TEXT NOT NULL,
    name TEXT NOT NULL,
    properties TEXT NOT NULL CHECK (
      json_valid (properties)
      AND json_type (properties) = 'object'
    ),
    app_version TEXT NOT NULL,
    -- Device clock in UTC, CURRENT_TIMESTAMP format plus ms. Devices drift: compare with
    -- received_at before trusting fine-grained timing.
    occurred_at TEXT NOT NULL,
    received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, -- the server clock
    UNIQUE (guid, event_id),
    FOREIGN KEY (guid) REFERENCES users (guid) ON DELETE CASCADE
  );

-- How long each panel and modal stayed open, paired from its *_toggled events.
-- An activation pairs with the next toggle of the same thing (name, task, dimension) in
-- the same session. When that toggle is not a deactivation, or no later toggle has
-- arrived, one was lost -- the app was killed, or the event was rejected -- so closed_at
-- and duration_ms are NULL, not a guess.
-- Durations come from the device clock: see user_events.occurred_at.
CREATE VIEW IF NOT EXISTS user_event_durations AS
WITH
  toggles AS (
    SELECT
      guid,
      asa_session_id,
      name,
      json_extract (properties, '$.task_id') AS task_id,
      json_extract (properties, '$.dimension') AS dimension,
      json_extract (properties, '$.assessment_id') AS assessment_id,
      json_extract (properties, '$.active') AS active,
      occurred_at,
      LEAD (json_extract (properties, '$.active')) OVER w AS next_active,
      LEAD (occurred_at) OVER w AS next_occurred_at
    FROM
      user_events
    WHERE
      name LIKE '%\_toggled' ESCAPE '\'
    WINDOW
      w AS (
        PARTITION BY
          guid,
          asa_session_id,
          name,
          json_extract (properties, '$.task_id'),
          json_extract (properties, '$.dimension')
        ORDER BY
          occurred_at,
          id
      )
  )
SELECT
  guid,
  asa_session_id,
  name,
  task_id,
  dimension,
  assessment_id,
  occurred_at AS opened_at,
  CASE
    WHEN next_active = 0 THEN next_occurred_at
  END AS closed_at,
  CASE
    WHEN next_active = 0 THEN CAST(
      ROUND(
        (julianday (next_occurred_at) - julianday (occurred_at)) * 86400000
      ) AS INTEGER
    )
  END AS duration_ms
FROM
  toggles
WHERE
  active = 1;

CREATE INDEX IF NOT EXISTS idx_assessments_guid_created_at ON assessments (guid, created_at);

CREATE INDEX IF NOT EXISTS idx_assessments_task_id ON assessments (task_id);

CREATE INDEX IF NOT EXISTS idx_feedback_guid_created_at ON feedback (guid, created_at);

CREATE INDEX IF NOT EXISTS idx_feedback_assessment_id ON feedback (assessment_id);

CREATE INDEX IF NOT EXISTS idx_feedback_type_guid_created_at ON feedback (type, guid, created_at);

-- One row per learner, question and recording: create_feedback() in app/db.py upserts onto
-- this. NULLs are distinct here, so feedback without an assessment_id is not deduplicated.
CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_one_answer_per_question ON feedback (guid, assessment_id, type);

CREATE INDEX IF NOT EXISTS idx_user_cefr_history_guid_created_at_id ON user_cefr_history (guid, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_assessments_guid_proficiency_not_null ON assessments (guid, proficiency)
WHERE
  proficiency IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_users_cefr_level ON users (cefr_level);

CREATE INDEX IF NOT EXISTS idx_user_events_guid_occurred_at ON user_events (guid, occurred_at);

CREATE INDEX IF NOT EXISTS idx_user_events_name_occurred_at ON user_events (name, occurred_at);
