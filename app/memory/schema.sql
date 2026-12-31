-- 若叶睦 · 长期记忆 —— SQLite schema
--
-- 设计对齐桌宠 2.0 已经跑通的记忆模型（见 docs/PET_SAVE_FORMAT.md）：
--   claim 槽位 + supersede + 证据账本，保证记忆「可修正、可追溯、不脑补」。
--
-- 时间统一存两份：iso（可读、给人看）与 epoch（可算、给排序用）。

-- R39 temporal columns and indexes are installed by ensure_r39_schema after legacy setup.
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA foreign_keys = ON;

-- ------------------------------------------------------------------ 元信息
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ------------------------------------------------------------- 原始对话记录
CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id        TEXT    NOT NULL DEFAULT 'default',
    conversation_id TEXT    NOT NULL,
    role            TEXT    NOT NULL,               -- user / assistant / system
    content         TEXT    NOT NULL,
    name            TEXT    NOT NULL DEFAULT '',
    iso             TEXT    NOT NULL,
    epoch           REAL    NOT NULL,
    is_proactive    INTEGER NOT NULL DEFAULT 0,
    onebot_msg_id   INTEGER,
    -- 已经被归纳进 episode 的消息会被标记，避免重复压缩
    consolidated    INTEGER NOT NULL DEFAULT 0,
    meta_json       TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_messages_conv   ON messages(conversation_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_ts     ON messages(epoch DESC);
CREATE INDEX IF NOT EXISTS idx_messages_uncons ON messages(consolidated, id);

-- ----------------------------------------------------------------- 情景记忆
CREATE TABLE IF NOT EXISTS episodes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id       TEXT    NOT NULL DEFAULT 'default',
    day            TEXT    NOT NULL,                -- YYYY-MM-DD
    time_of_day    TEXT    NOT NULL DEFAULT '',
    title          TEXT    NOT NULL,
    summary        TEXT    NOT NULL,
    user_state     TEXT    NOT NULL DEFAULT '',
    mutsumi_state  TEXT    NOT NULL DEFAULT '',
    emotion        TEXT    NOT NULL DEFAULT '',
    importance     REAL    NOT NULL DEFAULT 0.5,
    tags_json      TEXT    NOT NULL DEFAULT '[]',
    source         TEXT    NOT NULL DEFAULT 'compression',
    created_at     TEXT    NOT NULL,
    last_hit_at    TEXT,
    hit_count      INTEGER NOT NULL DEFAULT 0,
    archived       INTEGER NOT NULL DEFAULT 0,
    pinned         INTEGER NOT NULL DEFAULT 0,
    embedding      BLOB,
    -- ---- v2：memory packet ----
    packet_key        TEXT    NOT NULL DEFAULT '',
    thoughts          TEXT    NOT NULL DEFAULT '',
    event_elements    TEXT    NOT NULL DEFAULT '{}',
    location          TEXT    NOT NULL DEFAULT '',
    people_json       TEXT    NOT NULL DEFAULT '[]',
    compression_level INTEGER NOT NULL DEFAULT 0,
    time_prev_id      INTEGER,
    time_next_id      INTEGER,
    content_link_ids  TEXT    NOT NULL DEFAULT '[]',
    raw_archive_ref   TEXT    NOT NULL DEFAULT '',
    quotes_json       TEXT    NOT NULL DEFAULT '[]',
    unresolved_json   TEXT    NOT NULL DEFAULT '[]',
    sensory           TEXT    NOT NULL DEFAULT '',
    -- 读取/注入/实际使用分开计数；高频包自动锁定，不参与 GC
    retrieved_count   INTEGER NOT NULL DEFAULT 0,
    injected_count    INTEGER NOT NULL DEFAULT 0,
    used_count        INTEGER NOT NULL DEFAULT 0,
    last_retrieved_at TEXT,
    last_injected_at  TEXT,
    last_used_at      TEXT,
    lock_reason       TEXT    NOT NULL DEFAULT '',
    locked_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_episodes_day  ON episodes(world_id, day DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_arch ON episodes(archived, importance DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_chain ON episodes(world_id, created_at, id);

-- ------------------------------------------------------------------- 事实库
CREATE TABLE IF NOT EXISTS facts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id          TEXT    NOT NULL DEFAULT 'default',
    text              TEXT    NOT NULL,
    importance        REAL    NOT NULL DEFAULT 0.5,
    tags_json         TEXT    NOT NULL DEFAULT '[]',
    source_episode_id INTEGER REFERENCES episodes(id) ON DELETE SET NULL,
    source            TEXT    NOT NULL DEFAULT 'compression',
    created_at        TEXT    NOT NULL,
    last_hit_at       TEXT,
    hit_count         INTEGER NOT NULL DEFAULT 0,
    archived          INTEGER NOT NULL DEFAULT 0,
    pinned            INTEGER NOT NULL DEFAULT 0,
    fingerprint       TEXT,                          -- 去重用（规范化文本的 sha1）
    embedding         BLOB
);
CREATE INDEX IF NOT EXISTS idx_facts_world   ON facts(world_id, archived, importance DESC);
CREATE INDEX IF NOT EXISTS idx_facts_created ON facts(created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_facts_fp ON facts(world_id, fingerprint);

-- ----------------------------------------------------------- 画像断言（槽位）
CREATE TABLE IF NOT EXISTS claims (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id         TEXT    NOT NULL DEFAULT 'default',
    claim_id         TEXT    NOT NULL,
    category         TEXT    NOT NULL,               -- stable/recent/relationship/boundary/habit
    slot_key         TEXT    NOT NULL,
    text             TEXT    NOT NULL,
    persona_scope    TEXT    NOT NULL DEFAULT 'shared',
    status           TEXT    NOT NULL DEFAULT 'candidate', -- candidate/confirmed/superseded/forgotten
    support_score    INTEGER NOT NULL DEFAULT 0,
    dispute_score    INTEGER NOT NULL DEFAULT 0,
    first_seen       TEXT    NOT NULL,
    last_seen        TEXT    NOT NULL,
    confirmed_reason TEXT    NOT NULL DEFAULT '',
    superseded_by    TEXT    NOT NULL DEFAULT '',
    pinned           INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_claims_id   ON claims(world_id, claim_id);
CREATE INDEX IF NOT EXISTS idx_claims_slot        ON claims(world_id, category, slot_key, status);
CREATE INDEX IF NOT EXISTS idx_claims_status      ON claims(world_id, status);

-- --------------------------------------------------------------- 证据账本
CREATE TABLE IF NOT EXISTS evidence (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id           TEXT    NOT NULL DEFAULT 'default',
    evidence_id        TEXT    NOT NULL,
    claim_id           TEXT    NOT NULL,
    category           TEXT    NOT NULL DEFAULT '',
    slot_key           TEXT    NOT NULL DEFAULT '',
    value              TEXT    NOT NULL DEFAULT '',
    persona_scope      TEXT    NOT NULL DEFAULT 'shared',
    evidence_kind      TEXT    NOT NULL DEFAULT 'explicit', -- explicit/compression/inferred
    evidence_quote     TEXT    NOT NULL DEFAULT '',
    source_fingerprint TEXT    NOT NULL DEFAULT '',
    batch_id           TEXT    NOT NULL DEFAULT '',
    occurred_at        TEXT    NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_evidence_id ON evidence(world_id, evidence_id);
CREATE INDEX IF NOT EXISTS idx_evidence_claim    ON evidence(world_id, claim_id);

-- ------------------------------------------------------------- 候选画像
CREATE TABLE IF NOT EXISTS candidates (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id      TEXT    NOT NULL DEFAULT 'default',
    category      TEXT    NOT NULL DEFAULT 'stable',
    slot_key      TEXT    NOT NULL DEFAULT '',
    text          TEXT    NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'candidate',
    reinforcement INTEGER NOT NULL DEFAULT 1,
    first_seen    TEXT    NOT NULL,
    last_seen     TEXT    NOT NULL,
    source        TEXT    NOT NULL DEFAULT 'distillation',
    evidence      TEXT    NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_candidates_key ON candidates(world_id, slot_key, text);

-- ------------------------------------------------------------- 固定记忆
-- 手工维护、永不衰减、永远注入。这是"绝对不会忘"的那一层。
CREATE TABLE IF NOT EXISTS pinned (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id   TEXT    NOT NULL DEFAULT 'default',
    title      TEXT    NOT NULL,
    body       TEXT    NOT NULL,
    priority   INTEGER NOT NULL DEFAULT 100,
    created_at TEXT    NOT NULL,
    updated_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pinned_world ON pinned(world_id, priority DESC, id);

-- ------------------------------------------------------- 角色状态（每 world 一行）
CREATE TABLE IF NOT EXISTS state (
    world_id           TEXT PRIMARY KEY,
    mood               REAL    NOT NULL DEFAULT 0.0,     -- -100..100
    mood_baseline      REAL    NOT NULL DEFAULT 0.0,
    activity           TEXT    NOT NULL DEFAULT '',
    activity_updated   TEXT    NOT NULL DEFAULT '',
    attitude           TEXT    NOT NULL DEFAULT '',      -- 对用户的态度标签
    keywords           TEXT    NOT NULL DEFAULT '',
    recent_note        TEXT    NOT NULL DEFAULT '',
    relationship_stage TEXT    NOT NULL DEFAULT '',
    relationship_score REAL    NOT NULL DEFAULT 0.0,
    sleep_state        TEXT    NOT NULL DEFAULT '',
    updated_at         TEXT    NOT NULL DEFAULT '',
    -- ---- v2：生活与情绪惯性 ----
    sub_mood           TEXT    NOT NULL DEFAULT '',
    tension_level      INTEGER NOT NULL DEFAULT 25,
    intensity          INTEGER NOT NULL DEFAULT 60,
    remaining_turns    INTEGER NOT NULL DEFAULT 0,
    half_life_minutes  INTEGER NOT NULL DEFAULT 180,
    mood_reason        TEXT    NOT NULL DEFAULT '',
    mood_updated_at    TEXT    NOT NULL DEFAULT '',
    location           TEXT    NOT NULL DEFAULT '',
    is_free            INTEGER NOT NULL DEFAULT 1,
    reply_delay_mult   REAL    NOT NULL DEFAULT 1.0,
    slot_key           TEXT    NOT NULL DEFAULT ''
);

-- --------------------------------------------------------- 主动消息记录
CREATE TABLE IF NOT EXISTS proactive_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id          TEXT    NOT NULL DEFAULT 'default',
    iso               TEXT    NOT NULL,
    epoch             REAL    NOT NULL,
    trigger           TEXT    NOT NULL DEFAULT '',
    intent            TEXT    NOT NULL DEFAULT '',
    decision          TEXT    NOT NULL DEFAULT '',       -- sent / pass / blocked
    text              TEXT    NOT NULL DEFAULT '',
    replied_within_min INTEGER,                          -- NULL = 还没等到回复
    note              TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_proactive_ts ON proactive_log(epoch DESC);

-- ------------------------------------------------------------ 运行指标
CREATE TABLE IF NOT EXISTS metrics (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    iso           TEXT    NOT NULL,
    epoch         REAL    NOT NULL,
    kind          TEXT    NOT NULL,
    model         TEXT    NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms    INTEGER NOT NULL DEFAULT 0,
    ok            INTEGER NOT NULL DEFAULT 1,
    note          TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_metrics_epoch ON metrics(epoch DESC);

-- ------------------------------------------- 后台 GUI 覆盖 .env 的设置（KV）
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ---------------------------------------------------- 检索索引（bigram 词元）
-- CJK 用按字 bigram 建索引，2 个字的查询也能命中；
-- SQLite 自带的 trigram 分词器要求查询至少 3 个字符，中文短词会全部落空。
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    tokens,
    kind UNINDEXED,
    row_id UNINDEXED,
    tokenize = 'unicode61'
);

-- ===========================================================================
--  接入控制：记忆分区 / 会话对象 / 分对象额度
-- ===========================================================================

-- ---------------------------------------------------------------- 记忆分区
-- 每个分区是一份**完全独立**的记忆：独立的事实、情景、画像、状态、固定记忆。
-- 不同的人 / 群看到的是互不相通的两份记忆——她不会把 A 说的事讲给 B。
CREATE TABLE IF NOT EXISTS worlds (
    world_id    TEXT PRIMARY KEY,
    name        TEXT    NOT NULL,
    kind        TEXT    NOT NULL DEFAULT 'private',   -- private / group / shared
    description TEXT    NOT NULL DEFAULT '',
    -- 导入的既有记忆落在哪个分区，界面上要标出来，免得用户以为丢了
    is_legacy   INTEGER NOT NULL DEFAULT 0,
    archived    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

-- ---------------------------------------------------------------- 会话对象
-- 「谁能用这个机器人」的唯一事实来源。一行 = 一个 QQ 号或一个群，
-- 指向一个记忆分区，并带着自己的额度。
CREATE TABLE IF NOT EXISTS contacts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    kind               TEXT    NOT NULL,               -- private / group
    peer_id            INTEGER NOT NULL,               -- QQ 号 或 群号
    world_id           TEXT    NOT NULL,               -- 记忆分区
    display_name       TEXT    NOT NULL DEFAULT '',    -- 备注名
    enabled            INTEGER NOT NULL DEFAULT 1,     -- 是否允许会话
    note               TEXT    NOT NULL DEFAULT '',
    -- 额度（0 = 用全局默认值）
    daily_reply_limit  INTEGER NOT NULL DEFAULT 0,
    daily_token_limit  INTEGER NOT NULL DEFAULT 0,
    -- -1 = 继承全局；0 = 禁用；>0 = 覆盖
    proactive_override INTEGER NOT NULL DEFAULT -1,
    proactive_daily_max INTEGER NOT NULL DEFAULT 0,
    -- 首次见到、最后说话
    first_seen_at      TEXT    NOT NULL DEFAULT '',
    last_active_at     TEXT    NOT NULL DEFAULT '',
    created_at         TEXT    NOT NULL,
    updated_at         TEXT    NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_peer ON contacts(kind, peer_id);
CREATE INDEX IF NOT EXISTS idx_contacts_world ON contacts(world_id);

-- ---------------------------------------------------- 分对象每日用量（额度依据）
CREATE TABLE IF NOT EXISTS quota_usage (
    day               TEXT    NOT NULL,
    contact_key       TEXT    NOT NULL,                -- private:123 / group:456
    replies           INTEGER NOT NULL DEFAULT 0,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    blocked_count     INTEGER NOT NULL DEFAULT 0,      -- 被额度拦下的次数
    updated_at        TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (day, contact_key)
);

-- ------------------------------------------------------------ 被拦记录
-- 「为什么不回他」要能查得出来，否则用户会以为机器人坏了。
CREATE TABLE IF NOT EXISTS access_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    iso         TEXT    NOT NULL,
    epoch       REAL    NOT NULL,
    contact_key TEXT    NOT NULL DEFAULT '',
    peer_id     INTEGER NOT NULL DEFAULT 0,
    kind        TEXT    NOT NULL DEFAULT '',
    reason      TEXT    NOT NULL DEFAULT '',           -- 不在白名单 / 已停用 / 额度用尽 …
    detail      TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_access_log_epoch ON access_log(epoch DESC);


-- ------------------------------------------------------------ 生活线（v2）
-- 每条线 = 一件持续在做的事（黄瓜、练琴…），阶段由程序按时间推进，不花 token。
CREATE TABLE IF NOT EXISTS life_threads (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    key              TEXT    NOT NULL UNIQUE,
    title            TEXT    NOT NULL,
    kind             TEXT    NOT NULL DEFAULT 'daily',
    status           TEXT    NOT NULL DEFAULT 'active',   -- active / done / paused
    stage            TEXT    NOT NULL DEFAULT '',
    stage_index      INTEGER NOT NULL DEFAULT 0,
    stages_json      TEXT    NOT NULL DEFAULT '[]',
    progression_mode TEXT NOT NULL DEFAULT 'once',
    cycle_no INTEGER NOT NULL DEFAULT 1,
    paused_at TEXT NOT NULL DEFAULT '',
    progress_json TEXT NOT NULL DEFAULT '{}',
    started_at       TEXT    NOT NULL,
    next_at          TEXT,
    last_advanced_at TEXT,
    paused           INTEGER NOT NULL DEFAULT 0,
    source           TEXT    NOT NULL DEFAULT 'default',
    created_at       TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_life_threads_due ON life_threads(status, next_at);

-- 标志物：黄瓜的名字、曲名、书名…… 让分享有具体物，而不是流水账
CREATE TABLE IF NOT EXISTS life_anchors (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id         INTEGER NOT NULL,
    kind              TEXT    NOT NULL DEFAULT 'object',
    name              TEXT    NOT NULL,
    named_by          TEXT    NOT NULL DEFAULT 'her',     -- her / user
    created_at        TEXT    NOT NULL,
    last_mentioned_at TEXT,
    UNIQUE(thread_id, name)
);

-- 生活账本：每次阶段推进/用户交代/她自己的小事都记一行
CREATE TABLE IF NOT EXISTS life_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id  INTEGER,
    at         TEXT    NOT NULL,
    event_key TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}',
    kind       TEXT    NOT NULL DEFAULT 'advance',         -- advance / ask / user / note
    note       TEXT    NOT NULL DEFAULT '',
    shareable  INTEGER NOT NULL DEFAULT 1,
    shared     INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_life_events_kind ON life_events(kind, id);
CREATE INDEX IF NOT EXISTS idx_life_events_unshared ON life_events(shared, shareable, id);


-- ------------------------------------------------------- 意愿与底线（v2）
-- 三档：soft=强烈要求/特别高兴可突破；conditional=特定情况才行；absolute=绝对不做
CREATE TABLE IF NOT EXISTS boundaries (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    tier           TEXT    NOT NULL DEFAULT 'soft',
    topic          TEXT    NOT NULL,
    condition      TEXT    NOT NULL DEFAULT '',
    resistance     INTEGER NOT NULL DEFAULT 3,
    breakthroughs  INTEGER NOT NULL DEFAULT 0,
    last_broken_at TEXT,
    enabled        INTEGER NOT NULL DEFAULT 1,
    updated_at     TEXT    NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_boundaries_topic ON boundaries(tier, topic);


-- --------------------------------------------------------- 记忆回访（v2）
-- 每周 2~3 次从旧记忆里挑一条自然地想起；同一条 60 天内不重复。
CREATE TABLE IF NOT EXISTS resurface_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id   TEXT    NOT NULL DEFAULT 'default',
    packet_id  INTEGER NOT NULL,
    at         TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resurface_world ON resurface_log(world_id, at);
CREATE INDEX IF NOT EXISTS idx_resurface_packet ON resurface_log(packet_id, at);


-- --------------------------------------------------------- 检索效能（v2）
CREATE TABLE IF NOT EXISTS benchmark_logs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id          TEXT    NOT NULL DEFAULT 'default',
    conversation_id   TEXT    NOT NULL DEFAULT '',
    created_at        TEXT    NOT NULL,
    recall_ms         INTEGER NOT NULL DEFAULT 0,
    packets_injected  INTEGER NOT NULL DEFAULT 0,
    read_width        INTEGER NOT NULL DEFAULT 0,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_ms          INTEGER NOT NULL DEFAULT 0,
    level             INTEGER NOT NULL DEFAULT 2,
    stages_json       TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_bench_created ON benchmark_logs(created_at DESC);


-- ------------------------------------------------- 计划 / 提醒（第二轮）
CREATE TABLE IF NOT EXISTS plans (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id       TEXT    NOT NULL,
    title          TEXT    NOT NULL,
    detail         TEXT    NOT NULL DEFAULT '',
    steps_json     TEXT    NOT NULL DEFAULT '[]',
    status         TEXT    NOT NULL DEFAULT 'active',
    check_at       TEXT    NOT NULL,
    cadence_hours  INTEGER NOT NULL DEFAULT 24,
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plans_world ON plans(world_id, status, check_at);

CREATE TABLE IF NOT EXISTS reminders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id        TEXT    NOT NULL,
    conversation_id TEXT    NOT NULL,
    at              TEXT    NOT NULL,
    text            TEXT    NOT NULL,
    sent            INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(sent, at);


-- --------------------------------------------- 运行监测（第二轮，断点续记）
CREATE TABLE IF NOT EXISTS bot_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT    NOT NULL,
    ended_at    TEXT    NOT NULL DEFAULT '',
    seconds     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON bot_sessions(started_at);

CREATE TABLE IF NOT EXISTS feature_daily (
    day     TEXT    NOT NULL,
    feature TEXT    NOT NULL,
    count   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(day, feature)
);


-- --------------------------------------------- 窥屏观察（只存文字，不存图）
CREATE TABLE IF NOT EXISTS screen_observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT    NOT NULL,
    app         TEXT    NOT NULL DEFAULT '',
    title       TEXT    NOT NULL DEFAULT '',
    description TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_screen_at ON screen_observations(at);


-- --------------------------------------------- 电脑媒体音观察（只存文字）
CREATE TABLE IF NOT EXISTS media_observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT    NOT NULL,
    description TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_media_at ON media_observations(at);


-- 可恢复接收日志；不作为长期记忆或 prompt 的额外来源。
CREATE TABLE IF NOT EXISTS companion_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id TEXT NOT NULL,
    operation_id TEXT NOT NULL UNIQUE,
    reason TEXT NOT NULL,
    at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companion_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id TEXT NOT NULL,
    query TEXT NOT NULL,
    at REAL NOT NULL,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_companion_reading_time ON companion_readings(world_id,at DESC,id DESC);
CREATE INDEX IF NOT EXISTS idx_companion_due ON companion_tasks(status, at);
CREATE TABLE IF NOT EXISTS companion_runs (
    id TEXT PRIMARY KEY,
    world_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    steps_json TEXT NOT NULL DEFAULT '[]',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS delivery_actions (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    message_id INTEGER,
    error_type TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sleeping_inputs (
 id INTEGER PRIMARY KEY, receipt_id TEXT NOT NULL UNIQUE,
 world_id TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inbox (
 receipt_id TEXT PRIMARY KEY, world_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
 raw_text TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}', received_at TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', message_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_inbox_state ON inbox(state,received_at);
CREATE TABLE IF NOT EXISTS consolidation_batches (
 batch_id TEXT PRIMARY KEY, world_id TEXT NOT NULL, source_ids TEXT NOT NULL,
 input_hash TEXT NOT NULL, archive_ref TEXT NOT NULL DEFAULT '', archive_hash TEXT NOT NULL DEFAULT '',
 episode_id INTEGER, status TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS archive_coverage (
 message_id INTEGER PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES consolidation_batches(batch_id)
);


-- --------------------------------------------------------- 用户刚说要去做什么
CREATE TABLE IF NOT EXISTS user_activity (
    world_id        TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    activity        TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    expected_until  TEXT NOT NULL,
    source_text     TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(world_id, conversation_id)
);


-- --------------------------------------------------------- 事件/作品/专名库
CREATE TABLE IF NOT EXISTS event_nouns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id      TEXT NOT NULL,
    term          TEXT NOT NULL,
    category      TEXT NOT NULL DEFAULT '未分类',
    aliases_json  TEXT NOT NULL DEFAULT '[]',
    source        TEXT NOT NULL DEFAULT 'manual',
    usage_count   INTEGER NOT NULL DEFAULT 0,
    pinned        INTEGER NOT NULL DEFAULT 0,
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE(world_id, term)
);


-- --------------------------------------------------------- 日程模板与当天计划
CREATE TABLE IF NOT EXISTS life_templates (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    days_json       TEXT NOT NULL DEFAULT '[]',
    weight          INTEGER NOT NULL DEFAULT 1,
    enabled         INTEGER NOT NULL DEFAULT 1,
    draft_json      TEXT NOT NULL DEFAULT '{}',
    published_json  TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS life_day_plans (
    world_id        TEXT NOT NULL,
    date            TEXT NOT NULL,
    template_id     TEXT NOT NULL,
    seed            TEXT NOT NULL DEFAULT '',
    plan_json       TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY(world_id, date)
);

CREATE TABLE IF NOT EXISTS screenshot_originals (
    id INTEGER PRIMARY KEY, world TEXT NOT NULL, conversation TEXT NOT NULL,
    message_id INTEGER NOT NULL, item INTEGER NOT NULL, mime TEXT NOT NULL,
    sha256 TEXT NOT NULL, data BLOB NOT NULL, UNIQUE(world,conversation,message_id,item)
);
CREATE TABLE IF NOT EXISTS screenshot_studies (
    id INTEGER PRIMARY KEY, original_id INTEGER NOT NULL REFERENCES screenshot_originals(id),
    request_id INTEGER NOT NULL, at TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
    UNIQUE(original_id,request_id)
);

-- BEGIN R40
CREATE TABLE IF NOT EXISTS working_memory_cards (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 world_id TEXT NOT NULL,
 version INTEGER NOT NULL,
 mode TEXT NOT NULL DEFAULT 'incremental',
 status TEXT NOT NULL DEFAULT 'active',
 card_json TEXT NOT NULL DEFAULT '{}',
 root_source_ids_json TEXT NOT NULL DEFAULT '[]',
 rejected_json TEXT NOT NULL DEFAULT '[]',
 compiled_at INTEGER NOT NULL,
 valid_until INTEGER,
 frozen_at INTEGER,
 batch_id TEXT NOT NULL DEFAULT '',
 input_hash TEXT NOT NULL DEFAULT '',
 reason TEXT NOT NULL DEFAULT '',
 UNIQUE(world_id, version)
);
CREATE INDEX IF NOT EXISTS idx_wmc_world_status ON working_memory_cards(world_id,status,version DESC);
CREATE TABLE IF NOT EXISTS latent_concerns (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 world_id TEXT NOT NULL,
 concern_key TEXT NOT NULL,
 topic TEXT NOT NULL,
 observable_text TEXT NOT NULL,
 actor_hint TEXT NOT NULL DEFAULT '',
 evidence_ids_json TEXT NOT NULL DEFAULT '[]',
 evidence_quotes_json TEXT NOT NULL DEFAULT '[]',
 salience REAL NOT NULL DEFAULT 0.5,
 mention_count INTEGER NOT NULL DEFAULT 0 CHECK(mention_count BETWEEN 0 AND 1),
 repeated INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'active',
 created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL,
 last_mentioned_at INTEGER,
 expires_at INTEGER NOT NULL,
 resolved_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_concerns_world_status ON latent_concerns(world_id,status,expires_at);
-- END R40

-- BEGIN R41_FEEDBACK
CREATE TABLE IF NOT EXISTS persona_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL DEFAULT '',
    message_id INTEGER,
    message_key TEXT NOT NULL,
    rating TEXT NOT NULL CHECK(rating IN ('up','down')),
    defect_tags_json TEXT NOT NULL DEFAULT '[]',
    ideal_rewrite TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    scene TEXT NOT NULL DEFAULT '',
    context_json TEXT NOT NULL DEFAULT '[]',
    user_text TEXT NOT NULL DEFAULT '',
    assistant_text TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(world_id, message_key)
);
CREATE INDEX IF NOT EXISTS idx_persona_feedback_world ON persona_feedback(world_id, rating, updated_at DESC);
-- END R41_FEEDBACK
