CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE audit_events (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	actor VARCHAR(64),
	action VARCHAR(64),
	target VARCHAR(128),
	detail TEXT,
	PRIMARY KEY (id)
);
CREATE INDEX audit_time ON audit_events (created);
CREATE TABLE knowledge_bases (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	name VARCHAR(100),
	revision INTEGER,
	cloud BOOLEAN,
	PRIMARY KEY (id),
	UNIQUE (name)
);
CREATE TABLE queue_locks (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	name VARCHAR(32),
	PRIMARY KEY (id),
	UNIQUE (name)
);
CREATE TABLE users (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	login VARCHAR(64),
	password TEXT,
	admin BOOLEAN,
	enabled BOOLEAN,
	department VARCHAR(80),
	PRIMARY KEY (id),
	UNIQUE (login)
);
CREATE TABLE conversations (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	owner VARCHAR(36) NOT NULL,
	title VARCHAR(120),
	scope JSON,
	deleted BOOLEAN,
	PRIMARY KEY (id),
	FOREIGN KEY(owner) REFERENCES users (id)
);
CREATE INDEX ix_conversations_owner ON conversations (owner);
CREATE TABLE documents (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	kb VARCHAR(36) NOT NULL,
	code VARCHAR(64),
	title VARCHAR(150),
	active VARCHAR(36),
	PRIMARY KEY (id),
	UNIQUE (kb, code),
	FOREIGN KEY(kb) REFERENCES knowledge_bases (id)
);
CREATE INDEX ix_documents_kb ON documents (kb);
CREATE TABLE grants (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	kb VARCHAR(36) NOT NULL,
	"user" VARCHAR(36) NOT NULL,
	manage BOOLEAN,
	PRIMARY KEY (id),
	UNIQUE (kb, "user"),
	FOREIGN KEY(kb) REFERENCES knowledge_bases (id),
	FOREIGN KEY("user") REFERENCES users (id)
);
CREATE INDEX ix_grants_kb ON grants (kb);
CREATE INDEX ix_grants_user ON grants ("user");
CREATE TABLE sessions (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	owner VARCHAR(36) NOT NULL,
	token VARCHAR(64),
	csrf VARCHAR(96),
	expires INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(owner) REFERENCES users (id),
	UNIQUE (token)
);
CREATE INDEX ix_sessions_owner ON sessions (owner);
CREATE TABLE runs (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	conv VARCHAR(36) NOT NULL,
	request VARCHAR(80),
	question TEXT,
	query TEXT,
	state VARCHAR(24),
	status VARCHAR(32),
	answer TEXT,
	trace JSON,
	usage JSON,
	ms INTEGER,
	worker VARCHAR(36),
	lease INTEGER,
	PRIMARY KEY (id),
	UNIQUE (conv, request),
	FOREIGN KEY(conv) REFERENCES conversations (id)
);
CREATE INDEX ix_runs_conv ON runs (conv);
CREATE INDEX run_queue ON runs (state, created);
CREATE TABLE versions (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	doc VARCHAR(36) NOT NULL,
	label VARCHAR(64),
	local_only BOOLEAN,
	sha VARCHAR(64),
	fmt VARCHAR(10),
	status VARCHAR(20),
	published INTEGER,
	PRIMARY KEY (id),
	UNIQUE (doc, label),
	FOREIGN KEY(doc) REFERENCES documents (id)
);
CREATE INDEX ix_versions_doc ON versions (doc);
CREATE TABLE chunks (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	version VARCHAR(36) NOT NULL,
	seq INTEGER,
	heading TEXT,
	page INTEGER,
	body TEXT,
	terms TEXT,
	encoder VARCHAR(64),
	embedding VECTOR(512),
	PRIMARY KEY (id),
	UNIQUE (version, seq),
	FOREIGN KEY(version) REFERENCES versions (id)
);
CREATE INDEX ix_chunks_version ON chunks (version);
CREATE TABLE feedback (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	run VARCHAR(36) NOT NULL,
	owner VARCHAR(36) NOT NULL,
	note TEXT,
	status VARCHAR(20),
	resolution TEXT,
	expires INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(run) REFERENCES runs (id),
	FOREIGN KEY(owner) REFERENCES users (id)
);
CREATE INDEX ix_feedback_owner ON feedback (owner);
CREATE INDEX ix_feedback_run ON feedback (run);
CREATE TABLE jobs (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	version VARCHAR(36) NOT NULL,
	state VARCHAR(24),
	attempts INTEGER,
	lease INTEGER,
	worker VARCHAR(36),
	error VARCHAR(128),
	PRIMARY KEY (id),
	UNIQUE (version),
	FOREIGN KEY(version) REFERENCES versions (id)
);
CREATE INDEX ix_jobs_version ON jobs (version);
CREATE INDEX job_queue ON jobs (state, lease);
CREATE TABLE model_calls (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	run VARCHAR(36) NOT NULL,
	model VARCHAR(80),
	status VARCHAR(40),
	usage JSON,
	provider_id VARCHAR(150),
	PRIMARY KEY (id),
	FOREIGN KEY(run) REFERENCES runs (id)
);
CREATE INDEX ix_model_calls_run ON model_calls (run);
CREATE TABLE originals (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	version VARCHAR(36) NOT NULL,
	source BYTEA,
	PRIMARY KEY (id),
	UNIQUE (version),
	FOREIGN KEY(version) REFERENCES versions (id)
);
CREATE INDEX ix_originals_version ON originals (version);
CREATE TABLE citations (
	id VARCHAR(36) NOT NULL,
	created INTEGER NOT NULL,
	run VARCHAR(36) NOT NULL,
	chunk VARCHAR(36) NOT NULL,
	ordinal INTEGER,
	PRIMARY KEY (id),
	UNIQUE (run, ordinal),
	FOREIGN KEY(run) REFERENCES runs (id),
	FOREIGN KEY(chunk) REFERENCES chunks (id)
);
CREATE INDEX ix_citations_chunk ON citations (chunk);
CREATE INDEX ix_citations_run ON citations (run);
CREATE INDEX chunk_words ON chunks USING gin(to_tsvector('simple',terms));
INSERT INTO queue_locks (id,created,name) VALUES ('1',0,'queue'),('2',0,'budget');
