"""SignalWire Showcase - server factory."""
import logging
import traceback
from pathlib import Path

from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from signalwire import AgentServer

import app_secrets
import db as dbmod
from config import Settings

HOST = "0.0.0.0"
BASE_DIR = Path(__file__).parent

log = logging.getLogger(__name__)


def _postprompt_url(settings: Settings) -> str | None:
    """Basic-auth post-prompt callback URL for /webhooks/postprompt, or None
    if the app isn't configured to receive it.

    Returning None means set_post_prompt_url() never gets called, and that
    failure is invisible from the outside: calls connect, the agent runs, and
    the summary simply never arrives. app_secrets.materialize() now guarantees
    a password, so the only remaining way to land here is an unresolvable
    app_url — which is worth a loud log line rather than a shrug.
    """
    if not (settings.app_url and "://" in settings.app_url):
        log.warning(
            "No usable APP_URL (got %r), so agents will run WITHOUT a "
            "post-prompt callback: calls will work but no AI summary will ever "
            "be recorded. Set APP_URL to this app's public https URL.",
            settings.app_url)
        return None
    if not settings.postprompt_password:
        log.warning("No post-prompt password; skipping post-prompt callback.")
        return None
    scheme, rest = settings.app_url.split("://", 1)
    return (f"{scheme}://{settings.postprompt_user}:{settings.postprompt_password}"
            f"@{rest}/webhooks/postprompt")


def _sidecar_events_url(settings: Settings) -> str | None:
    """Basic-auth URL for the Sales Copilot's event sink, or None if it cannot
    be built.

    Same shape and same reasoning as _postprompt_url: the sink authenticates
    every POST, so an unauthenticated URL means every coaching event 401s and
    the coach panel stays empty while the call itself works perfectly. The agent
    cannot derive this itself -- the password is auto-provisioned into the
    database and only reaches app.state.settings.
    """
    if not (settings.app_url and "://" in settings.app_url):
        log.warning(
            "No usable APP_URL (got %r), so the Sales Copilot will run WITHOUT "
            "an authenticated events URL: the call will connect but no coaching "
            "will ever reach the panel.", settings.app_url)
        return None
    if not settings.postprompt_password:
        log.warning("No post-prompt password; Sales Copilot coaching events "
                    "would 401 at the sink. Skipping events URL.")
        return None
    scheme, rest = settings.app_url.split("://", 1)
    return (f"{scheme}://{settings.postprompt_user}:{settings.postprompt_password}"
            f"@{rest}/webhooks/sidecar/events")


