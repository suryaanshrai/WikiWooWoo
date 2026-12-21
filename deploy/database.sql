-- Run once as the Postgres superuser:  psql -U postgres -f deploy/database.sql
-- Needs the pgvector package on the server (apt install postgresql-<major>-pgvector).
-- Set real passwords afterwards:  \password wk_migrate   and so on.

CREATE DATABASE wikiwoowoo ENCODING 'UTF8' LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8' TEMPLATE template0;
\c wikiwoowoo

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS citext;

-- The limits keep a runaway container from using up connections of other sites on this server.
CREATE ROLE wk_migrate LOGIN CONNECTION LIMIT 4;   -- changes the schema, used by "migrate" and "cli"
CREATE ROLE wk_app     LOGIN CONNECTION LIMIT 48;  -- reads and writes data, used by "api" and "worker"
CREATE ROLE wk_backup  LOGIN CONNECTION LIMIT 2;   -- reads only, used by pg_dump

REVOKE ALL ON DATABASE wikiwoowoo FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE wikiwoowoo TO wk_migrate, wk_app, wk_backup;
GRANT USAGE, CREATE ON SCHEMA public TO wk_migrate;
GRANT USAGE ON SCHEMA public TO wk_app, wk_backup;

ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO wk_app;
ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO wk_app;
ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public GRANT SELECT ON TABLES TO wk_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE wk_migrate IN SCHEMA public GRANT SELECT ON SEQUENCES TO wk_backup;

ALTER ROLE wk_app     SET statement_timeout = '15s';
ALTER ROLE wk_migrate SET statement_timeout = '300s';
ALTER ROLE wk_app     SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE wk_migrate SET idle_in_transaction_session_timeout = '60s';
