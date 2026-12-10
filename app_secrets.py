"""Auto-provision the app's own secrets so a missing env var degrades to
"generated once and remembered" instead of a silent production failure.

Each of these three secrets fails quietly when it is missing:

  SWML_BASIC_AUTH_PASSWORD  The SDK generates a random password per process
                            when this is unset. Every SWML URL written into a
                            SignalWire Space embeds the value that was current
                            at provisioning time, so the next restart 401s
                            every inbound call — and nothing in the app errors.

  POSTPROMPT_AUTH_PASSWORD  app._postprompt_url() returns None when unset, so
                            set_post_prompt_url() is simply never called. Calls
                            connect and complete normally; the AI summary never
                            arrives and /api/postprompt/final reports
                            found: false forever.

  ADMIN_PASSWORD            /admin answers 503 "Admin not configured".

Precedence is env var > stored row > freshly generated row. An explicitly set
environment variable therefore always wins, which keeps deployments that
already set these as deployment secrets working unchanged, and keeps the test
suite hermetic (conftest sets them explicitly).

Rotation: delete the row (and unset the env var) and restart. For SWML auth,
re-provision the affected handlers afterwards — the old password is baked into
URLs already written into the Space.
"""
import logging
import os
import secrets as _secrets

import db as dbmod

log = logging.getLogger(__name__)

# name -> (env var, number of random bytes)
_MANAGED = {
    "swml_auth_password": ("SWML_BASIC_AUTH_PASSWORD", 24),
    "postprompt_password": ("POSTPROMPT_AUTH_PASSWORD", 24),
    "admin_password": ("ADMIN_PASSWORD", 18),
    # signalwire-sdk >= 3.5 signs a per-call token into every SWAIG function
    # URL with this secret. Unset, each process picks a random one, so a
    # restart mid-call fails that call's tool requests. Penny (the guardrails
    # agent) refuses to start without it at all.
    "swaig_secret": ("SIGNALWIRE_SWAIG_SECRET", 32),
}


# Env vars this module exported itself. Needed because materialize() writes
# SWML_BASIC_AUTH_* into os.environ for the SDK to read; without this, a second
# materialize() in the same process (every test that builds create_server(),
# and any future re-boot) would read back its own export and mistake it for an
# operator-supplied value — silently pinning one test's generated secret across
# every later database.
_SELF_EXPORTED: set[str] = set()


def _operator_env(env_var: str) -> str:
    """The env var's value only if a human set it, not if we exported it."""
    if env_var in _SELF_EXPORTED:
        return ""
    return os.environ.get(env_var, "")


def _get_or_create(name: str, nbytes: int) -> tuple[str, bool]:
    """Return (value, created). Concurrent boots are not a concern — this app
    is single-process by design (see Procfile) — but the unique primary key
    makes a double-insert fail loudly rather than silently fork the secret."""
    from models import AppSecret
    session = dbmod.SessionLocal()
    try:
        row = session.get(AppSecret, name)
        if row:
            return row.value, False
        value = _secrets.token_urlsafe(nbytes)
        session.add(AppSecret(name=name, value=value))
        session.commit()
        return value, True
    finally:
        session.close()


def materialize(settings) -> dict:
    """Fill in any unset managed secret on `settings`, persisting what it
    generates, and export the SWML pair to os.environ.

    The environ export matters for ordering: the SignalWire SDK reads
    SWML_BASIC_AUTH_USER/PASSWORD at *agent construction* time, so this must
    run before create_server() builds any agent. Returns {name: "env" |
    "stored" | "generated"} for logging and tests.

    Requires db.init_db() to have run.
    """
    origin = {}
    for name, (env_var, nbytes) in _MANAGED.items():
        env_value = _operator_env(env_var)
        if env_value:
            setattr(settings, name, env_value)
            origin[name] = "env"
            continue
        value, created = _get_or_create(name, nbytes)
        setattr(settings, name, value)
        origin[name] = "generated" if created else "stored"

    # The SDK reads these from the environment, not from Settings.
    #
    # Only the SWML pair goes here. Do NOT add the post-prompt pair: callers
    # that need it at SWML-render time are handed the resolved URL by
    # app.py instead (see _sidecar_events_url). Routing it through this
    # export would put it under _SELF_EXPORTED, whose operator-vs-self
    # bookkeeping is process-global and order-dependent -- and unlike the SWML
    # vars, tests set POSTPROMPT_AUTH_PASSWORD explicitly, so one early
    # materialize() with it unset would mask it for every later caller.
    for env_var, value in (("SWML_BASIC_AUTH_USER", settings.swml_auth_user),
                           ("SWML_BASIC_AUTH_PASSWORD", settings.swml_auth_password),
                           # Read by every AgentBase at construction (3.5+).
                           ("SIGNALWIRE_SWAIG_SECRET", settings.swaig_secret)):
        if not _operator_env(env_var):
            _SELF_EXPORTED.add(env_var)
        os.environ[env_var] = value

    # Admin is unusable without a username, and unlike the other two there is
    # no safe way to invent one. Fail closed but say so.
    if not settings.admin_email:
        log.warning(
            "ADMIN_EMAIL is unset, so /admin stays closed (503) even though an "
            "admin password is provisioned. Set ADMIN_EMAIL to open it.")

    newly = sorted(n for n, o in origin.items() if o == "generated")
    if newly:
        log.warning(
            "Auto-provisioned and stored %s in the app_secrets table (env vars "
            "were unset). These persist across restarts; set the matching env "
            "vars to override, or delete the rows to rotate.", ", ".join(newly))
    return origin


def admin_credentials(settings) -> tuple[str, str] | None:
    """The admin login to surface at boot, or None when /admin stays closed.

    Only returned when the password was auto-provisioned — if an operator set
    ADMIN_PASSWORD themselves there is nothing to tell them, and echoing it
    into the logs would be a gratuitous disclosure.
    """
    if not (settings.admin_email and settings.admin_password):
        return None
    if _operator_env("ADMIN_PASSWORD"):
        return None
    return settings.admin_email, settings.admin_password
