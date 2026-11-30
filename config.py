import ipaddress
import json
import logging
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# Duplicated from workshop_lines.SLUGS rather than imported: that module pulls
# in db and swx.provision, and config must stay importable before either.
_WORKSHOP_STEP_SLUGS = ("hello", "tool", "skills", "complete")


def _sw_host(space: str) -> str:
    if not space:
        return ""
    return space if "." in space else f"{space}.signalwire.com"


# Hosting providers that hand out ephemeral URLs. A webhook pointed at one of
# these dies silently the moment the tunnel or preview restarts, so
# provisioning must stay off while the app runs behind one.
#
# replit.dev / repl.co are the *editor preview* domains: they serve whatever
# the workspace happens to be running and go away when the editor stops, so
# they are ephemeral in exactly the way that matters here. The deployment
# domain (replit.app) is durable and therefore absent from this list.
_UNSTABLE_HOST_SUFFIXES = ("trycloudflare.com", "ngrok.io", "ngrok-free.app",
                           "loca.lt", "replit.dev", "repl.co")


def _replit_app_url() -> str:
    """Public https URL of this app inferred from the Replit environment.

    Deployments expose their own domain in REPLIT_DOMAINS; the editor exposes
    REPLIT_DEV_DOMAIN. Deriving APP_URL from these removes the single most
    error-prone piece of manual setup: APP_URL had to be correct *before* the
    first deploy, and getting it wrong silently disabled provisioning and the
    post-prompt callback rather than raising.

    The derived value is still run through stable_public_host, so inferring an
    editor-preview domain does not quietly enable provisioning behind one.
    """
    domains = os.getenv("REPLIT_DOMAINS", "")
    host = next((d.strip() for d in domains.split(",") if d.strip()), "")
    host = host or os.getenv("REPLIT_DEV_DOMAIN", "").strip()
    return f"https://{host}" if host else ""


def _is_unstable_host(host: str) -> bool:
    if not host or host in ("localhost", "127.0.0.1"):
        return True
    for suffix in _UNSTABLE_HOST_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _parse_step_numbers(raw: str) -> dict:
    """WORKSHOP_STEP_NUMBERS is a JSON object of step slug -> E.164. Anything
    unparseable means no dedicated lines, never a boot failure.

    But it must never be unparseable *quietly*. A single mistyped character
    (2026-10-13: a missing closing quote after the `tool` number) turns the
    whole map into {}, and an empty map does not just drop the phone numbers
    from the step cards — renderDialStrip in templates/workshop.html hangs the
    browser-call orb off the number strip, so the "Talk now" button vanishes
    with them. One typo in a secret reads to an attendee as "every way of
    calling every version is broken", with nothing in any log saying why.
    """
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError as e:
        log.error(
            "WORKSHOP_STEP_NUMBERS is not valid JSON (%s), so it is being "
            "ignored entirely: every workshop step card will render with no "
            "dedicated line AND no browser-call button. Expected a JSON "
            'object of step slug -> E.164, e.g. {"hello": "+15551230000"}.', e)
        return {}
    if not isinstance(parsed, dict):
        log.error(
            "WORKSHOP_STEP_NUMBERS parsed as %s, not a JSON object, so it is "
            "being ignored: every workshop step card will render with no "
            "dedicated line AND no browser-call button.",
            type(parsed).__name__)
        return {}
    unknown = sorted(set(parsed) - set(_WORKSHOP_STEP_SLUGS))
    if unknown:
        log.warning(
            "WORKSHOP_STEP_NUMBERS names unknown step slugs %s; those cards "
            "will not find a number. Known slugs: %s.",
            ", ".join(unknown), ", ".join(_WORKSHOP_STEP_SLUGS))
    return {str(k): str(v) for k, v in parsed.items() if v}


