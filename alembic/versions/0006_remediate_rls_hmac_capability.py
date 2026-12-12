"""Remediate PostgreSQL Row-Level Security tenant-isolation bypass (DEF-01).

Revision ID: 0006_remediate_rls_hmac_capability
Revises: 0005_align_orm_schema
Create Date: 2026-11-11 08:50:00.000000

Implements:
1. private_security schema with isolated secret and nonce tables owned exclusively by storm_schema_owner.
2. Cryptographic capability verification via public.current_authorized_workspace_id() (STABLE SECURITY DEFINER).
3. Workspace membership verification via public.verify_workspace_membership() (STABLE SECURITY DEFINER).
4. User workspace listing via public.list_user_workspaces() (STABLE SECURITY DEFINER).
5. Atomic workspace bootstrap with signed assertion via public.bootstrap_workspace_with_owner() (VOLATILE SECURITY DEFINER).
6. Row-Level Security on all 11 tenant tables (including research_sessions), replacing vulnerable GUC-trusting policies.
7. Owner and application policies under FORCE ROW LEVEL SECURITY.
"""

import os
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_remediate_rls_hmac_capability"
down_revision: Union[str, None] = "0005_align_orm_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TENANT_TABLES = [
    "workspaces",
    "workspace_members",
    "projects",
    "research_jobs",
    "research_sessions",
    "outbox_events",
    "citations",
    "research_artifacts",
    "documents",
    "document_chunks",
    "usage_records",
]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Enable pgcrypto extension for HMAC, digest, and random bytes
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto;")

    # 2. Create private_security schema and assign ownership to storm_schema_owner
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'private_security') THEN
                CREATE SCHEMA private_security;
            END IF;
        END $$;
    """)
    op.execute("ALTER SCHEMA private_security OWNER TO storm_schema_owner;")
    op.execute("REVOKE ALL ON SCHEMA private_security FROM PUBLIC, storm_app, storm_dispatcher;")
    op.execute("GRANT USAGE, CREATE ON SCHEMA private_security TO storm_schema_owner;")

    # 3. Create tenant_hmac_secrets table
    op.execute("""
        CREATE TABLE IF NOT EXISTS private_security.tenant_hmac_secrets (
            key_id varchar(32) PRIMARY KEY,
            secret_key bytea NOT NULL,
            is_active boolean DEFAULT true NOT NULL,
            created_at timestamptz DEFAULT pg_catalog.clock_timestamp() NOT NULL,
            retired_at timestamptz NULL
        );
    """)
    op.execute("ALTER TABLE private_security.tenant_hmac_secrets OWNER TO storm_schema_owner;")
    op.execute("REVOKE ALL ON private_security.tenant_hmac_secrets FROM PUBLIC, storm_app, storm_dispatcher;")
    op.execute("GRANT ALL ON private_security.tenant_hmac_secrets TO storm_schema_owner;")

    # Seed initial secret (idempotent, never overwrites existing secret)
    initial_secret_hex = os.getenv("STORM_INITIAL_HMAC_SECRET")
    if initial_secret_hex:
        op.execute(
            sa.text("""
                INSERT INTO private_security.tenant_hmac_secrets (key_id, secret_key, is_active)
                VALUES ('v1', pg_catalog.decode(:secret_hex, 'hex'), true)
                ON CONFLICT (key_id) DO NOTHING;
            """).bindparams(secret_hex=initial_secret_hex)
        )
    else:
        op.execute("""
            INSERT INTO private_security.tenant_hmac_secrets (key_id, secret_key, is_active)
            VALUES ('v1', public.gen_random_bytes(32), true)
            ON CONFLICT (key_id) DO NOTHING;
        """)

    # 4. Create consumed_bootstrap_nonces table (scoped to key_id)
    op.execute("""
        CREATE TABLE IF NOT EXISTS private_security.consumed_bootstrap_nonces (
            key_id varchar(32) NOT NULL,
            nonce varchar(16) NOT NULL,
            consumed_at timestamptz DEFAULT pg_catalog.clock_timestamp() NOT NULL,
            expiry_epoch bigint NOT NULL,
            PRIMARY KEY (key_id, nonce)
        );
    """)
    op.execute("ALTER TABLE private_security.consumed_bootstrap_nonces OWNER TO storm_schema_owner;")
    op.execute("REVOKE ALL ON private_security.consumed_bootstrap_nonces FROM PUBLIC, storm_app, storm_dispatcher;")
    op.execute("GRANT ALL ON private_security.consumed_bootstrap_nonces TO storm_schema_owner;")
    op.execute("CREATE INDEX IF NOT EXISTS ix_consumed_bootstrap_nonces_expiry ON private_security.consumed_bootstrap_nonces (expiry_epoch);")

    # 5. Base64url canonical encoding helper in private_security
    op.execute("""
        CREATE OR REPLACE FUNCTION private_security.to_base64url(p_input text)
        RETURNS text
        LANGUAGE sql
        IMMUTABLE
        SET search_path = pg_catalog, pg_temp
        AS $$
            SELECT replace(replace(replace(pg_catalog.rtrim(pg_catalog.encode(pg_catalog.convert_to(p_input, 'utf8'), 'base64'), E'=\\n\\r'), E'\\n', ''), '+', '-'), '/', '_');
        $$;
    """)
    op.execute("ALTER FUNCTION private_security.to_base64url(text) OWNER TO storm_schema_owner;")
    op.execute("REVOKE ALL ON FUNCTION private_security.to_base64url(text) FROM PUBLIC, storm_app, storm_dispatcher;")
    op.execute("GRANT EXECUTE ON FUNCTION private_security.to_base64url(text) TO storm_schema_owner;")

    # 6. Cryptographic Capability Verification Function: public.current_authorized_workspace_id()
    op.execute("""
        CREATE OR REPLACE FUNCTION public.current_authorized_workspace_id()
        RETURNS uuid
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $$
        DECLARE
            v_ws_raw text;
            v_ws_id uuid;
            v_token text;
            v_expiry_raw text;
            v_expiry_epoch bigint;
            v_now_epoch bigint;
            v_nonce text;
            v_key_id text;
            v_secret bytea;
            v_capability_key bytea;
            v_expected_hmac text;
            v_message text;
        BEGIN
            -- 1. Retrieve session parameters safely
            v_ws_raw := pg_catalog.current_setting('app.current_workspace_id', true);
            v_token := pg_catalog.current_setting('app.workspace_capability_token', true);
            v_expiry_raw := pg_catalog.current_setting('app.workspace_token_expiry', true);
            v_nonce := pg_catalog.current_setting('app.workspace_token_nonce', true);
            v_key_id := pg_catalog.current_setting('app.workspace_key_id', true);

            -- 2. Fast-fail if any required setting is absent or empty
            IF v_ws_raw IS NULL OR v_ws_raw = '' OR
               v_token IS NULL OR v_token = '' OR
               v_expiry_raw IS NULL OR v_expiry_raw = '' OR
               v_nonce IS NULL OR v_nonce = '' THEN
                RETURN NULL;
            END IF;

            -- 3. Default key identifier to 'v1' if omitted
            IF v_key_id IS NULL OR v_key_id = '' THEN
                v_key_id := 'v1';
            END IF;

            -- 4. Validate UUID format strictly (lowercase, standard hyphens)
            IF v_ws_raw !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
                RETURN NULL;
            END IF;
            v_ws_id := v_ws_raw::uuid;

            -- 5. Validate Nonce format (exactly 16 lowercase hex characters)
            IF v_nonce !~ '^[0-9a-f]{16}$' THEN
                RETURN NULL;
            END IF;

            -- 6. Validate Token format (exactly 64 lowercase hex characters)
            IF v_token !~ '^[0-9a-f]{64}$' THEN
                RETURN NULL;
            END IF;

            -- 7. Validate and check Expiration Epoch
            IF v_expiry_raw !~ '^[0-9]{10,12}$' THEN
                RETURN NULL;
            END IF;
            v_expiry_epoch := v_expiry_raw::bigint;
            v_now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;

            IF v_expiry_epoch < v_now_epoch THEN
                RETURN NULL;
            END IF;

            -- 8. Fetch active secret from private schema
            SELECT secret_key INTO v_secret
              FROM private_security.tenant_hmac_secrets
             WHERE key_id = v_key_id AND is_active = true;

            IF v_secret IS NULL THEN
                RETURN NULL;
            END IF;

            -- 9. Construct canonical message and compute expected HMAC using derived capability key
            v_capability_key := public.hmac(pg_catalog.convert_to('storm-capability-key:v1', 'utf8'), v_secret, 'sha256');
            v_message := v_key_id || ':' || v_ws_raw || ':' || v_expiry_raw || ':' || v_nonce;
            v_expected_hmac := pg_catalog.lower(
                pg_catalog.encode(
                    public.hmac(pg_catalog.convert_to(v_message, 'utf8'), v_capability_key, 'sha256'),
                    'hex'
                )
            );

            -- 10. Constant-time double-hash verification
            IF public.digest(v_token, 'sha256') = public.digest(v_expected_hmac, 'sha256') THEN
                RETURN v_ws_id;
            END IF;

            RETURN NULL;
        EXCEPTION
            WHEN OTHERS THEN
                RETURN NULL;
        END;
        $$;
    """)
    op.execute("ALTER FUNCTION public.current_authorized_workspace_id() OWNER TO storm_schema_owner;")
    op.execute("REVOKE ALL ON FUNCTION public.current_authorized_workspace_id() FROM PUBLIC;")
    op.execute("GRANT EXECUTE ON FUNCTION public.current_authorized_workspace_id() TO storm_app;")

    # 7. Workspace Membership Verification Function: public.verify_workspace_membership()
    op.execute("""
        CREATE OR REPLACE FUNCTION public.verify_workspace_membership(
            p_user_id uuid,
            p_workspace_id uuid
        )
        RETURNS TABLE (role varchar(50), is_active boolean)
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT role, is_active
              FROM public.workspace_members
             WHERE user_id = p_user_id
               AND workspace_id = p_workspace_id
             LIMIT 1;
        $$;
    """)
    op.execute("ALTER FUNCTION public.verify_workspace_membership(uuid, uuid) OWNER TO storm_schema_owner;")
    op.execute("REVOKE ALL ON FUNCTION public.verify_workspace_membership(uuid, uuid) FROM PUBLIC;")
    op.execute("GRANT EXECUTE ON FUNCTION public.verify_workspace_membership(uuid, uuid) TO storm_app;")

    # 8. User Workspaces Lister: public.list_user_workspaces()
    op.execute("""
        CREATE OR REPLACE FUNCTION public.list_user_workspaces(p_user_id uuid)
        RETURNS TABLE (
            id uuid,
            name varchar(255),
            slug varchar(100),
            organization_id uuid,
            description text,
            created_at timestamptz,
            updated_at timestamptz,
            deleted_at timestamptz
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT w.id, w.name, w.slug, w.organization_id, w.description, w.created_at, w.updated_at, w.deleted_at
              FROM public.workspaces w
              JOIN public.workspace_members m ON m.workspace_id = w.id
             WHERE m.user_id = p_user_id
               AND m.is_active = true
             ORDER BY w.created_at DESC;
        $$;
    """)
    op.execute("ALTER FUNCTION public.list_user_workspaces(uuid) OWNER TO storm_schema_owner;")
    op.execute("REVOKE ALL ON FUNCTION public.list_user_workspaces(uuid) FROM PUBLIC;")
    op.execute("GRANT EXECUTE ON FUNCTION public.list_user_workspaces(uuid) TO storm_app;")

    # 9. Atomic Workspace Bootstrap Function: public.bootstrap_workspace_with_owner()
    op.execute("""
        CREATE OR REPLACE FUNCTION public.bootstrap_workspace_with_owner(
            p_workspace_id uuid,
            p_name varchar(255),
            p_slug varchar(100),
            p_organization_id uuid,
            p_description text,
            p_owner_user_id uuid,
            p_expiry_epoch bigint,
            p_nonce varchar(16),
            p_key_id varchar(32),
            p_assertion_token text
        )
        RETURNS uuid
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $$
        DECLARE
            v_key_id text;
            v_secret bytea;
            v_bootstrap_key bytea;
            v_name_b64 text;
            v_desc_b64 text;
            v_org_str text;
            v_message text;
            v_expected_hmac text;
            v_now_epoch bigint;
            v_new_member_id uuid;
        BEGIN
            -- 1. Input sanitization and null checks
            IF p_workspace_id IS NULL OR p_name IS NULL OR pg_catalog.btrim(p_name::text) = '' OR
               p_slug IS NULL OR pg_catalog.btrim(p_slug::text) = '' OR p_owner_user_id IS NULL OR
               p_expiry_epoch IS NULL OR p_nonce IS NULL OR p_assertion_token IS NULL THEN
                RAISE EXCEPTION 'invalid_bootstrap_input: mandatory parameters missing' USING ERRCODE = '22023';
            END IF;

            v_key_id := COALESCE(p_key_id, 'v1');

            -- 2. Format validations
            IF p_slug !~ '^[a-z0-9_-]{1,100}$' THEN
                RAISE EXCEPTION 'invalid_slug_format' USING ERRCODE = '22023';
            END IF;
            IF p_nonce !~ '^[0-9a-f]{16}$' THEN
                RAISE EXCEPTION 'invalid_nonce_format' USING ERRCODE = '22023';
            END IF;
            IF p_assertion_token !~ '^[0-9a-f]{64}$' THEN
                RAISE EXCEPTION 'invalid_token_format' USING ERRCODE = '22023';
            END IF;
            IF v_key_id !~ '^[a-z0-9_-]{1,32}$' THEN
                RAISE EXCEPTION 'invalid_key_id_format' USING ERRCODE = '22023';
            END IF;

            -- 3. Check expiration
            v_now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            IF p_expiry_epoch < v_now_epoch THEN
                RAISE EXCEPTION 'bootstrap_assertion_expired' USING ERRCODE = '22023';
            END IF;

            -- 4. Fetch active HMAC secret from private schema
            SELECT secret_key INTO v_secret
              FROM private_security.tenant_hmac_secrets
             WHERE key_id = v_key_id AND is_active = true;

            IF v_secret IS NULL THEN
                RAISE EXCEPTION 'active_hmac_key_not_found' USING ERRCODE = '28000';
            END IF;

            -- 5. Construct canonical message
            v_name_b64 := private_security.to_base64url(pg_catalog.btrim(p_name::text));
            IF p_description IS NOT NULL THEN
                v_desc_b64 := private_security.to_base64url(p_description);
            ELSE
                v_desc_b64 := '~null~';
            END IF;

            IF p_organization_id IS NOT NULL THEN
                v_org_str := pg_catalog.lower(p_organization_id::text);
            ELSE
                v_org_str := '~null~';
            END IF;

            v_message := 'storm-bootstrap:v1' || E'\\n' ||
                         v_key_id || E'\\n' ||
                         pg_catalog.lower(p_owner_user_id::text) || E'\\n' ||
                         pg_catalog.lower(p_workspace_id::text) || E'\\n' ||
                         v_name_b64 || E'\\n' ||
                         p_slug || E'\\n' ||
                         v_org_str || E'\\n' ||
                         v_desc_b64 || E'\\n' ||
                         p_expiry_epoch::text || E'\\n' ||
                         p_nonce;

            -- 6. Compute and verify HMAC signature using derived bootstrap key
            v_bootstrap_key := public.hmac(pg_catalog.convert_to('storm-bootstrap-key:v1', 'utf8'), v_secret, 'sha256');
            v_expected_hmac := pg_catalog.lower(
                pg_catalog.encode(
                    public.hmac(pg_catalog.convert_to(v_message, 'utf8'), v_bootstrap_key, 'sha256'),
                    'hex'
                )
            );

            IF public.digest(p_assertion_token, 'sha256') != public.digest(v_expected_hmac, 'sha256') THEN
                RAISE EXCEPTION 'invalid_bootstrap_signature' USING ERRCODE = '28000';
            END IF;

            -- 7. Check and consume nonce atomically (replay protection) AFTER verification
            BEGIN
                INSERT INTO private_security.consumed_bootstrap_nonces (key_id, nonce, expiry_epoch)
                VALUES (v_key_id, p_nonce, p_expiry_epoch);
            EXCEPTION WHEN unique_violation THEN
                RAISE EXCEPTION 'bootstrap_assertion_already_consumed' USING ERRCODE = '23505';
            END;

            -- 8. Verify initial owner user exists in users table and is active
            IF NOT EXISTS (SELECT 1 FROM public.users WHERE id = p_owner_user_id AND is_active = true) THEN
                RAISE EXCEPTION 'owner_user_not_found_or_inactive' USING ERRCODE = '23503';
            END IF;

            -- 9. Verify organization authorization: owner must be an active member of the organization
            IF p_organization_id IS NOT NULL THEN
                IF NOT EXISTS (
                    SELECT 1 FROM public.organization_members
                     WHERE organization_id = p_organization_id
                       AND user_id = p_owner_user_id
                ) THEN
                    RAISE EXCEPTION 'unauthorized_organization_association' USING ERRCODE = '42501';
                END IF;
            END IF;

            -- 10. Atomic insert of Workspace and Initial Owner Membership
            INSERT INTO public.workspaces (id, organization_id, name, slug, description, created_at, updated_at)
            VALUES (p_workspace_id, p_organization_id, pg_catalog.btrim(p_name::text), p_slug, p_description, pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp());

            v_new_member_id := pg_catalog.gen_random_uuid();
            INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active, created_at, updated_at)
            VALUES (v_new_member_id, p_workspace_id, p_owner_user_id, 'workspace_admin', true, pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp());

            -- Periodic opportunistic cleanup: prune nonces expired > 10 minutes ago
            DELETE FROM private_security.consumed_bootstrap_nonces
             WHERE expiry_epoch < (v_now_epoch - 600);

            RETURN p_workspace_id;
        END;
        $$;
    """)
    op.execute("""
        ALTER FUNCTION public.bootstrap_workspace_with_owner(
            uuid, varchar, varchar, uuid, text, uuid, bigint, varchar, varchar, text
        ) OWNER TO storm_schema_owner;
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION public.bootstrap_workspace_with_owner(
            uuid, varchar, varchar, uuid, text, uuid, bigint, varchar, varchar, text
        ) FROM PUBLIC;
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION public.bootstrap_workspace_with_owner(
            uuid, varchar, varchar, uuid, text, uuid, bigint, varchar, varchar, text
        ) TO storm_app;
    """)

    # 10. Owner Policies on workspaces and workspace_members under FORCE ROW LEVEL SECURITY
    op.execute("DROP POLICY IF EXISTS workspaces_owner_insert_policy ON public.workspaces;")
    op.execute("CREATE POLICY workspaces_owner_insert_policy ON public.workspaces FOR INSERT TO storm_schema_owner WITH CHECK (true);")
    op.execute("DROP POLICY IF EXISTS workspaces_owner_select_policy ON public.workspaces;")
    op.execute("CREATE POLICY workspaces_owner_select_policy ON public.workspaces FOR SELECT TO storm_schema_owner USING (true);")

    op.execute("DROP POLICY IF EXISTS workspace_members_owner_insert_policy ON public.workspace_members;")
    op.execute("CREATE POLICY workspace_members_owner_insert_policy ON public.workspace_members FOR INSERT TO storm_schema_owner WITH CHECK (true);")
    op.execute("DROP POLICY IF EXISTS workspace_members_owner_select_policy ON public.workspace_members;")
    op.execute("CREATE POLICY workspace_members_owner_select_policy ON public.workspace_members FOR SELECT TO storm_schema_owner USING (true);")

    # 11. Enable and Force RLS on research_sessions (which was omitted from 0001 TENANT_TABLES)
    op.execute("ALTER TABLE public.research_sessions ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE public.research_sessions FORCE ROW LEVEL SECURITY;")

    # 12. Drop legacy GUC-based application policies across all 10 existing tables
    op.execute("DROP POLICY IF EXISTS workspace_isolation_policy ON public.workspaces;")
    op.execute("DROP POLICY IF EXISTS workspace_members_isolation_policy ON public.workspace_members;")
    op.execute("DROP POLICY IF EXISTS projects_isolation_policy ON public.projects;")
    op.execute("DROP POLICY IF EXISTS research_jobs_isolation_policy ON public.research_jobs;")
    op.execute("DROP POLICY IF EXISTS outbox_events_isolation_policy ON public.outbox_events;")
    op.execute("DROP POLICY IF EXISTS citations_isolation_policy ON public.citations;")
    op.execute("DROP POLICY IF EXISTS research_artifacts_isolation_policy ON public.research_artifacts;")
    op.execute("DROP POLICY IF EXISTS documents_isolation_policy ON public.documents;")
    op.execute("DROP POLICY IF EXISTS document_chunks_isolation_policy ON public.document_chunks;")
    op.execute("DROP POLICY IF EXISTS usage_records_isolation_policy ON public.usage_records;")
    op.execute("DROP POLICY IF EXISTS research_sessions_isolation_policy ON public.research_sessions;")

    # Also drop any newly named policies if re-running
    for tbl in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_app_policy ON public.{tbl};")

    # 13. Recreate hardened application RLS policies on all 11 tenant tables
    op.execute("""
        CREATE POLICY workspaces_app_policy ON public.workspaces
        TO storm_app
        USING (id = public.current_authorized_workspace_id())
        WITH CHECK (id = public.current_authorized_workspace_id());
    """)

    for tbl in (
        "workspace_members",
        "projects",
        "research_jobs",
        "research_sessions",
        "outbox_events",
        "citations",
        "research_artifacts",
        "documents",
        "document_chunks",
        "usage_records",
    ):
        op.execute(f"""
            CREATE POLICY {tbl}_app_policy ON public.{tbl}
            TO storm_app
            USING (workspace_id = public.current_authorized_workspace_id())
            WITH CHECK (workspace_id = public.current_authorized_workspace_id());
        """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Drop hardened application policies
    for tbl in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_app_policy ON public.{tbl};")

    # Revert research_sessions RLS
    op.execute("ALTER TABLE public.research_sessions NO FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE public.research_sessions DISABLE ROW LEVEL SECURITY;")

    # Drop owner policies
    op.execute("DROP POLICY IF EXISTS workspaces_owner_insert_policy ON public.workspaces;")
    op.execute("DROP POLICY IF EXISTS workspaces_owner_select_policy ON public.workspaces;")
    op.execute("DROP POLICY IF EXISTS workspace_members_owner_insert_policy ON public.workspace_members;")
    op.execute("DROP POLICY IF EXISTS workspace_members_owner_select_policy ON public.workspace_members;")

    # Recreate legacy GUC-based policies (reverting to 0005/0003 baseline)
    op.execute("""
        CREATE POLICY workspace_isolation_policy ON public.workspaces
        USING (id = current_setting('app.current_workspace_id', true)::uuid);
    """)
    op.execute("""
        CREATE POLICY workspace_members_isolation_policy ON public.workspace_members
        USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid);
    """)

    legacy_tables = [
        "projects",
        "citations",
        "research_artifacts",
        "documents",
        "document_chunks",
        "usage_records",
    ]
    for tbl in legacy_tables:
        op.execute(f"""
            CREATE POLICY {tbl}_isolation_policy ON public.{tbl}
            USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid)
            WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid);
        """)

    # outbox_events and research_jobs app policies from 0003
    op.execute("""
        CREATE POLICY outbox_events_isolation_policy ON public.outbox_events
        TO storm_app
        USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid)
        WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid);
    """)
    op.execute("""
        CREATE POLICY research_jobs_isolation_policy ON public.research_jobs
        TO storm_app
        USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid)
        WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid);
    """)

    # Drop functions
    op.execute("""
        DROP FUNCTION IF EXISTS public.bootstrap_workspace_with_owner(
            uuid, varchar, varchar, uuid, text, uuid, bigint, varchar, varchar, text
        );
    """)
    op.execute("DROP FUNCTION IF EXISTS public.list_user_workspaces(uuid);")
    op.execute("DROP FUNCTION IF EXISTS public.verify_workspace_membership(uuid, uuid);")
    op.execute("DROP FUNCTION IF EXISTS public.current_authorized_workspace_id();")
    op.execute("DROP FUNCTION IF EXISTS private_security.to_base64url(text);")

    # Drop private_security tables and schema
    op.execute("DROP TABLE IF EXISTS private_security.consumed_bootstrap_nonces;")
    op.execute("DROP TABLE IF EXISTS private_security.tenant_hmac_secrets;")
    op.execute("DROP SCHEMA IF EXISTS private_security CASCADE;")
