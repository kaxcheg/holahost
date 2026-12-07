"""Row-level security: what both persistence stacks agree on, as data.

Optional — only a service whose rows belong to a subject uses this. A service whose table
is a ledger nobody is isolated from (a usage journal read by an operator, say) needs
neither half and should not carry the setting.

The two operations — binding the current subject to a transaction, and refusing to serve as
a role that bypasses the policies — are each stack's own to perform on its own connection
(``bind_rls_owner`` and ``assert_rls_is_enforced`` of ``holahost_sqlalchemy`` and of
``holahost_django``). What must not differ between them is here: the setting a policy
reads, the question asked of the role, and the words the process stops with.

What is deliberately **not** here is the policy itself. A migration's SQL is history: it
records what was applied, and a helper that changes later would silently change the meaning
of migrations already run. The recipe is in the README, to be written out in each service's
migration where it can be read next to the table it protects.
"""

from __future__ import annotations

DEFAULT_OWNER_SETTING = "app.current_owner"
"""The transaction-scoped setting a policy compares a row's owner with."""

ROLE_BYPASSES_RLS_QUERY = (
    "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
)
"""True when the connected role is exempt from row-level security.

Where isolation has exactly one enforcement point — the policies, with no adapter filtering
by subject in its own SQL — a connecting role that is a superuser or carries ``BYPASSRLS``
silently serves and mutates every other subject's rows. Asked once at startup, under either
stack, so both refuse to start on exactly the same condition.
"""

RLS_BYPASSED_MESSAGE = (
    "refusing to start: the configured Postgres role bypasses row-level security "
    "(superuser or BYPASSRLS), which disables subject isolation entirely. The "
    "deploy's provisioning step creates the application role without either "
    "attribute — check that it ran, and that the application is not connecting as "
    "the database container's own initdb superuser."
)