@dataclass
class Settings:
    sw_host: str = ""
    project_id: str = ""
    token: str = ""
    database_url: str = "sqlite:///showcase.db"
    app_url: str = ""                      # public base URL (Replit) for SWML + media
    swml_auth_user: str = "signalwire"
    swml_auth_password: str = ""
    postprompt_user: str = "postprompt"
    postprompt_password: str = ""
    admin_email: str = ""
    admin_password: str = ""
    swaig_secret: str = ""
    port: int = 5000
    # Guest-token limits. These bound how many browser calls can be placed on
    # the HOUSE space, so they are the app's spend guard — but set too tight
    # they defeat the point of a public demo portal.
    #
    #   token_rate_limit (per session) must comfortably exceed the number of
    #   visitor-dialable demos, or someone working down the rail hits a wall
    #   partway through. There are 8 today; 5 was less than that.
    #
    #   token_ip_rate_limit is per *public* IP. A workshop room, office, or
    #   classroom shares one, so this is effectively a per-room budget and
    #   has to hold a whole audience, not one person.
    #
    #   token_global_rate_limit is the real backstop against a runaway loop;
    #   keep it as the tightest meaningful ceiling.
    token_rate_limit: int = 25
    token_rate_window_minutes: int = 60
    token_ip_rate_limit: int = 120
    token_global_rate_limit: int = 300
    events_rate_limit: int = 120
    events_global_rate_limit: int = 600
    events_retention_days: int = 30
    # Chat (AI Chat API) limits. Chat runs on the HOUSE space only, so these
    # bound model-turn spend the same way token limits bound call spend:
    # per session, per IP, and process-wide, all within
    # token_rate_window_minutes. chat_enabled is the kill switch for the day
    # the pre-release chat kernel misbehaves: endpoints answer 503, nothing
    # else changes.
    chat_enabled: bool = True
    chat_rate_limit: int = 60
    chat_ip_rate_limit: int = 120
    chat_global_rate_limit: int = 600
    # Sigmond's search server (the SDK's native_vector_search skill, remote
    # mode). Empty URL means the knowledge method is not configured.
    sigmond_search_url: str = ""
    sigmond_search_user: str = ""
    sigmond_search_password: str = ""
    sigmond_search_index: str = "signalwire_unified"
    # Auto claim intake (routes/insurance_api.py). The secret signs conversation
    # handles; unset, it is derived from a stable app secret (see
    # insurance_master). The key is PUBLISHABLE: it ships in the page and only
    # gates the gateway URL. Everything is same-origin: the app's own origin is
    # the only one allowed.
    insurance_secret: str = ""
    insurance_key: str = "pk_tryit_insurance"
    # Per-minute caps on the gateway, per client IP and process-wide. Visitors
    # share the house space, so these (not the gateway's own counters) are what
    # keep one visitor from using up everyone's budget.
    insurance_new_conv_per_ip_per_min: int = 6
    insurance_turns_per_ip_per_min: int = 40
    insurance_new_conv_global_per_min: int = 300
    # Dedicated inbound lines, one per workshop step slug (hello/tool/skills/
    # complete), pre-provisioned on the app's own space and pointed at this
    # app. Display-only: shown ungated as click-to-call on every step card.
    step_numbers: dict = field(default_factory=dict)

    @property
    def house_creds(self) -> dict | None:
        """The app's own space creds in provision.client_for() shape, or None.

        Inbound is never login-gated: browser-call tokens fall back to these
        creds for visitors who haven't connected a space. Outbound endpoints
        must never use this — they require the visitor's own creds — with one
        exception: a Pathfinder run, whose dial is on-net only (Call Fabric
        address to address, no PSTN), see sessions.require_pathfinder_creds.
        """
        if self.sw_host and self.project_id and self.token:
            return {"space": self.sw_host, "project_id": self.project_id,
                    "token": self.token}
        return None

    @property
    def insurance_master(self) -> bytes | None:
        """Root secret for the claim intake's signed handles, or None.

        INSURANCE_SECRET when set; otherwise derived from a stable app secret
        (the SWAIG secret, else the SWML basic-auth password; both are
        generated once and stored by app_secrets). None fails the insurance
        routes closed: with a random per-process secret every restart would
        silently invalidate every open conversation.
        """
        import hashlib
        import hmac
        if self.insurance_secret:
            return self.insurance_secret.encode()
        base = self.swaig_secret or self.swml_auth_password
        if not base:
            return None
        return hmac.new(base.encode(), b"insurance-claims-handles",
                        hashlib.sha256).digest()

    @property
    def stable_public_host(self) -> bool:
        """True only when app_url is set and points at a durable public host.

        Provisioning writes a webhook URL into the visitor's own SignalWire
        space. On an ephemeral tunnel or preview host that URL goes dead the
        moment the process restarts, so provisioning must stay disabled
        until the app runs behind a stable domain.
        """
        if not self.app_url:
            return False
        host = (urlsplit(self.app_url).hostname or "").lower()
        return not _is_unstable_host(host)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            # SIGNALWIRE_SPACE is the SDK Workshop's name for the same value
            # and is still set on migrated deployments. Accepting it as an
            # alias avoids a silent downgrade: without a space name there are
            # no house creds, so anonymous browser calling turns itself off
            # with no error anywhere.
            sw_host=_sw_host(os.getenv("SIGNALWIRE_SPACE_NAME")
                             or os.getenv("SIGNALWIRE_SPACE", "")),
            project_id=os.getenv("SIGNALWIRE_PROJECT_ID", ""),
            # SIGNALWIRE_API_TOKEN is what the Dashboard's credentials block
            # calls it, so that block can be pasted into secrets as-is.
            token=(os.getenv("SIGNALWIRE_TOKEN")
                   or os.getenv("SIGNALWIRE_API_TOKEN", "")),
            database_url=os.getenv("DATABASE_URL", "sqlite:///showcase.db"),
            app_url=(os.getenv("SWML_PROXY_URL_BASE")
                     or os.getenv("APP_URL")
                     or _replit_app_url()),
            swml_auth_user=os.getenv("SWML_BASIC_AUTH_USER", "signalwire"),
            swml_auth_password=os.getenv("SWML_BASIC_AUTH_PASSWORD", ""),
            postprompt_user=os.getenv("POSTPROMPT_AUTH_USER", "postprompt"),
            postprompt_password=os.getenv("POSTPROMPT_AUTH_PASSWORD", ""),
            admin_email=os.getenv("ADMIN_EMAIL", ""),
            admin_password=os.getenv("ADMIN_PASSWORD", ""),
            swaig_secret=os.getenv("SIGNALWIRE_SWAIG_SECRET", ""),
            port=int(os.getenv("PORT", "5000")),
            token_rate_limit=int(os.getenv("TOKEN_RATE_LIMIT", "25")),
            token_rate_window_minutes=int(os.getenv("TOKEN_RATE_WINDOW_MINUTES", "60")),
            token_ip_rate_limit=int(os.getenv("TOKEN_IP_RATE_LIMIT", "120")),
            token_global_rate_limit=int(os.getenv("TOKEN_GLOBAL_RATE_LIMIT", "300")),
            events_rate_limit=int(os.getenv("EVENTS_RATE_LIMIT", "120")),
            events_global_rate_limit=int(os.getenv("EVENTS_GLOBAL_RATE_LIMIT", "600")),
            events_retention_days=int(os.getenv("EVENTS_RETENTION_DAYS", "30")),
            chat_enabled=os.getenv("CHAT_ENABLED", "1").lower()
                not in ("0", "false", "no"),
            chat_rate_limit=int(os.getenv("CHAT_RATE_LIMIT", "60")),
            chat_ip_rate_limit=int(os.getenv("CHAT_IP_RATE_LIMIT", "120")),
            chat_global_rate_limit=int(os.getenv("CHAT_GLOBAL_RATE_LIMIT", "600")),
            sigmond_search_url=os.getenv("SIGMOND_SEARCH_URL", ""),
            sigmond_search_user=os.getenv("SIGMOND_SEARCH_USER", ""),
            sigmond_search_password=os.getenv("SIGMOND_SEARCH_PASSWORD", ""),
            sigmond_search_index=os.getenv("SIGMOND_SEARCH_INDEX") or "signalwire_unified",
            insurance_secret=os.getenv("INSURANCE_SECRET", ""),
            insurance_key=os.getenv("INSURANCE_KEY") or "pk_tryit_insurance",
            insurance_new_conv_per_ip_per_min=int(os.getenv("INSURANCE_NEW_CONV_PER_IP_PER_MIN", "12")),
            insurance_turns_per_ip_per_min=int(os.getenv("INSURANCE_TURNS_PER_IP_PER_MIN", "40")),
            insurance_new_conv_global_per_min=int(os.getenv("INSURANCE_NEW_CONV_GLOBAL_PER_MIN", "300")),
            step_numbers=_parse_step_numbers(os.getenv("WORKSHOP_STEP_NUMBERS", "")),
        )
