CREATE TABLE users (
 id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('admin','staff')), active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
 created_at TEXT NOT NULL
);
CREATE TABLE sessions (
 id_hash TEXT PRIMARY KEY, csrf_token TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(id),
 expires_at TEXT NOT NULL, revoked_at TEXT, created_at TEXT NOT NULL
);
CREATE INDEX sessions_user_expiry ON sessions(user_id, expires_at);
CREATE TABLE prompt_versions (
 id TEXT PRIMARY KEY, preset_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
 base_version TEXT NOT NULL, text TEXT NOT NULL, hash TEXT NOT NULL,
 created_by TEXT REFERENCES users(id), created_at TEXT NOT NULL, UNIQUE(preset_id, version)
);
CREATE TABLE marketplace_profiles (
 id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0), name TEXT NOT NULL, language TEXT NOT NULL,
 constraints_json TEXT NOT NULL, prompt_version_id TEXT NOT NULL REFERENCES prompt_versions(id),
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), PRIMARY KEY(id, version)
);
CREATE UNIQUE INDEX profiles_one_active ON marketplace_profiles(id) WHERE active=1;
CREATE TABLE products (
 id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users(id), sku TEXT NOT NULL DEFAULT '',
 display_name TEXT NOT NULL DEFAULT '', facts_json TEXT NOT NULL DEFAULT '{}',
 profile_id TEXT NOT NULL DEFAULT 'general-en', profile_version INTEGER NOT NULL DEFAULT 1,
 language TEXT NOT NULL DEFAULT 'en-US', product_type TEXT NOT NULL DEFAULT 'Auto',
 current_revision_id TEXT REFERENCES listing_revisions(id) DEFERRABLE INITIALLY DEFERRED,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 FOREIGN KEY(profile_id, profile_version) REFERENCES marketplace_profiles(id, version)
);
CREATE INDEX products_owner_updated ON products(owner_id, updated_at);
CREATE TABLE product_images (
 id TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
 original_name TEXT NOT NULL, stored_path TEXT NOT NULL, processed_path TEXT NOT NULL,
 thumb_path TEXT NOT NULL, sha256 TEXT NOT NULL, mime TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
 width INTEGER NOT NULL CHECK(width>0), height INTEGER NOT NULL CHECK(height>0), bytes INTEGER NOT NULL CHECK(bytes>0)
);
CREATE INDEX images_product_order ON product_images(product_id, sort_order);
CREATE TABLE listing_revisions (
 id TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
 revision_no INTEGER NOT NULL CHECK(revision_no>0), title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
 tags_json TEXT NOT NULL DEFAULT '[]', evidence_json TEXT NOT NULL DEFAULT '{}', warnings_json TEXT NOT NULL DEFAULT '[]',
 errors_json TEXT NOT NULL DEFAULT '[]', needs_review INTEGER NOT NULL DEFAULT 0 CHECK(needs_review IN (0,1)),
 stale INTEGER NOT NULL DEFAULT 0 CHECK(stale IN (0,1)),
 approval_state TEXT NOT NULL DEFAULT 'draft' CHECK(approval_state IN ('draft','needs_review','approved','rejected')),
 source TEXT NOT NULL CHECK(source IN ('gemini','manual','cache','mock')),
 prompt_version_id TEXT REFERENCES prompt_versions(id), profile_snapshot_json TEXT NOT NULL DEFAULT '{}',
 cache_key TEXT, created_at TEXT NOT NULL, UNIQUE(product_id, revision_no)
);
CREATE INDEX revisions_cache ON listing_revisions(cache_key, approval_state);
CREATE TABLE jobs (
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), product_id TEXT REFERENCES products(id),
 base_revision_id TEXT REFERENCES listing_revisions(id),
 mode TEXT NOT NULL CHECK(mode IN ('generate_all','refresh_from_title','test_api')),
 state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','running','succeeded','failed','needs_review','retry_wait','waiting_quota','interrupted','canceled')),
 idempotency_key TEXT NOT NULL, input_snapshot_json TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
 retry_at TEXT, lease_until TEXT, error_code TEXT, error_message TEXT, result_json TEXT, cache_key TEXT,
 discard_result INTEGER NOT NULL DEFAULT 0 CHECK(discard_result IN (0,1)),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
 UNIQUE(user_id, idempotency_key, product_id, mode),
 CHECK((mode='test_api' AND product_id IS NULL) OR (mode!='test_api' AND product_id IS NOT NULL))
);
CREATE INDEX jobs_state_retry ON jobs(state, retry_at);
CREATE INDEX jobs_user_created ON jobs(user_id, created_at);
CREATE UNIQUE INDEX jobs_one_active ON jobs(product_id, mode) WHERE state IN ('queued','running','retry_wait','waiting_quota');
CREATE UNIQUE INDEX jobs_test_idempotency ON jobs(user_id, idempotency_key) WHERE mode='test_api';
CREATE TABLE api_attempts (
 id TEXT PRIMARY KEY, job_id TEXT REFERENCES jobs(id), user_id TEXT NOT NULL REFERENCES users(id),
 mode TEXT NOT NULL CHECK(mode IN ('generate_all','refresh_from_title','test_api')),
 project_label TEXT NOT NULL, model TEXT NOT NULL, started_at TEXT NOT NULL, quota_date TEXT NOT NULL,
 result_code TEXT, error_code TEXT, finished_at TEXT, input_tokens INTEGER, output_tokens INTEGER,
 latency_ms INTEGER, estimated_input_tokens INTEGER NOT NULL DEFAULT 0 CHECK(estimated_input_tokens>=0)
);
CREATE INDEX attempts_project_model_started ON api_attempts(project_label, model, started_at);
CREATE INDEX attempts_project_model_date ON api_attempts(project_label, model, quota_date);
CREATE INDEX attempts_user_date ON api_attempts(user_id, quota_date);
CREATE TABLE app_settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
CREATE TABLE audit_logs (
 id TEXT PRIMARY KEY, actor_id TEXT REFERENCES users(id), action TEXT NOT NULL, entity_id TEXT,
 sanitized_details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE INDEX audit_created ON audit_logs(created_at);
CREATE TABLE exports (
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), format TEXT NOT NULL CHECK(format IN ('csv','xlsx','json')),
 filters_json TEXT NOT NULL, row_count INTEGER NOT NULL CHECK(row_count>=0), filename TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX exports_user_created ON exports(user_id, created_at);
CREATE TABLE login_attempts (
 id INTEGER PRIMARY KEY, username TEXT NOT NULL, ip TEXT NOT NULL, succeeded INTEGER NOT NULL CHECK(succeeded IN (0,1)), created_at TEXT NOT NULL
);
CREATE INDEX login_attempts_limit ON login_attempts(username, ip, created_at);
