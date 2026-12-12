\set ON_ERROR_STOP on

-- Manual, one-time role bootstrap for a new AXIOM database. This is deliberately
-- not mounted into docker-entrypoint-initdb.d and is never run by application startup.
SELECT current_database() = 'storm_ai' AS target_ok \gset
\if :target_ok
\else
  \echo Refusing role bootstrap outside database storm_ai
  \quit 3
\endif

\getenv app_password APP_DB_PASSWORD
\getenv worker_password WORKER_DB_PASSWORD
\getenv dispatcher_password DISPATCHER_DB_PASSWORD
\getenv bootstrap_password POSTGRES_BOOTSTRAP_PASSWORD
SELECT length(:'app_password') >= 24 AS app_secret_ok,
       length(:'worker_password') >= 24 AS worker_secret_ok,
       length(:'dispatcher_password') >= 24 AS dispatcher_secret_ok,
       length(:'bootstrap_password') >= 24 AS bootstrap_secret_ok \gset
\if :app_secret_ok
\else
  \echo APP_DB_PASSWORD is missing or too short
  \quit 3
\endif
\if :worker_secret_ok
\else
  \echo WORKER_DB_PASSWORD is missing or too short
  \quit 3
\endif
\if :dispatcher_secret_ok
\else
  \echo DISPATCHER_DB_PASSWORD is missing or too short
  \quit 3
\endif
\if :bootstrap_secret_ok
\else
  \echo POSTGRES_BOOTSTRAP_PASSWORD is missing or too short
  \quit 3
\endif
SELECT count(DISTINCT secret) = 4 AS secrets_are_distinct
FROM unnest(ARRAY[:'app_password', :'worker_password', :'dispatcher_password', :'bootstrap_password']) AS credentials(secret) \gset
\if :secrets_are_distinct
\else
  \echo Bootstrap and runtime role credentials must be distinct
  \quit 3
\endif

SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'storm_schema_owner') AS create_schema_owner \gset
\if :create_schema_owner
  CREATE ROLE storm_schema_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
\endif
SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'storm_app') AS create_app \gset
\if :create_app
  CREATE ROLE storm_app LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
\endif
SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'storm_worker') AS create_worker \gset
\if :create_worker
  CREATE ROLE storm_worker LOGIN PASSWORD :'worker_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
\endif
SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'storm_dispatcher') AS create_dispatcher \gset
\if :create_dispatcher
  CREATE ROLE storm_dispatcher LOGIN PASSWORD :'dispatcher_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
\endif

GRANT CONNECT ON DATABASE storm_ai TO storm_app, storm_worker, storm_dispatcher;
SELECT NOT EXISTS (
  SELECT 1 FROM pg_catalog.pg_auth_members m
  WHERE m.member IN (
    SELECT oid FROM pg_catalog.pg_roles WHERE rolname IN ('storm_schema_owner', 'storm_app', 'storm_worker', 'storm_dispatcher')
  ) OR m.roleid IN (
    SELECT oid FROM pg_catalog.pg_roles WHERE rolname IN ('storm_schema_owner', 'storm_app', 'storm_worker', 'storm_dispatcher')
  )
) AS no_runtime_memberships \gset
\if :no_runtime_memberships
\else
  \echo Runtime roles have memberships; stop and review before migration
  \quit 3
\endif
SELECT count(*) = 4 AND bool_and(
  NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolbypassrls AND NOT rolinherit
  AND ((rolname = 'storm_schema_owner' AND NOT rolcanlogin)
       OR (rolname <> 'storm_schema_owner' AND rolcanlogin))
) AS runtime_roles_restricted
FROM pg_catalog.pg_roles
WHERE rolname IN ('storm_schema_owner', 'storm_app', 'storm_worker', 'storm_dispatcher') \gset
\if :runtime_roles_restricted
\else
  \echo Runtime role attributes are not least-privilege; stop and review
  \quit 3
\endif
\unset app_password worker_password dispatcher_password bootstrap_password
