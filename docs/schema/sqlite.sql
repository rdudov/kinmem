-- Kinmem schema template for SQLite: run once on the database your chat already uses.
--
-- Adjust before running: `messages` is your chat table, `assistant_id` and `user_id` are your
-- keys for the assistant and the user (any type; the library passes them as text). Keep the
-- other names, or use your own in the ConversationLog you write over these tables.
-- What each column means: docs/STORAGE.md.
--
-- The summaries, queue and kinmem_* tables below are exactly what Kinmem's reference
-- SQLiteConversationLog and SQLiteProfileStore create (tests/test_schema_templates.py checks it),
-- so SQLiteProfileStore can be opened on the migrated database as it is.

-- 1. Your chat table: the four columns Kinmem uses. `id` must be a unique positive integer,
--    `timestamp` ISO 8601 text, `role` 'user' or 'assistant', `content` the exact text.
ALTER TABLE messages ADD COLUMN memory_context_only INTEGER NOT NULL DEFAULT 0;  -- you: forwarded or unattributed text
ALTER TABLE messages ADD COLUMN reply_to INTEGER;                                -- you: the message this one answers
ALTER TABLE messages ADD COLUMN aggregate_id INTEGER;                            -- Kinmem: the summary covering it
ALTER TABLE messages ADD COLUMN keywords TEXT NOT NULL DEFAULT '';               -- Kinmem: search phrases, one per line
CREATE INDEX IF NOT EXISTS messages_kinmem_unsummarized ON messages(assistant_id, user_id, aggregate_id);
CREATE INDEX IF NOT EXISTS messages_kinmem_order ON messages(assistant_id, user_id, id);         -- the messages before one

-- 2. Summaries (L1), written by your save_l1_batch. `id` is unique across users.
CREATE TABLE IF NOT EXISTS kinmem_summaries(
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    messages_count INTEGER NOT NULL
);

-- 3. Queue of profile-writer batches: message IDs only (a JSON object in `sources`), FIFO per
--    user by `id`. `retry_at` is a Unix time; the library raises `failures`.
CREATE TABLE IF NOT EXISTS kinmem_batches(
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    sources TEXT NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0,
    retry_at REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS kinmem_batches_fifo ON kinmem_batches(assistant_id, user_id, id);
-- A profile-level pause for hosts that implement RecoveryQueue.
CREATE TABLE IF NOT EXISTS kinmem_write_pauses(
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY(assistant_id, user_id)
);

-- 4. Kinmem's own tables (ProfileStore): cards and stories in the profile JSON, the archive,
--    replaced story events. SQLiteProfileStore creates them itself if they are missing.
CREATE TABLE IF NOT EXISTS kinmem_profiles(
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    profile TEXT NOT NULL,
    PRIMARY KEY (assistant_id, user_id)
);
CREATE TABLE IF NOT EXISTS kinmem_archive_topics(
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    PRIMARY KEY (assistant_id, user_id, topic_id)
);
CREATE TABLE IF NOT EXISTS kinmem_compacted_events(
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    entry TEXT NOT NULL
);
