-- Continuum durable schema (PostgreSQL 14+). Canonical DDL; see docs/03-STATE-SCHEMA.md.
-- Idempotent: safe to execute on every start. Schema migrations are out of scope for v1.

CREATE TABLE IF NOT EXISTS runs (
  run_id            TEXT PRIMARY KEY,
  task_id           TEXT NOT NULL,
  spec_json         JSONB NOT NULL,              -- canonical immutable snapshot
  status            TEXT NOT NULL,
  active_session_id TEXT,
  last_event_seq    BIGINT NOT NULL DEFAULT 0,
  created_at        TIMESTAMPTZ NOT NULL,
  updated_at        TIMESTAMPTZ NOT NULL,
  finished_at       TIMESTAMPTZ,
  failure_code      TEXT
);

CREATE TABLE IF NOT EXISTS events (
  run_id         TEXT NOT NULL REFERENCES runs(run_id),
  seq            BIGINT NOT NULL,
  event_id       TEXT NOT NULL UNIQUE,
  schema_version INTEGER NOT NULL,
  type           TEXT NOT NULL,
  occurred_at    TIMESTAMPTZ NOT NULL,
  actor          TEXT NOT NULL,
  payload_json   JSONB NOT NULL,
  PRIMARY KEY (run_id, seq)
);

-- Historical events are immutable.
CREATE OR REPLACE FUNCTION continuum_events_immutable() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'events are append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS events_immutable ON events;
CREATE TRIGGER events_immutable BEFORE UPDATE OR DELETE ON events
  FOR EACH ROW EXECUTE FUNCTION continuum_events_immutable();

-- Ownership metadata: intentionally NOT reconstructed from historical events.
CREATE TABLE IF NOT EXISTS run_leases (
  run_id          TEXT PRIMARY KEY REFERENCES runs(run_id),
  owner_id        TEXT NOT NULL,
  epoch           BIGINT NOT NULL,
  expires_at_unix DOUBLE PRECISION NOT NULL   -- fractional unix seconds (DB time)
);

CREATE TABLE IF NOT EXISTS model_sessions (
  session_id    TEXT PRIMARY KEY,
  run_id        TEXT NOT NULL REFERENCES runs(run_id),
  model_id      TEXT NOT NULL,
  profile_json  JSONB NOT NULL,
  packet_sha256 TEXT NOT NULL,
  started_at    TIMESTAMPTZ NOT NULL,
  ended_at      TIMESTAMPTZ,
  finish_reason TEXT
);

CREATE TABLE IF NOT EXISTS milestones (
  run_id            TEXT NOT NULL REFERENCES runs(run_id),
  milestone_id      TEXT NOT NULL,
  status            TEXT NOT NULL,
  verifier_id       TEXT NOT NULL,
  verifier_version  TEXT NOT NULL,
  input_fingerprint TEXT,
  evidence_ref      TEXT,
  verified_at       TIMESTAMPTZ,
  PRIMARY KEY (run_id, milestone_id)
);

CREATE TABLE IF NOT EXISTS actions (
  action_id          TEXT PRIMARY KEY,          -- generated once by the runtime
  run_id             TEXT NOT NULL REFERENCES runs(run_id),
  milestone_id       TEXT,
  operation_key      TEXT NOT NULL,             -- trusted business intent identity
  tool_name          TEXT NOT NULL,
  manifest_version   TEXT NOT NULL,
  args_json          JSONB NOT NULL,            -- redacted; secrets passed out-of-band
  args_sha256        TEXT NOT NULL,             -- canonical execution intent digest
  idempotency_key    TEXT,                      -- null when unsupported
  status             TEXT NOT NULL,
  created_at         TIMESTAMPTZ NOT NULL,
  updated_at         TIMESTAMPTZ NOT NULL,
  outcome_ref        TEXT,
  reconciliation_ref TEXT,
  UNIQUE (run_id, operation_key)
);

CREATE INDEX IF NOT EXISTS idx_actions_run_status ON actions(run_id, status);

