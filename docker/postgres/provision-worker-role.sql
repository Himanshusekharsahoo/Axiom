-- Run only through psql as an approved database administrator when
-- storm_worker is absent from an already initialized database. This script
-- creates no password in source; psql prompts for it without echoing input.
\set ON_ERROR_STOP on

DO $role_check$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'storm_worker') THEN
        RAISE EXCEPTION 'storm_worker already exists; inspect its attributes and use an approved password-rotation procedure';
    END IF;
END
$role_check$;

CREATE ROLE storm_worker
    LOGIN
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOINHERIT
    NOBYPASSRLS;

\password storm_worker
