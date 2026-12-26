-- Kinmem schema template for PostgreSQL: run once on the database your chat already uses.
--
-- Adjust before running: `messages` is your chat table, `assistant_id` and `user_id` are your
-- keys for the assistant and the user (here text; use your types). Keep the other names, or use
-- your own in the ConversationLog and ProfileStore you write over these tables.
-- What each column means: docs/STORAGE.md. Kinmem ships no PostgreSQL adapter: you implement
-- ConversationLog (with SearchableLog) and ProfileStore over these tables (docs/INTEGRATION.md).

BEGIN;

-- 1. Your chat table: the four columns Kinmem uses. `id` must be a unique positive integer,
--    the timestamp ISO 8601 when you pass it, `role` 'user' or 'assistant', `content` the exact text.
ALTER TABLE messages
    ADD COLUMN IF NOT EXISTS memory_context_only boolean NOT NULL DEFAULT false,  -- you: forwarded or unattributed text
    ADD COLUMN IF NOT EXISTS reply_to bigint,                                     -- you: the message this one answers
    ADD COLUMN IF NOT EXISTS aggregate_id bigint,                                 -- Kinmem: the summary covering it
    ADD COLUMN IF NOT EXISTS keywords text NOT NULL DEFAULT '';                   -- Kinmem: search phrases, one per line
CREATE INDEX IF NOT EXISTS messages_kinmem_unsummarized ON messages (assistant_id, user_id, aggregate_id);
CREATE INDEX IF NOT EXISTS messages_kinmem_order ON messages (assistant_id, user_id, id);        -- the messages before one

-- 2. Summaries (L1), written by your save_l1_batch. `id` is unique across users.
CREATE TABLE IF NOT EXISTS kinmem_summaries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assistant_id text NOT NULL,
    user_id text NOT NULL,
    content text NOT NULL,
    messages_count integer NOT NULL
);
CREATE INDEX IF NOT EXISTS kinmem_summaries_user ON kinmem_summaries (assistant_id, user_id, id);

-- 3. Queue of profile-writer batches: message IDs only, FIFO per user by `id`.
--    The library raises `failures`; `retry_at` is yours to set on a deferral.
CREATE TABLE IF NOT EXISTS kinmem_batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assistant_id text NOT NULL,
    user_id text NOT NULL,
    token text NOT NULL UNIQUE,
    sources jsonb NOT NULL,                   -- {"new": [ids], "previous": [ids]}
    failures integer NOT NULL DEFAULT 0,
    retry_at timestamptz NOT NULL DEFAULT 'epoch'
);
CREATE INDEX IF NOT EXISTS kinmem_batches_head ON kinmem_batches (assistant_id, user_id, id);

-- A profile-level pause for hosts that implement RecoveryQueue.
CREATE TABLE IF NOT EXISTS kinmem_write_pauses(
    assistant_id text NOT NULL,
    user_id text NOT NULL,
    state text NOT NULL,
    PRIMARY KEY(assistant_id, user_id)
);

-- 4. Kinmem's tables, written through your ProfileStore: cards and stories in the profile JSON,
--    the archive, replaced story events. The JSON columns are text, not jsonb, so the stored
--    bytes stay exactly as written. `version` is the optimistic lock: save with
--    UPDATE ... WHERE version = <loaded>, and start a new profile at a version no earlier profile
--    of that user had (for example from kinmem_profile_versions).
CREATE SEQUENCE IF NOT EXISTS kinmem_profile_versions;
CREATE TABLE IF NOT EXISTS kinmem_profiles (
    assistant_id text NOT NULL,
    user_id text NOT NULL,
    version bigint NOT NULL,
    profile text NOT NULL,
    PRIMARY KEY (assistant_id, user_id)
);
CREATE TABLE IF NOT EXISTS kinmem_archive_topics (
    assistant_id text NOT NULL,
    user_id text NOT NULL,
    topic_id text NOT NULL,
    topic text NOT NULL,
    PRIMARY KEY (assistant_id, user_id, topic_id)
);
CREATE TABLE IF NOT EXISTS kinmem_compacted_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assistant_id text NOT NULL,
    user_id text NOT NULL,
    entry text NOT NULL
);
CREATE INDEX IF NOT EXISTS kinmem_compacted_events_user ON kinmem_compacted_events (assistant_id, user_id);

COMMIT;