CREATE TABLE IF NOT EXISTS action_attempts (
  action_id            TEXT NOT NULL REFERENCES actions(action_id),
  attempt_no           INTEGER NOT NULL,
  status               TEXT NOT NULL,
  dispatch_owner_epoch BIGINT NOT NULL,
  started_at           TIMESTAMPTZ NOT NULL,
  finished_at          TIMESTAMPTZ,
  result_ref           TEXT,
  error_code           TEXT,
  PRIMARY KEY (action_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS artifacts (
  artifact_id         TEXT PRIMARY KEY,
  run_id              TEXT NOT NULL REFERENCES runs(run_id),
  relative_path       TEXT NOT NULL,
  sha256              TEXT NOT NULL,
  byte_size           BIGINT NOT NULL,
  producing_action_id TEXT REFERENCES actions(action_id),
  created_at          TIMESTAMPTZ NOT NULL,
  state               TEXT NOT NULL             -- present | drifted | missing
);

CREATE TABLE IF NOT EXISTS approvals (
  action_id  TEXT PRIMARY KEY REFERENCES actions(action_id),
  decision   TEXT,                              -- approved | rejected | NULL
  actor_id   TEXT,
  decided_at TIMESTAMPTZ,
  reason     TEXT
);

CREATE TABLE IF NOT EXISTS usage_totals (
  run_id             TEXT PRIMARY KEY REFERENCES runs(run_id),
  model_calls        INTEGER NOT NULL DEFAULT 0,
  tokens_reported    BIGINT NOT NULL DEFAULT 0,
  cost_known_usd     NUMERIC(20, 10) NOT NULL DEFAULT 0,   -- exact decimal, never float
  has_unpriced_usage BOOLEAN NOT NULL DEFAULT FALSE,
  recoveries         INTEGER NOT NULL DEFAULT 0,
  active_elapsed_ms  BIGINT NOT NULL DEFAULT 0
);

-- ---------------------------------------------------------------------------
-- Integrity constraints and indexes (schema version 2).
-- Defense in depth: the database itself rejects states that would violate the
-- core invariants, even if application code regresses. Each statement is
-- idempotent, so existing databases are upgraded by re-running db-init.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
INSERT INTO schema_meta (key, value) VALUES ('schema_version', '9')
  ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;

-- TRUNCATE would bypass the row-level immutability trigger.
DROP TRIGGER IF EXISTS events_no_truncate ON events;
CREATE TRIGGER events_no_truncate BEFORE TRUNCATE ON events
  FOR EACH STATEMENT EXECUTE FUNCTION continuum_events_immutable();

CREATE OR REPLACE FUNCTION continuum_add_constraint(tbl TEXT, name TEXT, def TEXT)
RETURNS void AS $$
BEGIN
  EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I %s', tbl, name, def);
EXCEPTION WHEN duplicate_object OR duplicate_table THEN
  NULL;  -- already present
END;
$$ LANGUAGE plpgsql;

SELECT continuum_add_constraint('runs', 'runs_status_valid', $c$CHECK (status IN (
  'created', 'running', 'recovering', 'paused_for_approval', 'awaiting_reconciliation',
  'completed', 'failed', 'cancelled'))$c$);
SELECT continuum_add_constraint('runs', 'runs_seq_nonnegative', 'CHECK (last_event_seq >= 0)');
SELECT continuum_add_constraint('runs', 'runs_terminal_finished', $c$CHECK (
  (status IN ('completed', 'failed', 'cancelled')) = (finished_at IS NOT NULL))$c$);
SELECT continuum_add_constraint('events', 'events_seq_positive',
  'CHECK (seq > 0 AND schema_version >= 1)');
SELECT continuum_add_constraint('run_leases', 'run_leases_epoch_positive', 'CHECK (epoch >= 1)');
SELECT continuum_add_constraint('milestones', 'milestones_status_valid',
  $c$CHECK (status IN ('pending', 'verified', 'invalidated'))$c$);
-- I3: a verified milestone always carries its fingerprint and evidence.
SELECT continuum_add_constraint('milestones', 'milestones_verified_has_evidence', $c$CHECK (
  status <> 'verified' OR (input_fingerprint IS NOT NULL AND evidence_ref IS NOT NULL
                           AND verified_at IS NOT NULL))$c$);
SELECT continuum_add_constraint('actions', 'actions_status_valid', $c$CHECK (status IN (
  'proposed', 'awaiting_approval', 'authorized', 'in_flight', 'confirmed', 'failed_clean',
  'unknown', 'needs_human', 'rejected', 'skipped'))$c$);
SELECT continuum_add_constraint('actions', 'actions_confirmed_has_outcome',
  $c$CHECK (status <> 'confirmed' OR outcome_ref IS NOT NULL)$c$);
SELECT continuum_add_constraint('actions', 'actions_args_digest',
  $c$CHECK (args_sha256 LIKE 'sha256:%')$c$);
SELECT continuum_add_constraint('action_attempts', 'attempts_status_valid',
  $c$CHECK (status IN ('started', 'confirmed', 'failed_clean', 'ambiguous'))$c$);
SELECT continuum_add_constraint('action_attempts', 'attempts_numbers_positive',
  'CHECK (attempt_no >= 1 AND dispatch_owner_epoch >= 1)');
-- An attempt is finished exactly when it has left the started state.
SELECT continuum_add_constraint('action_attempts', 'attempts_finished_iff_terminal',
  $c$CHECK ((status = 'started') = (finished_at IS NULL))$c$);
SELECT continuum_add_constraint('artifacts', 'artifacts_state_valid',
  $c$CHECK (state IN ('present', 'drifted', 'missing'))$c$);
SELECT continuum_add_constraint('artifacts', 'artifacts_hash_and_size',
  $c$CHECK (sha256 ~ '^[0-9a-f]{64}$' AND byte_size >= 0)$c$);
SELECT continuum_add_constraint('approvals', 'approvals_decision_valid',
  $c$CHECK (decision IS NULL OR decision IN ('approved', 'rejected'))$c$);
SELECT continuum_add_constraint('usage_totals', 'usage_nonnegative', $c$CHECK (
  model_calls >= 0 AND tokens_reported >= 0 AND cost_known_usd >= 0 AND recoveries >= 0
  AND active_elapsed_ms >= 0)$c$);

-- Leases use fractional seconds (rounding to whole seconds shortened leases).
ALTER TABLE run_leases ALTER COLUMN expires_at_unix TYPE DOUBLE PRECISION;

CREATE INDEX IF NOT EXISTS idx_model_sessions_run ON model_sessions(run_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_run ON artifacts(run_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_action ON artifacts(producing_action_id);
-- Recovery scans for attempts that started but never recorded an outcome.
CREATE INDEX IF NOT EXISTS idx_attempts_started ON action_attempts(action_id)
  WHERE status = 'started';

-- ---------------------------------------------------------------------------
-- Coding-session continuity (schema versions 3-4, docs/02 s10).
-- A coding agent's work in a repository survives model switches and new chats:
-- an append-only journal per session, plus checks that only a human registers.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS coding_sessions (
  session_id TEXT PRIMARY KEY,
  repo_root  TEXT NOT NULL,                   -- absolute, resolved path
  goal       TEXT NOT NULL,
  status     TEXT NOT NULL,                   -- active | closed
  last_seq   BIGINT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS coding_events (
  session_id   TEXT NOT NULL REFERENCES coding_sessions(session_id),
  seq          BIGINT NOT NULL,
  type         TEXT NOT NULL,
  actor        TEXT NOT NULL,                 -- agent label (self-reported) or human:<id>
  payload_json JSONB NOT NULL,
  occurred_at  TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (session_id, seq)
);

-- Schema v5: history stays append-only, with one audited exception. A human-requested
-- erasure (`continuum coding forget`) deletes a whole session inside a transaction that
-- set continuum.erasure = 'on' locally and records a content-free tombstone. Updates are
-- never allowed; deletes outside such a transaction are rejected.
CREATE OR REPLACE FUNCTION continuum_coding_events_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_setting('continuum.erasure', true) = 'on' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'coding events are append-only (erasure only via continuum coding forget)';
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS coding_events_immutable ON coding_events;
CREATE TRIGGER coding_events_immutable BEFORE UPDATE OR DELETE ON coding_events
  FOR EACH ROW EXECUTE FUNCTION continuum_coding_events_guard();
DROP TRIGGER IF EXISTS coding_events_no_truncate ON coding_events;
CREATE TRIGGER coding_events_no_truncate BEFORE TRUNCATE ON coding_events
  FOR EACH STATEMENT EXECUTE FUNCTION continuum_events_immutable();

-- Verification commands are registered by a human operator, never by an agent.
CREATE TABLE IF NOT EXISTS coding_checks (
  repo_root       TEXT NOT NULL,
  name            TEXT NOT NULL,
  argv_json       JSONB NOT NULL,             -- executed without a shell
  timeout_seconds INTEGER NOT NULL,
  registered_by   TEXT NOT NULL,
  registered_at   TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (repo_root, name)
);

SELECT continuum_add_constraint('coding_sessions', 'coding_sessions_status_valid',
  $c$CHECK (status IN ('active', 'closed'))$c$);
-- The list of event types is set once, further down (schema v6+ block): re-adding an
-- older, shorter list here failed on any database that already held newer events.
SELECT continuum_add_constraint('coding_events', 'coding_events_seq_positive',
  'CHECK (seq > 0)');
SELECT continuum_add_constraint('coding_checks', 'coding_checks_timeout_positive',
  'CHECK (timeout_seconds BETWEEN 1 AND 3600)');

CREATE INDEX IF NOT EXISTS idx_coding_sessions_repo ON coding_sessions(repo_root, status);

-- Schema v4: the same repository at another path (another machine, a cloud container,
-- a re-cloned checkout) is recognised by its normalized remote URL, never by guessing.
ALTER TABLE coding_sessions ADD COLUMN IF NOT EXISTS repo_key TEXT;  -- NULL: no remote
ALTER TABLE coding_checks ADD COLUMN IF NOT EXISTS repo_key TEXT;
CREATE INDEX IF NOT EXISTS idx_coding_sessions_key ON coding_sessions(repo_key, status);
CREATE INDEX IF NOT EXISTS idx_coding_checks_key ON coding_checks(repo_key, name);

-- Schema v5: what was erased, by whom, when and why. No content: the session id, a digest
-- of the repository path, and how many events were removed. Append-only.
CREATE TABLE IF NOT EXISTS coding_erasures (
  erasure_id     TEXT PRIMARY KEY,
  session_id     TEXT NOT NULL,
  repo_digest    TEXT NOT NULL,
  events_erased  BIGINT NOT NULL,
  erased_by      TEXT NOT NULL,
  reason         TEXT NOT NULL,
  erased_at      TIMESTAMPTZ NOT NULL
);
DROP TRIGGER IF EXISTS coding_erasures_immutable ON coding_erasures;
CREATE TRIGGER coding_erasures_immutable BEFORE UPDATE OR DELETE ON coding_erasures
  FOR EACH ROW EXECUTE FUNCTION continuum_events_immutable();
-- Captured chat messages are deduplicated by their key (re-imports are idempotent).
CREATE INDEX IF NOT EXISTS idx_coding_events_capture_key ON coding_events
  (session_id, (payload_json->>'key')) WHERE type = 'ChatCaptured';

-- Schema v5: one database, many people (D-040). Each person connects as their own
-- PostgreSQL role; a session, a check and a tombstone belong to the role that created them,
-- and row-level security shows every other role only its own rows. Events are visible
-- exactly when their session is. The schema owner (the operator who ran db-init) is not
-- subject to RLS and administers everyone; superusers always bypass RLS.
ALTER TABLE coding_sessions ADD COLUMN IF NOT EXISTS owner_role TEXT NOT NULL
  DEFAULT current_user;
ALTER TABLE coding_checks ADD COLUMN IF NOT EXISTS owner_role TEXT NOT NULL
  DEFAULT current_user;
ALTER TABLE coding_erasures ADD COLUMN IF NOT EXISTS owner_role TEXT NOT NULL
  DEFAULT current_user;
CREATE INDEX IF NOT EXISTS idx_coding_sessions_owner ON coding_sessions(owner_role, status);
-- Two people may register a check with the same name for the same path.
DO $$
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM pg_constraint c JOIN pg_attribute a
        ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
      WHERE c.conrelid = 'coding_checks'::regclass AND c.contype = 'p'
        AND a.attname = 'owner_role') THEN
    ALTER TABLE coding_checks DROP CONSTRAINT IF EXISTS coding_checks_pkey;
    ALTER TABLE coding_checks ADD CONSTRAINT coding_checks_pkey
      PRIMARY KEY (owner_role, repo_root, name);
  END IF;
END;
$$;

ALTER TABLE coding_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE coding_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE coding_checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE coding_erasures ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS coding_sessions_own ON coding_sessions;
CREATE POLICY coding_sessions_own ON coding_sessions
  USING (owner_role = current_user) WITH CHECK (owner_role = current_user);
DROP POLICY IF EXISTS coding_checks_own ON coding_checks;
CREATE POLICY coding_checks_own ON coding_checks
  USING (owner_role = current_user) WITH CHECK (owner_role = current_user);
DROP POLICY IF EXISTS coding_erasures_own ON coding_erasures;
CREATE POLICY coding_erasures_own ON coding_erasures
  USING (owner_role = current_user) WITH CHECK (owner_role = current_user);
-- The subquery is itself filtered by the sessions policy.
DROP POLICY IF EXISTS coding_events_own ON coding_events;
CREATE POLICY coding_events_own ON coding_events
  USING (EXISTS (SELECT 1 FROM coding_sessions s WHERE s.session_id = coding_events.session_id))
  WITH CHECK (EXISTS (SELECT 1 FROM coding_sessions s
                      WHERE s.session_id = coding_events.session_id));


-- Schema v6: everything the agent did (D-042). Tool calls as the app reported them, what
-- each changed in the working copy, compaction; full outputs and diffs as content-addressed
-- blobs owned by the session (same row-level security and human-only erasure as events).
ALTER TABLE coding_events DROP CONSTRAINT IF EXISTS coding_events_type_valid;
SELECT continuum_add_constraint('coding_events', 'coding_events_type_valid', $c$CHECK (type IN (
  'SessionStarted', 'AgentJoined', 'TaskAdded', 'TaskStatusChanged', 'NoteRecorded',
  'CheckpointCaptured', 'CheckRan', 'ChatCaptured', 'SessionClosed', 'ToolCallStarted',
  'ToolCallFinished', 'ToolCallUnresolved', 'ToolCallResolved', 'FileImpactObserved',
  'CompactionObserved', 'SubagentReported', 'ChatWithdrawn', 'WorkingMemoryUpdated'))$c$);
CREATE INDEX IF NOT EXISTS idx_coding_events_call_key ON coding_events
  (session_id, (payload_json->>'call_key'), type) WHERE payload_json ? 'call_key';

CREATE TABLE IF NOT EXISTS coding_blobs (
  session_id    TEXT NOT NULL REFERENCES coding_sessions(session_id),
  digest        TEXT NOT NULL,                -- sha256 of the stored (redacted) content
  media_type    TEXT NOT NULL,                -- text/plain | text/x-diff | application/json
  chars         BIGINT NOT NULL,              -- length of the redacted original
  content       TEXT NOT NULL,                -- head and tail when longer than the cap
  truncated     BOOLEAN NOT NULL DEFAULT false,
  created_at    TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (session_id, digest)
);
DROP TRIGGER IF EXISTS coding_blobs_immutable ON coding_blobs;
CREATE TRIGGER coding_blobs_immutable BEFORE UPDATE OR DELETE ON coding_blobs
  FOR EACH ROW EXECUTE FUNCTION continuum_coding_events_guard();
DROP TRIGGER IF EXISTS coding_blobs_no_truncate ON coding_blobs;
CREATE TRIGGER coding_blobs_no_truncate BEFORE TRUNCATE ON coding_blobs
  FOR EACH STATEMENT EXECUTE FUNCTION continuum_events_immutable();
ALTER TABLE coding_blobs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS coding_blobs_own ON coding_blobs;
CREATE POLICY coding_blobs_own ON coding_blobs
  USING (EXISTS (SELECT 1 FROM coding_sessions s WHERE s.session_id = coding_blobs.session_id))
  WITH CHECK (EXISTS (SELECT 1 FROM coding_sessions s
                      WHERE s.session_id = coding_blobs.session_id));

-- Full-text recall over everything remembered (D-043): every string in an event, and the
-- first 64 KiB of every blob (a tsvector is bounded; recall still finds the blob's event).
ALTER TABLE coding_events ADD COLUMN IF NOT EXISTS search tsvector
  GENERATED ALWAYS AS (jsonb_to_tsvector('english'::regconfig, payload_json, '["string"]'))
  STORED;
CREATE INDEX IF NOT EXISTS idx_coding_events_search ON coding_events USING gin (search);
ALTER TABLE coding_blobs ADD COLUMN IF NOT EXISTS search tsvector
  GENERATED ALWAYS AS (to_tsvector('english'::regconfig, CASE WHEN length(content) <= 131072
    THEN content ELSE left(content, 65536) || ' ' || right(content, 65536) END)) STORED;
CREATE INDEX IF NOT EXISTS idx_coding_blobs_search ON coding_blobs USING gin (search);

-- Schema v8: working memory (D-048). A model-written understanding of the session,
-- stored as a session blob and a WorkingMemoryUpdated event (in the type check above).
-- Schema v7: lossless capture (D-046). Images and documents from chats and tool results
-- are stored as bytes, owned by the session (same row-level security, immutability and
-- human-only erasure as events). Messages on an abandoned branch (rewound, or edited
-- and resent) are withdrawn by an appended event (ChatWithdrawn, in the type check
-- above), never edited.
CREATE TABLE IF NOT EXISTS coding_media (
  session_id    TEXT NOT NULL REFERENCES coding_sessions(session_id),
  digest        TEXT NOT NULL,                -- sha256 of the bytes
  media_type    TEXT NOT NULL,                -- image/png | image/jpeg | application/pdf ...
  bytes         BIGINT NOT NULL,
  width         INTEGER,
  height        INTEGER,
  content       BYTEA NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (session_id, digest)
);
DROP TRIGGER IF EXISTS coding_media_immutable ON coding_media;
CREATE TRIGGER coding_media_immutable BEFORE UPDATE OR DELETE ON coding_media
  FOR EACH ROW EXECUTE FUNCTION continuum_coding_events_guard();
DROP TRIGGER IF EXISTS coding_media_no_truncate ON coding_media;
CREATE TRIGGER coding_media_no_truncate BEFORE TRUNCATE ON coding_media
  FOR EACH STATEMENT EXECUTE FUNCTION continuum_events_immutable();
ALTER TABLE coding_media ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS coding_media_own ON coding_media;
CREATE POLICY coding_media_own ON coding_media
  USING (EXISTS (SELECT 1 FROM coding_sessions s WHERE s.session_id = coding_media.session_id))
  WITH CHECK (EXISTS (SELECT 1 FROM coding_sessions s
                      WHERE s.session_id = coding_media.session_id));

-- ---------------------------------------------------------------------------
-- Schema v9: the app (D-057). A chat, a task and a workflow run are all one thing, a
-- *job*: an append-only list of events, and one row that is the fold of those events
-- (``payload_json->'state'``), written in the same transaction. ``machine`` is the computer
-- a job runs on: two computers sharing a database never run each other's work.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app_machines (
  machine    TEXT NOT NULL,
  owner_role TEXT NOT NULL DEFAULT current_user,
  epoch      BIGINT NOT NULL,                 -- fencing: raised by every new app process
  PRIMARY KEY (owner_role, machine)
);

CREATE TABLE IF NOT EXISTS app_workflows (
  workflow_id   TEXT PRIMARY KEY,
  owner_role    TEXT NOT NULL DEFAULT current_user,
  machine       TEXT NOT NULL,
  name          TEXT NOT NULL,
  project       TEXT,
  steps_json    JSONB NOT NULL,               -- [{"text", "check"}]
  schedule_json JSONB,                        -- NULL: started by hand
  next_due      TIMESTAMPTZ,
  note          TEXT,
  created_at    TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS app_jobs (
  job_id      TEXT PRIMARY KEY,
  owner_role  TEXT NOT NULL DEFAULT current_user,
  machine     TEXT NOT NULL,
  kind        TEXT NOT NULL,                  -- chat | task
  title       TEXT NOT NULL,
  project     TEXT,                           -- NULL: a chat about no project
  steps_json  JSONB NOT NULL,
  workflow_id TEXT,
  due_at      TIMESTAMPTZ,                    -- the scheduled occurrence this job is
  status      TEXT NOT NULL,
  step        INTEGER NOT NULL DEFAULT 0,
  note        TEXT,
  wait_until  TIMESTAMPTZ,
  last_seq    BIGINT NOT NULL DEFAULT 0,
  created_at  TIMESTAMPTZ NOT NULL,
  updated_at  TIMESTAMPTZ NOT NULL,
  UNIQUE (workflow_id, due_at)                -- one occurrence, one job
);

CREATE TABLE IF NOT EXISTS app_events (
  job_id       TEXT NOT NULL REFERENCES app_jobs(job_id),
  seq          BIGINT NOT NULL,
  type         TEXT NOT NULL,
  payload_json JSONB NOT NULL,
  occurred_at  TIMESTAMPTZ NOT NULL,
  search       tsvector GENERATED ALWAYS AS
    (jsonb_to_tsvector('english'::regconfig, payload_json - 'state', '["string"]')) STORED,
  PRIMARY KEY (job_id, seq)
);

-- An outside action an agent asked for. Only Continuum runs it, once, after a person said yes.
CREATE TABLE IF NOT EXISTS app_actions (
  action_id     TEXT PRIMARY KEY,
  job_id        TEXT NOT NULL REFERENCES app_jobs(job_id),
  operation_key TEXT NOT NULL,                -- step, command and state of the project
  command       TEXT NOT NULL,
  status        TEXT NOT NULL,
  exit_code     INTEGER,
  output        TEXT,
  created_at    TIMESTAMPTZ NOT NULL,
  updated_at    TIMESTAMPTZ NOT NULL,
  UNIQUE (job_id, operation_key)
);
SELECT continuum_add_constraint('app_jobs', 'app_jobs_status_valid', $c$CHECK (status IN (
  'queued', 'running', 'waiting', 'needs_you', 'open', 'done', 'cancelled'))$c$);
SELECT continuum_add_constraint('app_jobs', 'app_jobs_kind_valid',
  $c$CHECK (kind IN ('chat', 'task'))$c$);
SELECT continuum_add_constraint('app_actions', 'app_actions_status_valid', $c$CHECK (status IN (
  'proposed', 'approved', 'rejected', 'in_flight', 'done', 'failed', 'unknown'))$c$);
CREATE INDEX IF NOT EXISTS idx_app_jobs_status ON app_jobs(machine, status);
CREATE INDEX IF NOT EXISTS idx_app_actions_job ON app_actions(job_id);
CREATE INDEX IF NOT EXISTS idx_app_events_search ON app_events USING gin (search);
DROP TRIGGER IF EXISTS app_events_immutable ON app_events;
CREATE TRIGGER app_events_immutable BEFORE UPDATE OR DELETE ON app_events
  FOR EACH ROW EXECUTE FUNCTION continuum_coding_events_guard();
DROP TRIGGER IF EXISTS app_events_no_truncate ON app_events;
CREATE TRIGGER app_events_no_truncate BEFORE TRUNCATE ON app_events
  FOR EACH STATEMENT EXECUTE FUNCTION continuum_events_immutable();

ALTER TABLE app_machines ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_workflows ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_actions ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS app_machines_own ON app_machines;
CREATE POLICY app_machines_own ON app_machines
  USING (owner_role = current_user) WITH CHECK (owner_role = current_user);
DROP POLICY IF EXISTS app_workflows_own ON app_workflows;
CREATE POLICY app_workflows_own ON app_workflows
  USING (owner_role = current_user) WITH CHECK (owner_role = current_user);
DROP POLICY IF EXISTS app_jobs_own ON app_jobs;
CREATE POLICY app_jobs_own ON app_jobs
  USING (owner_role = current_user) WITH CHECK (owner_role = current_user);
DROP POLICY IF EXISTS app_events_own ON app_events;
CREATE POLICY app_events_own ON app_events
  USING (EXISTS (SELECT 1 FROM app_jobs j WHERE j.job_id = app_events.job_id))
  WITH CHECK (EXISTS (SELECT 1 FROM app_jobs j WHERE j.job_id = app_events.job_id));
DROP POLICY IF EXISTS app_actions_own ON app_actions;
CREATE POLICY app_actions_own ON app_actions
  USING (EXISTS (SELECT 1 FROM app_jobs j WHERE j.job_id = app_actions.job_id))
  WITH CHECK (EXISTS (SELECT 1 FROM app_jobs j WHERE j.job_id = app_actions.job_id));
