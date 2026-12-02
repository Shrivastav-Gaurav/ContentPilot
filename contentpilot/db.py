import os
import sqlite3
import time

from contentpilot import config

_DB_PATH = config.DB_PATH

_SCHEMA_VERSION = 1

_MIGRATIONS = {
    1: """
        CREATE TABLE sources (
            id INTEGER PRIMARY KEY,
            source_type TEXT NOT NULL,
            external_id TEXT,
            canonical_url TEXT NOT NULL UNIQUE,
            title TEXT,
            author_id INTEGER REFERENCES authors(id),
            channel_id TEXT,
            published_at INTEGER,
            fetched_at INTEGER,
            language TEXT,
            duration_sec INTEGER,
            raw_text TEXT,
            content_hash TEXT,
            fetch_status TEXT,
            fetch_error TEXT
        );

        CREATE TABLE authors (
            id INTEGER PRIMARY KEY,
            name TEXT,
            youtube_channel_id TEXT,
            linkedin_url TEXT
        );

        CREATE TABLE cards (
            id INTEGER PRIMARY KEY,
            source_id INTEGER REFERENCES sources(id),
            lens TEXT,
            prompt_version TEXT,
            schema_version INTEGER,
            model TEXT,
            extraction_json TEXT,
            summary TEXT,
            status TEXT,
            error TEXT,
            tokens_in INTEGER,
            tokens_out INTEGER,
            cost_usd REAL,
            extracted_at INTEGER,
            embedded_at INTEGER,
            UNIQUE(source_id, lens, prompt_version)
        );

        CREATE TABLE tags (
            id INTEGER PRIMARY KEY,
            name TEXT UNIQUE
        );

        CREATE TABLE card_tags (
            card_id INTEGER,
            tag_id INTEGER,
            tag_source TEXT,
            PRIMARY KEY (card_id, tag_id)
        );

        CREATE TABLE ingest_jobs (
            id INTEGER PRIMARY KEY,
            job_type TEXT,
            target TEXT,
            status TEXT,
            attempts INTEGER,
            last_error TEXT,
            created_at INTEGER,
            finished_at INTEGER
        );
    """,
    2: """
        ALTER TABLE ingest_jobs ADD COLUMN total_items INTEGER DEFAULT 0;
        ALTER TABLE ingest_jobs ADD COLUMN done_items INTEGER DEFAULT 0;
        ALTER TABLE ingest_jobs ADD COLUMN failed_items INTEGER DEFAULT 0;
        ALTER TABLE ingest_jobs ADD COLUMN cost_usd REAL DEFAULT 0;
        ALTER TABLE ingest_jobs ADD COLUMN cost_cap_usd REAL;
        ALTER TABLE ingest_jobs ADD COLUMN started_at INTEGER;

        CREATE TABLE ingest_job_items (
            id INTEGER PRIMARY KEY,
            job_id INTEGER NOT NULL REFERENCES ingest_jobs(id),
            source_url TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            card_id INTEGER REFERENCES cards(id),
            updated_at INTEGER
        );

        CREATE INDEX idx_ingest_job_items_job_id ON ingest_job_items(job_id);
        CREATE INDEX idx_ingest_job_items_status ON ingest_job_items(status);
    """,
    3: """
        ALTER TABLE sources ADD COLUMN saved_at INTEGER;

        CREATE TABLE card_flags (
            card_id INTEGER NOT NULL REFERENCES cards(id),
            flag TEXT NOT NULL CHECK (flag IN ('study', 'build', 'apply', 'share')),
            flagged_at INTEGER NOT NULL,
            PRIMARY KEY (card_id, flag)
        );
    """,
    4: """
        -- key_learnings_text holds the flattened JSON array (key_learnings)
        -- as space-joined text; populated by the app (not a generated column)
        -- since extraction_json's structure isn't directly FTS-indexable.
        CREATE VIRTUAL TABLE cards_fts USING fts5(
            card_id UNINDEXED,
            summary,
            key_learnings_text
        );
    """,
    5: """
        CREATE TABLE IF NOT EXISTS card_chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_card_chats_card_id ON card_chats(card_id);
    """,
    6: """
        -- ContentPilot v3 (copilot): post type, status, due dates, actions,
        -- job tracking, cached outputs, prep notebook, full-text search.
        ALTER TABLE sources ADD COLUMN intent TEXT;

        CREATE TABLE post_state (
            source_id INTEGER PRIMARY KEY REFERENCES sources(id),
            post_type TEXT CHECK (post_type IN ('job', 'learning', 'post_idea', 'tool', 'noise')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'done', 'read', 'parked', 'archived', 'dismissed')),
            summary TEXT,
            suggested_action TEXT,
            role_title TEXT,
            due_at INTEGER,
            reminders_sent INTEGER NOT NULL DEFAULT 0,
            snoozed_until INTEGER,
            triage_version TEXT,
            updated_at INTEGER
        );
        CREATE INDEX idx_post_state_status ON post_state(status, due_at);

        CREATE TABLE actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL REFERENCES sources(id),
            action TEXT NOT NULL,
            destination TEXT,
            note TEXT,
            created_at INTEGER NOT NULL,
            undone_at INTEGER
        );
        CREATE INDEX idx_actions_source ON actions(source_id);
        CREATE INDEX idx_actions_created ON actions(created_at);

        CREATE TABLE job_tracking (
            source_id INTEGER PRIMARY KEY REFERENCES sources(id),
            fit_score INTEGER,
            fit_reason TEXT,
            user_status TEXT NOT NULL DEFAULT 'not_started'
                CHECK (user_status IN ('not_started', 'in_progress', 'applied', 'deferred', 'not_a_fit')),
            note TEXT,
            deferred_until INTEGER,
            pack_copied_at INTEGER,
            updated_at INTEGER
        );

        CREATE TABLE outputs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            cache_key TEXT NOT NULL,
            prompt_version TEXT NOT NULL,
            content_json TEXT NOT NULL,
            model TEXT,
            cost_usd REAL,
            created_at INTEGER NOT NULL,
            UNIQUE (kind, cache_key, prompt_version)
        );

        CREATE TABLE prep_topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            sort_order INTEGER
        );

        CREATE TABLE prep_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic_id INTEGER NOT NULL REFERENCES prep_topics(id),
            source_id INTEGER REFERENCES sources(id),
            text TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );

        CREATE TABLE settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE VIRTUAL TABLE posts_fts USING fts5(
            source_id UNINDEXED,
            title,
            publisher,
            body,
            topics,
            notes,
            tokenize = 'unicode61 remove_diacritics 2'
        );
    """,
    7: """
        -- Meaning-based search without Chroma: one vector per post or prep note.
        -- kind = 'post' (item_id = sources.id) or 'prep_note' (item_id = prep_notes.id).
        CREATE TABLE embeddings (
            kind TEXT NOT NULL CHECK (kind IN ('post', 'prep_note')),
            item_id INTEGER NOT NULL,
            model TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vector BLOB NOT NULL,
            text_hash TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (kind, item_id)
        );
    """,
    8: """
        -- All spend in one place: copy past card-extraction costs into outputs,
        -- dated when they were spent (so today's cap is unaffected).
        INSERT OR IGNORE INTO outputs (kind, cache_key, prompt_version, content_json, model, cost_usd, created_at)
        SELECT 'extraction', 'card:' || id || '@' || COALESCE(extracted_at, 0), COALESCE(prompt_version, '?'),
               '{"backfilled": true}', model, cost_usd, COALESCE(extracted_at, 0)
        FROM cards WHERE cost_usd IS NOT NULL;
    """,
    9: """
        -- Sprint 5: one row per digest per local (Asia/Kolkata) day. The primary key is the
        -- once-per-day guard: a restart or a second worker pass cannot send a second email.
        -- The per-post reminder counter is post_state.reminders_sent (exists since migration 3).
        CREATE TABLE digest_log (
            kind TEXT NOT NULL CHECK (kind IN ('daily', 'weekly')),
            day TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed', 'skipped')),
            items INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (kind, day)
        );
    """,
    10: """
        -- Sprint 6a: the knowledge document. One current document, topics with permanent ids,
        -- the batch of posts waiting to go into it, and a record of every export and replaced document.
        CREATE TABLE knowledge_topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sort_order INTEGER,
            is_system INTEGER NOT NULL DEFAULT 0,
            merged_into INTEGER REFERENCES knowledge_topics(id),
            created_at INTEGER
        );
        -- Unsorted is permanent (id 1). It never has a section in the document.
        INSERT INTO knowledge_topics (id, name, sort_order, is_system, created_at) VALUES (1, 'Unsorted', -1, 1, 0);

        CREATE TABLE knowledge_doc (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            text TEXT NOT NULL,
            revision INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );

        CREATE TABLE knowledge_backups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            revision INTEGER NOT NULL,          -- revision of the replaced document
            text TEXT NOT NULL,
            reason TEXT,
            replaced_at INTEGER NOT NULL
        );

        CREATE TABLE knowledge_items (
            source_id INTEGER PRIMARY KEY REFERENCES sources(id),
            state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'incorporated', 'excluded')),
            incorporated_in_rev INTEGER,
            exclusion_reason TEXT,
            override INTEGER NOT NULL DEFAULT 0,  -- 1: include even if the relevance check rejected it
            added_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE INDEX idx_knowledge_items_state ON knowledge_items(state);

        CREATE TABLE knowledge_item_topics (
            source_id INTEGER NOT NULL REFERENCES knowledge_items(source_id) ON DELETE CASCADE,
            topic_id INTEGER NOT NULL REFERENCES knowledge_topics(id),
            PRIMARY KEY (source_id, topic_id)
        );

        CREATE TABLE knowledge_exports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            export_id TEXT NOT NULL UNIQUE,
            post_ids TEXT NOT NULL,             -- JSON list of source ids included
            section_hashes TEXT NOT NULL,       -- JSON {topic id: hash of that section when exported}
            base_rev INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            applied_at INTEGER,
            applied_rev INTEGER
        );
    """,
    11: """
        -- Restore previous must put back the posts an import excluded: remember which revision excluded them.
        ALTER TABLE knowledge_items ADD COLUMN excluded_in_rev INTEGER;
    """,
    12: """
        -- Sprint 6b: quick notes (a post stays pending but has a note in 'New, not yet reviewed'),
        -- the kind of each update record, and the bulk-run records (one row per run, doubles as the lock).
        ALTER TABLE knowledge_items ADD COLUMN noted_in_rev INTEGER;
        ALTER TABLE knowledge_exports ADD COLUMN kind TEXT NOT NULL DEFAULT 'export';
        CREATE TABLE knowledge_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT 'bulk',
            state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'applied', 'waiting', 'failed', 'declined')),
            export_id TEXT,
            base_rev INTEGER NOT NULL,
            post_ids TEXT NOT NULL,             -- JSON list of source ids sent
            sections TEXT NOT NULL,             -- JSON list of topic ids sent
            estimate_usd REAL,
            cost_usd REAL NOT NULL DEFAULT 0,
            model TEXT,
            message TEXT,
            result_text TEXT,                   -- the assembled returned document, kept while it waits for confirmation
            applied_rev INTEGER,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE INDEX idx_knowledge_runs_state ON knowledge_runs(state);
    """,
    13: """
        -- Sprint 7a: the weekly backup email is a third kind of mail in digest_log (same once-per-day guard),
        -- and the interview questions already shown in the daily email are remembered so none repeats until all were shown.
        BEGIN;
        CREATE TABLE digest_log_new (
            kind TEXT NOT NULL CHECK (kind IN ('daily', 'weekly', 'backup')),
            day TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed', 'skipped')),
            items INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (kind, day)
        );
        INSERT INTO digest_log_new (kind, day, status, items, error, created_at, updated_at)
            SELECT kind, day, status, items, error, created_at, updated_at FROM digest_log;
        DROP TABLE digest_log;
        ALTER TABLE digest_log_new RENAME TO digest_log;
        CREATE TABLE digest_questions (
            qkey TEXT PRIMARY KEY,
            topic_id INTEGER,
            shown_day TEXT NOT NULL,
            shown_at INTEGER NOT NULL
        );
        COMMIT;
    """,
}


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(_DB_PATH), exist_ok=True)
    conn = sqlite3.connect(_DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at INTEGER
        )
        """
    )


def _applied_versions(conn: sqlite3.Connection) -> set[int]:
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {row["version"] for row in rows}


def migrate() -> None:
    conn = _connect()
    try:
        _ensure_migrations_table(conn)
        applied = _applied_versions(conn)
        for version in sorted(_MIGRATIONS):
            if version in applied:
                continue
            conn.executescript(_MIGRATIONS[version])
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, int(time.time())),
            )
        conn.commit()
    finally:
        conn.close()


def get_connection() -> sqlite3.Connection:
    migrate()
    return _connect()
