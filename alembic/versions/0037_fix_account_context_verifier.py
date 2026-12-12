"""Fix PostgreSQL conditional-expression syntax in account-context verification.

Revision ID: 0037_fix_account_context_verifier
Revises: 0036_document_ingestion_execution_fencing

The downgrade restores the prior verifier body and therefore reintroduces the
confirmed pg_catalog.coalesce defect. It is provided for Alembic reversibility,
not as a safe operational recovery.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0037_fix_account_context_verifier"
down_revision: Union[str, None] = "0036_document_ingestion_execution_fencing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


VERIFIER_BODY = r"""
DECLARE
    v_user_raw text;
    v_session_raw text;
    v_tv_raw text;
    v_token text;
    v_expiry_raw text;
    v_nonce text;
    v_key_id text;
    v_user_id uuid;
    v_session_id uuid;
    v_tv integer;
    v_expiry_epoch bigint;
    v_now_epoch bigint;
    v_secret bytea;
    v_derived_key bytea;
    v_message text;
    v_expected_hmac text;
    v_user_ok boolean;
    v_total bigint;
    v_revoked bigint;
    v_unrotated bigint;
    v_valid_heads bigint;
BEGIN
    IF session_user <> 'storm_app' THEN
        RETURN NULL;
    END IF;

    v_user_raw := pg_catalog.current_setting('app.current_user_id', true);
    v_session_raw := pg_catalog.current_setting('app.current_session_id', true);
    v_tv_raw := pg_catalog.current_setting('app.current_token_version', true);
    v_token := pg_catalog.current_setting('app.account_context_token', true);
    v_expiry_raw := pg_catalog.current_setting('app.account_context_expiry', true);
    v_nonce := pg_catalog.current_setting('app.account_context_nonce', true);
    v_key_id := pg_catalog.current_setting('app.account_context_key_id', true);

    IF v_user_raw IS NULL OR v_session_raw IS NULL OR v_tv_raw IS NULL
       OR v_token IS NULL OR v_expiry_raw IS NULL OR v_nonce IS NULL OR v_key_id IS NULL THEN
        RETURN NULL;
    END IF;

    IF v_user_raw !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
       OR v_session_raw !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
       OR v_tv_raw !~ '^[1-9][0-9]{0,9}$'
       OR v_expiry_raw !~ '^[0-9]{10,12}$'
       OR v_nonce !~ '^[0-9a-f]{16}$'
       OR v_token !~ '^[0-9a-f]{64}$'
       OR v_key_id !~ '^[A-Za-z0-9_-]{1,32}$' THEN
        RETURN NULL;
    END IF;

    v_user_id := v_user_raw::uuid;
    v_session_id := v_session_raw::uuid;
    v_tv := v_tv_raw::integer;
    v_expiry_epoch := v_expiry_raw::bigint;
    v_now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;

    IF v_expiry_epoch < v_now_epoch OR v_expiry_epoch > v_now_epoch + 86400 THEN
        RETURN NULL;
    END IF;

    SELECT secret_key INTO v_secret
      FROM private_security.tenant_hmac_secrets
     WHERE key_id = v_key_id AND is_active = true AND retired_at IS NULL;
    IF v_secret IS NULL THEN
        RETURN NULL;
    END IF;

    v_derived_key := public.hmac(
        pg_catalog.convert_to('storm-account-context-key:v1', 'UTF8'),
        v_secret,
        'sha256'
    );
    v_message := 'storm-account-context:v1:' || v_key_id || ':' || v_user_raw || ':'
                 || v_session_raw || ':' || v_tv_raw || ':' || v_expiry_raw || ':' || v_nonce;
    v_expected_hmac := pg_catalog.lower(pg_catalog.encode(
        public.hmac(pg_catalog.convert_to(v_message, 'UTF8'), v_derived_key, 'sha256'),
        'hex'
    ));
    IF public.digest(v_token, 'sha256') <> public.digest(v_expected_hmac, 'sha256') THEN
        RETURN NULL;
    END IF;

    SELECT EXISTS (
        SELECT 1
          FROM public.users u
         WHERE u.id = v_user_id
           AND u.deleted_at IS NULL
           AND u.is_active = true
           AND u.token_version = v_tv
    ) INTO v_user_ok;
    IF NOT v_user_ok THEN
        RETURN NULL;
    END IF;

    SELECT pg_catalog.count(r.id),
           COALESCE(pg_catalog.sum(CASE WHEN r.is_revoked THEN 1 ELSE 0 END), 0),
           COALESCE(pg_catalog.sum(CASE WHEN r.rotated_at IS NULL THEN 1 ELSE 0 END), 0),
           COALESCE(pg_catalog.sum(CASE WHEN r.rotated_at IS NULL AND r.is_revoked = false AND r.expires_at > pg_catalog.clock_timestamp() THEN 1 ELSE 0 END), 0)
      INTO v_total, v_revoked, v_unrotated, v_valid_heads
      FROM public.refresh_token_records r
     WHERE r.user_id = v_user_id
       AND r.family_id = v_session_id;

    IF v_total < 1 OR v_revoked <> 0 OR v_unrotated <> 1 OR v_valid_heads <> 1 THEN
        RETURN NULL;
    END IF;

    RETURN pg_catalog.jsonb_build_object(
        'user_id', v_user_raw,
        'session_id', v_session_raw,
        'token_version', v_tv
    );
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END;
"""


def _replace_verifier(body: str) -> None:
    op.execute(
        "CREATE OR REPLACE FUNCTION private_security.verified_account_context() "
        "RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER "
        "SET search_path = pg_catalog, public, private_security, pg_temp "
        f"AS $function${body}$function$"
    )


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # CREATE OR REPLACE preserves the existing owner and ACL. Keep these function
    # security attributes identical to the 0034 definition.
    _replace_verifier(VERIFIER_BODY)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # Restoring 0034's body is technically reversible but restores the known bug.
    _replace_verifier(VERIFIER_BODY.replace("COALESCE(", "pg_catalog.coalesce("))
