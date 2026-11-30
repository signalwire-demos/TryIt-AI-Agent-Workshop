"""Gateways for the claim intake, one per project.

A ChatGateway holds one project's chat credentials, so the gateway is chosen
per request: the visitor's connected space when the session has one, else the
house space. Each project_id gets a ChatGateway + HandoffRouter +
AIChatClient, created lazily and cached in this process (Reserved VM, single
process: the same scope as HandoffRouter's nonce table).

Handles are signed per project so one never verifies under another space.
"""
import asyncio
import hashlib
import hmac
import threading
from datetime import timedelta
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import FastAPI
from signalwire.ai_chat import AIChatClient, ChatGateway, GatewayRejection, HandoffRouter

from experiences.insurance_claims import legs as legs_mod
from experiences.insurance_claims.catalog import REGISTRY_KEY
from experiences.insurance_claims.claim import ClaimStore
from ratelimit import SlidingWindow
from swx import provision

MAX_ENTRIES = 256  # one per connected project; least recently used goes first
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


@dataclass
class Entry:
    project_id: str
    token_hash: str
    client: AIChatClient
    gateway: ChatGateway
    handoff: HandoffRouter
    app: FastAPI  # the SDK's routers: POST / (gateway), /escalate, /handoff, /say


class Hub:
    def __init__(self) -> None:
        self.settings = None
        self.legs = legs_mod.Legs()
        self.claims = ClaimStore()
        # (project_id, token hash) -> Entry. Two sessions on one project
        # with different tokens get separate entries (separate clients), but
        # share one nonce table per project_id, so a nonce registered
        # through either is redeemable through the other.
        self._entries: OrderedDict[tuple, Entry] = OrderedDict()
        self._registries: dict[tuple, dict] = {}
        self._loop = None
        self.limits: dict[str, SlidingWindow] = {}
        self._lock = threading.Lock()

    def configure(self, settings) -> None:
        """Bind to an app's settings and start empty (one call per create_server)."""
        with self._lock:
            self.settings = settings
            self.legs = legs_mod.Legs()
            self.claims = ClaimStore()
            self._entries.clear()
            self._registries.clear()
            minute = timedelta(minutes=1)
            self.limits = {
                "new_ip": SlidingWindow(settings.insurance_new_conv_per_ip_per_min, minute),
                "new_global": SlidingWindow(settings.insurance_new_conv_global_per_min, minute),
                "turns_ip": SlidingWindow(settings.insurance_turns_per_ip_per_min, minute),
            }

    # -- policy ----------------------------------------------------------

    def available(self) -> bool:
        return bool(self.settings and self.settings.insurance_master)

    def key(self) -> str:
        return self.settings.insurance_key

    def allowed_origins(self, fallback_base: str = "") -> set[str]:
        """Only the app's own origin: everything is same-origin."""
        own = origin_of(self.settings.app_url) or origin_of(fallback_base)
        return {own} if own else set()

    def origin_ok(self, origin: str | None, fallback_base: str = "") -> bool:
        """Same rule as ChatGateway.check_origin: none or localhost, or the app's own."""
        if origin is None:
            return True
        host = urlsplit(origin).hostname or ""
        if host in _LOCAL_HOSTS or host.endswith(".localhost"):
            return True
        return origin.rstrip("/") in self.allowed_origins(fallback_base)

    # -- entries ---------------------------------------------------------

    def _handle_secret(self, project_id: str) -> bytes:
        return hmac.new(self.settings.insurance_master,
                        f"{REGISTRY_KEY}:{project_id}".encode(), hashlib.sha256).digest()

    def entry(self, creds: dict, fallback_base: str = "") -> Entry:
        """The entry for these creds. RuntimeError when the intake
        cannot run (no secret, no public APP_URL): callers answer 503."""
        s = self.settings
        if not self.available():
            raise RuntimeError("claim intake has no signing secret")
        pair = creds["project_id"]
        key = (pair, token_hash(creds["token"]))
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        evicted = []
        with self._lock:
            found = self._entries.get(key)
            if found:
                self._entries.move_to_end(key)
                return found
            client = AIChatClient(project=creds["project_id"], token=creds["token"],
                                  url=f"https://{creds['space']}/api/ai/chat")
            gateway = ChatGateway(
                config_url=provision.authed_url(s, f"/agents/{REGISTRY_KEY}"),
                key=self.key(),
                secret=self._handle_secret(creds["project_id"]),
                allowed_origins=sorted(self.allowed_origins(fallback_base)),
                client=client,
                conversation_timeout=1800,
                # The per-IP and global limits in the dispatcher are what
                # visitors hit; this is only the last line behind them.
                max_new_conversations=s.insurance_new_conv_global_per_min,
                max_turns=100,
            )
            rest_cache: list = []

            def rest_for():
                if not rest_cache:
                    rest_cache.append(provision.client_for(creds))
                return rest_cache[0]

            handoff = HandoffRouter(
                gateway=gateway,
                capture_leg=legs_mod.make_capture_leg(client, self.legs),
                end_call=legs_mod.make_end_call(rest_for),
                send_message=legs_mod.make_send_message(rest_for),
                nonce_ttl=900,             # covers the 300s call cap with room to spare
                max_messages_per_call=50,  # typed messages into one call
                capture_timeout=30,        # the post-prompt transcript usually lands in a few seconds
                registry=self._registries.setdefault(pair, {}),
            )
            app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
            app.include_router(gateway.router())
            app.include_router(handoff.router())
            found = Entry(creds["project_id"], key[1], client, gateway, handoff, app)
            self._entries[key] = found
            while len(self._entries) > MAX_ENTRIES:
                old_key, old = self._entries.popitem(last=False)
                evicted.append(old)
                if not any(k[0] == old_key[0] for k in self._entries) \
                        and not self._registries.get(old_key[0]):
                    self._registries.pop(old_key[0], None)
        for old in evicted:
            self._close(old.client)
        return found

    def _close(self, client: AIChatClient) -> None:
        """Close an evicted client's HTTP session on the event loop, never blocking."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        coro = client.close()
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except Exception:
            coro.close()

    def for_voice(self, project_id: str | None, handle: str):
        """(entry, conversation_id) for a voice leg's handle, or None.

        The call's own project_id (from SignalWire's request, never the
        browser) names the gateway. Without one, any cached gateway whose
        signature accepts the handle will do.
        """
        house = self.settings.house_creds if self.settings else None
        with self._lock:
            candidates = [e for e in self._entries.values()
                          if (not project_id or e.project_id == project_id)]
        if house:  # the house entry first, then any other entry for the pair
            candidates.sort(key=lambda e: e.token_hash != token_hash(house["token"]))
        if not candidates and project_id and self.settings:
            if house and house["project_id"] == project_id:
                try:  # a restart emptied the cache; a house call can rebuild its entry
                    candidates = [self.entry(house)]
                except RuntimeError:
                    candidates = []
        for e in candidates:
            try:
                return e, e.gateway.read_handle(handle)
            except GatewayRejection:
                continue
        return None


hub = Hub()
