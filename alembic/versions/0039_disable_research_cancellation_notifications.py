"""Stop creating persistent notifications for research cancellations.

Revision ID: 0039_disable_research_cancellation_notifications
Revises: 0038_fix_notification_delivery_sql

The two notification-only provenance triggers now skip cancellation events and
terminal transitions. Other research and document notification producers keep
their existing trigger functions and behavior. Downgrading restores cancellation
notification production and the pre-claim cancellation trigger conflict.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0039_disable_research_cancellation_notifications"
down_revision: Union[str, None] = "0038_fix_notification_delivery_sql"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # These triggers exist solely to mint notification transition provenance.
    # Filtering at the producer boundary leaves Activity validation, worker
    # capabilities, status guards, and all non-cancellation notifications intact.
    op.execute("DROP TRIGGER activity_event_notification_provenance ON public.activity_events")
    op.execute("""
        CREATE TRIGGER activity_event_notification_provenance
        AFTER INSERT ON public.activity_events
        FOR EACH ROW
        WHEN (NEW.event_type <> 'research.cancelled')
        EXECUTE FUNCTION private_security.capture_notification_research_activity()
    """)

    op.execute("DROP TRIGGER research_job_notification_provenance ON public.research_jobs")
    op.execute("""
        CREATE TRIGGER research_job_notification_provenance
        AFTER UPDATE OF status ON public.research_jobs
        FOR EACH ROW
        WHEN (NEW.status <> 'cancelled')
        EXECUTE FUNCTION private_security.capture_notification_research_transition()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # This intentionally restores the old notification policy and its known
    # pre-claim cancellation rejection; it is not a safe operational recovery.
    op.execute("DROP TRIGGER research_job_notification_provenance ON public.research_jobs")
    op.execute("""
        CREATE TRIGGER research_job_notification_provenance
        AFTER UPDATE OF status ON public.research_jobs
        FOR EACH ROW
        EXECUTE FUNCTION private_security.capture_notification_research_transition()
    """)

    op.execute("DROP TRIGGER activity_event_notification_provenance ON public.activity_events")
    op.execute("""
        CREATE TRIGGER activity_event_notification_provenance
        AFTER INSERT ON public.activity_events
        FOR EACH ROW
        EXECUTE FUNCTION private_security.capture_notification_research_activity()
    """)