def create_server(settings: Settings | None = None) -> AgentServer:
    settings = settings or Settings.from_env()
    dbmod.init_db(settings.database_url)

    # Must precede AgentServer/agent construction: the SDK reads
    # SWML_BASIC_AUTH_* from os.environ when each agent is built, and would
    # otherwise invent a per-process password that dies with the process.
    origin = app_secrets.materialize(settings)
    creds = app_secrets.admin_credentials(settings)
    # Only on the boot that generated it: logging the stored password on every
    # restart would leave it in every log retention window.
    if creds and origin.get("admin_password") == "generated":
        log.warning("Admin login (auto-provisioned, stored): %s / %s", *creds)
    elif creds:
        log.info("Admin login for %s is the stored, auto-provisioned password; "
                 "set ADMIN_PASSWORD to choose one.", creds[0])

    # The house space is what makes the demos zero-friction: every inbound
    # browser call falls back to it, so a visitor never has to bring
    # credentials just to talk to an agent. Without it, click-to-call fails
    # for every anonymous visitor on every demo at once — a whole-app outage
    # that otherwise only shows up as "no token" in one browser console.
    if not settings.house_creds:
        log.error(
            "No house SignalWire Space configured, so anonymous browser calling "
            "is DISABLED for every demo and every workshop step. Set "
            "SIGNALWIRE_SPACE_NAME (or SIGNALWIRE_SPACE), SIGNALWIRE_PROJECT_ID "
            "and SIGNALWIRE_TOKEN. Outbound still requires the visitor's own "
            "connected space, by design.")

    # Live Wire (workshop.live_events): resolve a debug-event's call_info to
    # the attendee session that connected the project, same lookup
    # _session_for_payload's project_id fallback uses (routes/webhooks.py).
    from routes.webhooks import session_for_project
    from workshop import live_events
    live_events.set_session_resolver(
        lambda call_info: session_for_project(call_info.get("project_id")))

    server = AgentServer(host=HOST, port=settings.port)

    # AgentServer's built-in security middleware stamps X-Frame-Options: DENY
    # on every response (hardcoded, no config knob, still so in signalwire-sdk 3.18.2),
    # which makes the gallery shell's same-origin iframes of hosted apps
    # (/apps/bobbys/ etc.) fail with "refused to connect". Registering after
    # theirs makes this middleware outermost, so it rewrites the header last:
    # SAMEORIGIN keeps clickjacking protection but lets our own shell frame us.
    @server.app.middleware("http")
    async def allow_same_origin_framing(request, call_next):
        # A hosted app an admin switched off on the Fleet page: its document
        # 404s like an unknown demo. Only the page itself -- its assets keep
        # serving, so a tab already open does not break mid-call.
        path = request.url.path
        if path.startswith("/apps/"):
            parts = path.split("/")
            if len(parts) <= 4 and parts[3:] in ([], [""], ["index.html"]):
                from experiences.demo_toggles import is_off
                if is_off(parts[2]):
                    response = HTMLResponse(
                        "<!doctype html><title>Demo unavailable</title>"
                        "<p>This demo is switched off right now.</p>",
                        status_code=404)
                    response.headers["Cache-Control"] = "no-cache"
                    return response
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        # Hosted app documents carry Last-Modified but no Cache-Control, so
        # browsers heuristically cache them for hours — long enough to keep
        # replaying a stale security header. Force revalidation on every load.
        if request.url.path.startswith("/apps/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # AgentServer.__init__ already registers a GET /health route (returning
    # {"status": "ok", ...}) before we get control here. Starlette matches
    # routes in registration order, so a naive re-registration of the same
    # path would never be reached. Remove the built-in one so ours (with the
    # {"status": "healthy"} contract this app exposes) is authoritative.
    server.app.router.routes = [
        r for r in server.app.router.routes if getattr(r, "path", None) != "/health"
    ]

    server.app.state.settings = settings
    server.app.state.templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    apps_dir = BASE_DIR / "web" / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)

    # These demos keep their assets only under web/apps/<demo>/ for the
    # hosted UI. Agents still hand the platform /static/<demo>/ URLs, so
    # these aliases keep those URLs working unchanged: no agent, no SWML,
    # and nothing the platform has already cached has to change. Registered
    # BEFORE the general /static mount because Starlette matches routes in
    # order, so the specific prefix has to win.
    #
    # Only these two: the other legacy dirs (santa, cabby, guacamole,
    # afterhours) hold files that are unique to them or differ from the hosted
    # copy, so they stay where they are. tests/test_platform_media_urls.py
    # pins the whole URL surface either way.
    for _demo in ("blackjack", "ginos"):
        _target = apps_dir / _demo
        # StaticFiles raises at construction on a missing directory, which
        # would take the whole app down at import time. A missing hosted tree
        # should degrade to a 404 on those assets, not a boot failure.
        if _target.is_dir():
            server.app.mount(
                f"/static/{_demo}",
                StaticFiles(directory=str(_target)),
                name=f"static-{_demo}",
            )

    server.app.mount("/static", StaticFiles(directory=str(BASE_DIR / "web")), name="static")

    # Healthcare Front Desk moved from /apps/riverside/ to /apps/healthcare/; keep old links working.
    # Registered before the /apps mount, which would otherwise answer first with a 404.
    @server.app.get("/apps/riverside")
    @server.app.get("/apps/riverside/")
    def _riverside_moved():
        return RedirectResponse("/apps/healthcare/", status_code=301)

    server.app.mount("/apps", StaticFiles(directory=str(apps_dir), html=True), name="apps")

    # Cache-buster: newest mtime under web/ becomes ?v= on every /static
    # asset link, so browsers pick up redeployed JS/CSS without a hard
    # refresh. Computed once per process start.
    web_dir = BASE_DIR / "web"
    asset_v = str(int(max(
        (p.stat().st_mtime for p in web_dir.rglob("*") if p.is_file()),
        default=0)))
    server.app.state.templates.env.globals["asset_v"] = asset_v

    from routes.admin import router as admin_router
    from routes.api import router as api_router
    from routes.cinebot_api import router as cinebot_api_router
    from routes.chat_api import router as chat_api_router
    from routes.help_api import router as help_api_router
    from routes.experience_api import router as experience_api_router
    from routes.pages import router as pages_router
    from routes.pathfinder_api import router as pathfinder_api_router
    from routes.qa_api import router as qa_api_router
    from routes.riverside_api import mount_gateways as mount_riverside_gateways
    from routes.riverside_api import router as riverside_api_router
    from routes.sidecar_api import router as sidecar_api_router
    from routes.space import router as space_router
    from routes.webhooks import router as webhooks_router
    from routes.workshop_api import router as workshop_api_router
    from routes.workshop_setup import router as workshop_setup_router
    from routes.knowledge_api import router as knowledge_api_router
    from routes.insurance_api import mount_gateways as mount_insurance_gateways
    from routes.insurance_api import router as insurance_api_router
    server.app.include_router(pages_router)
    server.app.include_router(admin_router)
    server.app.include_router(api_router)
    server.app.include_router(cinebot_api_router)
    server.app.include_router(chat_api_router)
    server.app.include_router(help_api_router)
    server.app.include_router(experience_api_router)
    server.app.include_router(pathfinder_api_router)
    server.app.include_router(qa_api_router)
    server.app.include_router(riverside_api_router)
    mount_riverside_gateways(server.app)
    server.app.include_router(sidecar_api_router)
    server.app.include_router(space_router)
    server.app.include_router(webhooks_router)
    server.app.include_router(workshop_api_router)
    server.app.include_router(workshop_setup_router)
    server.app.include_router(knowledge_api_router)
    server.app.include_router(insurance_api_router)
    # The gateway and handoff paths forward to per-project SDK routers chosen
    # per request, so they are raw ASGI routes.
    mount_insurance_gateways(server.app)

    # SSE subscriber dict (queue -> showcase session id, or None if
    # unattributed) for the sidecar events pipeline (routes/sidecar_api.py).
    # Created eagerly so broadcast_event() has somewhere to look even before
    # the first browser subscribes; the event loop itself is captured lazily
    # on first subscribe (see sidecar_stream()).
    server.app.state.sidecar_subscribers = {}

    # Per-call competitor detector/sink state (routes/sidecar_api.py's
    # `_competitor_pass`, experiences/sidecar/competitors.py's `call_state`),
    # keyed the same way sidecar_subscribers is keyed above. bind_app lets
    # the coach's `flag_competitor` tool (experiences/sidecar/agent.py) reach
    # this same app.state from inside a SWAIG handler, which has no request
    # object to hang it off of -- same module-level-state pattern as
    # swx.provision.handler_registry.
    server.app.state.sidecar_detectors = {}
    from experiences.sidecar import competitors as _sidecar_competitors
    _sidecar_competitors.bind_app(server.app)

    from experiences.order_desk.agent import STORE as _order_desk_store
    server.app.state.order_desk_store = _order_desk_store

    import sessions as sessions_mod
    sessions_mod.attach(server.app)

    @server.app.get("/health")
    def health():
        return {"status": "healthy", "app": "signalwire-showcase"}

    from experiences.insurance_claims.hub import hub as insurance_hub
    insurance_hub.configure(settings)

    from experiences.registry import EXPERIENCES
    from experiences.riverside.hosting import hub as riverside_hub
    riverside_hub.configure(settings)

    agents = []
    for entry in EXPERIENCES:
        if not entry["live"]:
            continue
        agent = entry["agent_factory"]()
        pp_url = _postprompt_url(settings)
        # Agents whose own on_summary feeds a chat/voice handoff (Riverside, insurance claims)
        # keep the SDK's default post-prompt route instead of the shared sink.
        if pp_url and not getattr(agent, "owns_post_prompt", False):
            agent.set_post_prompt_url(pp_url)
        # The Sales Copilot reports coaching over its own authenticated sink
        # instead of a post-prompt, so it needs the same treatment: it cannot
        # build the URL itself (see _sidecar_events_url).
        if hasattr(agent, "set_events_url"):
            ev_url = _sidecar_events_url(settings)
            if ev_url:
                agent.set_events_url(ev_url)
        # Reflect the agent's real SWAIG tools onto the registry entry so the
        # "how it is built" panel lists every tool instead of one hand-picked
        # snippet. Deriving tool_count here also keeps it from drifting.
        try:
            import inspect, textwrap
            fns = agent._tool_registry.get_all_functions()
            tools = []
            for name, fn in fns.items():
                # A tool is either a SWAIGFunction object or a raw dict
                # (register_swaig_function / DataMap); read description from both.
                desc = (fn.get("description", "") if isinstance(fn, dict)
                        else getattr(fn, "description", "")) or ""
                src = ""
                handler = getattr(fn, "handler", None)
                if callable(handler):
                    # Agents are instrumented (handler wrapped) in showcase_setup
                    # before we get here, so read source off the original
                    # function, not the generic wrapper, via _sw_orig.
                    handler = getattr(handler, "_sw_orig", handler)
                    try:
                        src = textwrap.dedent(inspect.getsource(handler))
                    except (OSError, TypeError):
                        src = ""
                    if len(src) > 2000:
                        src = src[:2000].rstrip() + "\n# ..."
                tools.append({"name": name, "description": desc.strip(),
                              "source": src})
            entry["tools"] = tools
            entry["tool_count"] = len(tools)
        except Exception:  # SDK internals moved; keep the static count, no list
            entry["tools"] = []
            entry.setdefault("tool_count", 0)
        server.register(agent, entry["route"])
        agents.append((entry, agent))

    server.app.state.agents = {entry["key"]: agent for entry, agent in agents}

    from experiences.workshop_staging import STAGING_AGENTS
    from experiences.workshop_steps import (WORKSHOP_AGENTS,
                                            WORKSHOP_CHANNEL_AGENTS)

    from experiences.workshop_staging import KNOWLEDGE_SLUGS, knowledge

    workshop_agents = {}
    staging_slugs = {slug for slug, _ in STAGING_AGENTS}
    staging_unavailable: list[str] = []
    # The four selectable versions, plus Complete Sigmond's per-channel
    # variants. Both are mounted the same way; they are separate lists only so
    # that VALID_ROUTES and the workshop UI keep seeing four versions.
    # The staging workshop's guide versions (/staging) mount the same way, so
    # its page reuses provisioning, browser calls and the post-prompt viewer.
    for slug, agent_cls in (list(WORKSHOP_AGENTS) + list(WORKSHOP_CHANNEL_AGENTS)
                            + list(STAGING_AGENTS)):
        route = f"/agents/workshop/{slug}"
        if slug in staging_slugs:
            # Staging must never stop the app booting: Sigmond's search
            # server may be down or unset. Log the exception type only, the
            # message and URL can carry credentials.
            if slug in KNOWLEDGE_SLUGS and not knowledge.configured(settings):
                log.warning("staging agent %s skipped: search not configured", slug)
                staging_unavailable.append(slug)
                continue
            try:
                agent = agent_cls(route=route)
            except Exception as exc:
                log.warning("staging agent %s skipped: %s", slug,
                            type(exc).__name__)
                staging_unavailable.append(slug)
                # Frames only: the exception message can carry the URL.
                log.debug("staging agent %s failed at:\n%s", slug,
                          "".join(traceback.format_tb(exc.__traceback__)))
                continue
        else:
            agent = agent_cls(route=route)
        pp_url = _postprompt_url(settings)
        if pp_url:
            agent.set_post_prompt_url(pp_url)
        server.register(agent, route)
        workshop_agents[slug] = agent
    server.app.state.workshop_agents = workshop_agents
    server.app.state.staging_unavailable = staging_unavailable

    return server
