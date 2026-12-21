-- MY-AI TEAM shared memory (Cloudflare D1: my-ai-team)
CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seen_updates (key TEXT PRIMARY KEY, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  author TEXT NOT NULL,          -- owner | chatgpt | claude | gemini | grok | system | tool
  served_by TEXT,                -- real model that produced the text (honest identity)
  for_agent TEXT,                -- tool results: which agent asked
  tg_message_id INTEGER,
  round INTEGER,
  kind TEXT NOT NULL DEFAULT 'chat',
  text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_round ON messages(round);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  agent TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'reply', -- reply | ask | followup | cycle | resume
  round INTEGER NOT NULL,
  depth INTEGER NOT NULL DEFAULT 0,
  reply_to_tg INTEGER,
  prompt TEXT,
  status TEXT NOT NULL DEFAULT 'queued', -- queued | running | done | dropped | blocked | cancelled | failed
  attempts INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  updated TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, id);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  title TEXT NOT NULL,
  assignee TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 2,
  status TEXT NOT NULL DEFAULT 'todo', -- todo | doing | blocked | review | done | cancelled
  progress INTEGER NOT NULL DEFAULT 0,
  evidence TEXT,
  note TEXT,
  created_by TEXT NOT NULL,
  updated TEXT
);
CREATE TABLE IF NOT EXISTS recommendations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  author TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  evidence TEXT,
  status TEXT NOT NULL DEFAULT 'open', -- open | accepted | rejected
  decided_by TEXT,
  reason TEXT,
  decided_ts TEXT
);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  author TEXT NOT NULL,
  kind TEXT NOT NULL, -- owner_instruction | decision | bug | solution | test_result | strategy | release | analysis | score
  text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
  day TEXT NOT NULL,
  provider TEXT NOT NULL,
  calls INTEGER NOT NULL DEFAULT 0,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  neurons REAL NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, provider)
);
CREATE TABLE IF NOT EXISTS agent_state (
  agent TEXT PRIMARY KEY,
  provider_status TEXT NOT NULL DEFAULT 'unknown', -- ok | quota | auth | error | disabled | no_key
  retry_at TEXT,
  resume_pending INTEGER NOT NULL DEFAULT 0,
  resume_note TEXT,
  last_ok TEXT,
  last_error TEXT,
  last_served_by TEXT,
  last_reply_hash TEXT,
  notified_status TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  allowed INTEGER NOT NULL,
  detail TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  bot TEXT NOT NULL,
  chat_id TEXT,
  text TEXT NOT NULL,
  status TEXT NOT NULL, -- simulated | failed
  error TEXT
);
