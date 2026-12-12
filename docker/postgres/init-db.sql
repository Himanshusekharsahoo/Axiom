-- Storm AI PostgreSQL Database Initialization
-- Creates application user (non-superuser) for RLS enforcement and enables vector extension

CREATE EXTENSION IF NOT EXISTS vector;

-- Create application database user if it does not already exist
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'storm_app') THEN
        CREATE ROLE storm_app WITH LOGIN PASSWORD 'storm_dev_password_only';
    END IF;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'storm_schema_owner') THEN
        CREATE ROLE storm_schema_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'storm_dispatcher') THEN
        CREATE ROLE storm_dispatcher LOGIN PASSWORD 'storm_dispatcher_dev_password_only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

-- Bootstrap the dedicated worker login from the Compose environment. The
-- password is supplied by WORKER_DB_PASSWORD and is never embedded here.
\set ON_ERROR_STOP on
\getenv worker_db_password WORKER_DB_PASSWORD
SELECT EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'storm_worker'
) AS storm_worker_exists \gset
\if :storm_worker_exists
\echo storm_worker already exists; migration 0015 will validate its attributes
\else
CREATE ROLE storm_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD :'worker_db_password';
\endif
\unset worker_db_password

-- Grant permissions to storm_app
GRANT CONNECT ON DATABASE storm_ai TO storm_app;
GRANT USAGE ON SCHEMA public TO storm_app;
GRANT USAGE ON SCHEMA public TO storm_dispatcher;
