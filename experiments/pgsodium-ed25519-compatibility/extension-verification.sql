CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgsodium;

SELECT current_setting('server_version') AS server_version,
       current_setting('server_version_num') AS server_version_num;

SELECT extname, extversion
FROM pg_catalog.pg_extension
WHERE extname IN ('vector', 'pgsodium')
ORDER BY extname;

SELECT ns.nspname AS function_schema,
       p.proname AS function_name,
       pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_arguments,
       pg_catalog.pg_get_function_result(p.oid) AS return_type,
       p.prokind
FROM pg_catalog.pg_proc AS p
JOIN pg_catalog.pg_namespace AS ns ON ns.oid = p.pronamespace
WHERE ns.nspname = 'pgsodium'
  AND p.proname = 'crypto_sign_verify_detached';

SELECT pg_catalog.pg_get_userbyid(p.proowner) AS function_owner
FROM pg_catalog.pg_proc AS p
JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
WHERE n.nspname = 'pgsodium' AND p.proname = 'crypto_sign_verify_detached';

