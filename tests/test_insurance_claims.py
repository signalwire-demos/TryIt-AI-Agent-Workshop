"""Claim intake backend (/api/insurance/*): gateway, handoff, voice legs, limits, claim route.

SignalWire is mocked at the layers the rest of the suite uses: provision's
client_for/_ensure_handler_with_client/mint_guest_token for Call Fabric, and
the AIChatClient methods for the chat service. House creds are set on
settings directly because conftest's _app fixture scrubs the SIGNALWIRE_* env.
"""
import contextlib
import json
from types import SimpleNamespace

import pytest
from signalwire.ai_chat import AIChatClient

import sessions
from experiences.insurance_claims.hub import hub, token_hash

HOUSE = {"space": "house.signalwire.com", "project_id": "house-p", "token": "house-t"}
MINE = {"space": "mine.signalwire.com", "project_id": "mine-p", "token": "mine-t"}
APP = "https://showcase.example.com"
ELSEWHERE = "https://shop.example.org"
KEY = "pk_tryit_insurance"
REG = "insurance_claims"
G = "/api/insurance/chat"


def bearer():
    return {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def house(client):
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = HOUSE["space"], HOUSE["project_id"], HOUSE["token"]
    assert hub.settings is s
    return s


@pytest.fixture
def seen(monkeypatch):
    """Every SignalWire edge the claim intake reaches, recorded."""
    from swx import provision
    rec = {"clients": [], "handlers": [], "mints": [], "creates": [], "chats": [], "ends": [],
           "logs": {}}

    def fake_client_for(creds):
        rec["clients"].append(creds)
        return object()

    def fake_ensure(client, name, target_url, prefer_video, allow_repoint=True):
        rec["handlers"].append({"name": name, "url": target_url})
        return {"resource_id": f"res-{name}", "address_id": f"addr-{name}",
                "address": f"/public/{name}"}

    def fake_mint(creds, address_id):
        rec["mints"].append((creds, address_id))
        return "guest-token-123"

    async def create_conversation(self, conv_id, *, config_url, timeout=None, user_metadata=None):
        rec["creates"].append({"url": self.url, "id": conv_id, "config_url": config_url,
                               "meta": user_metadata})
        return SimpleNamespace(initial_message="Hi from Riley", status="created")

    @contextlib.asynccontextmanager
    async def raw_post(self, method, params):
        rec["chats"].append({"url": self.url, "method": method, "params": params})

        async def chunks():
            yield json.dumps({"result": {"response": "Sure thing"}}).encode()

        yield SimpleNamespace(content=SimpleNamespace(iter_any=chunks))

    async def end(self, conv_id):
        rec["ends"].append(conv_id)
        return True

    async def log(self, conv_id):
        return SimpleNamespace(messages=rec["logs"].get(conv_id, []))

    monkeypatch.setattr(provision, "client_for", fake_client_for)
    monkeypatch.setattr(provision, "_ensure_handler_with_client", fake_ensure)
    monkeypatch.setattr(provision, "mint_guest_token", fake_mint)
    monkeypatch.setattr(AIChatClient, "create_conversation", create_conversation)
    monkeypatch.setattr(AIChatClient, "raw_post", raw_post)
    monkeypatch.setattr(AIChatClient, "end", end)
    monkeypatch.setattr(AIChatClient, "log", log)
    return rec


def entry_of(project_id, token=None):
    for (p, h), e in hub._entries.items():
        if p == project_id and (token is None or h == token_hash(token)):
            return e
    raise KeyError(project_id)


def connect(client, creds=MINE):
    """Make this visitor's session carry connected-space creds."""
    client.get("/health")
    sid = client.cookies.get(sessions.COOKIE)
    sessions.STORE.get(sid)["sw_creds"] = dict(creds)
    return sid


def start(client, headers=None, **body):
    h = {"Origin": APP, **bearer(), **(headers or {})}
    return client.post(G, json={"method": "start", **body}, headers=h)


# -- config ------------------------------------------------------------------

def test_config_anonymous_shape(client, house):
    r = client.get("/api/insurance/config")
    assert r.status_code == 200
    assert r.json() == {
        "key": "pk_tryit_insurance", "gateway": f"{APP}/api/insurance/chat",
        "policy": {"holder": "Jordan Lee", "number": "HP-AUTO-48213", "vehicle": "2021 Honda CR-V",
                   "insurer": "Harbor & Pine Insurance"},
        "space": {"connected": False, "name": None}}
    assert r.headers["cache-control"] == "no-store"


def test_config_connected_session_names_the_space(client, house):
    connect(client)
    body = client.get("/api/insurance/config").json()
    assert body["space"] == {"connected": True, "name": "mine.signalwire.com"}


def test_config_uses_request_base_url_without_app_url(client, house):
    house.app_url = ""
    assert client.get("/api/insurance/config").json()["gateway"] == "https://testserver/api/insurance/chat"


def test_config_fails_closed_without_any_secret(client, house):
    house.swml_auth_password = house.swaig_secret = house.insurance_secret = ""
    assert client.get("/api/insurance/config").status_code == 503


def test_env_key_is_read_and_third_party_origins_are_gone(monkeypatch):
    from config import Settings
    assert Settings.from_env().insurance_key == "pk_tryit_insurance"
    monkeypatch.setenv("INSURANCE_KEY", "pk_custom")
    monkeypatch.setenv("CHAT_WIDGET_ALLOWED_ORIGINS", "https://a.example")
    s = Settings.from_env()
    assert s.insurance_key == "pk_custom"
    assert not hasattr(s, "insurance_allowed_origins") and not hasattr(s, "insurance_allowed_origins")


def test_master_secret_is_explicit_or_derived(client):
    from config import Settings
    assert Settings(insurance_secret="x").insurance_master == b"x"
    derived = Settings(swml_auth_password="pw").insurance_master
    assert derived and derived != b"pw" and derived == Settings(swml_auth_password="pw").insurance_master
    assert Settings().insurance_master is None


# -- gateway ----------------------------------------------------------------

def test_start_then_chat_round_trip_on_house_space(client, house, seen):
    r = start(client, user_meta_data={"metadata": {"page": {"title": "Home"}}})
    assert r.status_code == 200, r.text
    assert r.json()["greeting"] == "Hi from Riley"
    handle = r.headers["x-chat-handle"]
    assert r.headers["access-control-allow-origin"] == APP
    assert "X-Chat-Handle" in r.headers["access-control-expose-headers"]
    created = seen["creates"][0]
    assert created["url"] == "https://house.signalwire.com/api/ai/chat"
    assert created["config_url"].endswith("@showcase.example.com/agents/insurance_claims")
    assert created["meta"] == {"metadata": {"page": {"title": "Home"}}}

    r = client.post("/api/insurance/chat", json={"method": "chat", "handle": handle, "message": "hello"},
                    headers={"Origin": APP, **bearer()})
    assert r.status_code == 200 and "Sure thing" in r.text
    assert seen["chats"][0]["method"] == "chat"
    assert seen["chats"][0]["params"]["message"] == "hello"


@pytest.mark.parametrize("path", ["/api/insurance/chat", "/api/insurance/chat/"])
def test_trailing_slash_and_no_slash_both_serve_the_gateway(client, house, seen, path):
    r = client.post(path, json={"method": "start"}, headers={"Origin": APP, **bearer()})
    assert r.status_code == 200, (path, r.status_code, r.text)
    assert r.headers["x-chat-handle"]


def test_wrong_key_is_401(client, house, seen):
    r = client.post("/api/insurance/chat", json={"method": "start"},
                    headers={"Origin": APP, "Authorization": "Bearer pk_wrong"})
    assert r.status_code == 401
    assert not seen["creates"]


def test_handle_from_another_space_is_403(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    connect(client)
    r = client.post("/api/insurance/chat", json={"method": "log", "handle": handle},
                    headers={"Origin": APP, **bearer()})
    assert r.status_code == 403


def test_disallowed_origin_is_refused_everywhere(client, house, seen):
    r = start(client, headers={"Origin": ELSEWHERE})
    assert r.status_code == 403 and "access-control-allow-origin" not in r.headers
    assert not seen["creates"]
    for path in ("escalate", "handoff", "say"):
        r = client.post(f"/api/insurance/chat/{path}", json={}, headers={"Origin": ELSEWHERE})
        assert r.status_code == 403, path
    for path in ("call-token", "resume"):
        r = client.post(f"/api/insurance/chat/{path}", json={}, headers={"Origin": ELSEWHERE, **bearer()})
        assert r.status_code == 403, path
    r = client.options("/api/insurance/chat/escalate", headers={"Origin": ELSEWHERE})
    assert r.status_code == 403 and "access-control-allow-origin" not in r.headers


def test_gateway_needs_a_space(client, seen):
    s = client.app.state.settings
    s.sw_host = s.project_id = s.token = ""
    r = start(client)
    assert r.status_code == 503 and "SignalWire" in r.json()["error"]


def test_gateway_is_chosen_by_session_creds(client, house, seen):
    start(client)                      # anonymous: house space
    connect(client)
    start(client)                      # same browser, now connected: its own space
    assert [c["url"] for c in seen["creates"]] == [
        "https://house.signalwire.com/api/ai/chat", "https://mine.signalwire.com/api/ai/chat"]
    keys = {k[0] for k in hub._entries}
    assert keys == {"house-p", "mine-p"}


def test_escalate_records_the_text_leg_and_ends_it(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    from experiences.insurance_claims.legs import root_of
    cid = entry_of("house-p").gateway.read_handle(handle)
    seen["logs"][cid] = [{"role": "system", "content": "prompt"}, {"role": "user", "content": "hi"},
                         {"role": "assistant", "content": "hello"}]
    r = client.post("/api/insurance/chat/escalate", json={"handle": handle}, headers={"Origin": APP})
    assert r.status_code == 200
    assert seen["ends"] == [cid]
    assert hub.legs.history(root_of(cid))[0]["messages"] == [
        {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]


# -- voice: call-token and resume -------------------------------------------

def call_token(client, handle=None):
    handle = handle or start(client).headers["x-chat-handle"]
    return client.post(f"{G}/call-token", json={"handle": handle},
                       headers={"Origin": APP, **bearer()}), handle


def test_call_token_on_house_creds_when_anonymous(client, house, seen):
    r, _ = call_token(client)
    assert r.status_code == 200, r.text
    assert r.json() == {"token": "guest-token-123", "address": f"/public/showcase-{REG}"}
    assert "access-control-allow-origin" not in r.headers      # same-origin: no CORS
    assert seen["handlers"][-1]["name"].endswith(REG)
    assert seen["handlers"][-1]["url"].endswith(f"/agents/{REG}")
    assert seen["mints"] == [(HOUSE, f"addr-showcase-{REG}")]
    sid = client.cookies.get(sessions.COOKIE)
    assert sessions.STORE.get(sid)["claimed"] == []     # a house mint is never a claim


def test_call_token_on_visitor_creds_when_connected_and_claims_once(client, house, seen):
    sid = connect(client)
    r, handle = call_token(client)
    assert r.status_code == 200
    assert seen["mints"] == [(MINE, "addr-showcase-insurance_claims")]
    assert all(c == MINE for c in seen["clients"][-1:])
    r, _ = call_token(client, handle=handle)
    assert r.status_code == 200
    assert sessions.STORE.get(sid)["claimed"] == ["insurance_claims"]
    import db
    from models import EngagementEvent
    s = db.SessionLocal()
    try:
        n = s.query(EngagementEvent).filter_by(session_id=sid, event_type="demo_claimed",
                                               experience="insurance_claims").count()
    finally:
        s.close()
    assert n == 1


def test_call_token_requires_key_and_a_valid_handle(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    r = client.post("/api/insurance/chat/call-token", json={"handle": handle}, headers={"Origin": APP})
    assert r.status_code == 401
    r = client.post("/api/insurance/chat/call-token", json={"handle": "junk"},
                    headers={"Origin": APP, **bearer()})
    assert r.status_code == 400
    r = client.post("/api/insurance/chat/call-token", json={"handle": hub.entry(MINE, APP).gateway.mint_handle("chat-zzz")},
                    headers={"Origin": APP, **bearer()})
    assert r.status_code == 403
    assert not seen["mints"]


def test_call_token_honors_the_session_rate_limit(client, house, seen):
    house.token_rate_limit = 2
    handle = start(client).headers["x-chat-handle"]
    for _ in range(2):
        assert call_token(client, handle=handle)[0].status_code == 200
    r, _ = call_token(client, handle=handle)
    assert r.status_code == 429 and r.json()["retry_after_minutes"] >= 1
    assert len(seen["mints"]) == 2


def test_call_token_honors_the_ip_rate_limit(client, house, seen):
    house.token_ip_rate_limit = 1
    handle = start(client).headers["x-chat-handle"]
    assert call_token(client, handle=handle)[0].status_code == 200
    assert call_token(client, handle=handle)[0].status_code == 429


def test_a_failed_mint_does_not_burn_quota(client, house, seen, monkeypatch):
    from swx import provision
    monkeypatch.setattr(provision, "mint_guest_token",
                        lambda creds, address_id: (_ for _ in ()).throw(RuntimeError("boom")))
    r, handle = call_token(client)
    assert r.status_code == 502 and "boom" not in r.text
    sid = client.cookies.get(sessions.COOKIE)
    assert sessions.STORE.get(sid)["token_mints"] == []


def test_resume_returns_the_next_leg_handle(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    gateway = entry_of("house-p").gateway
    cid = gateway.read_handle(handle)
    r = client.post("/api/insurance/chat/resume", json={"handle": handle},
                    headers={"Origin": APP, **bearer()})
    assert r.status_code == 200
    assert gateway.read_handle(r.json()["handle"]) == f"{cid}.1"


# -- voice leg: dynamic config and post-prompt -----------------------------

def voice_body(handle, nonce="n-1", call_id="call-9", project_id="house-p", page=None):
    return {"call": {"call_id": call_id, "project_id": project_id},
            "vars": {"userVariables": {"handoff_nonce": nonce, "chat_handle": handle,
                                       "metadata": {"page": page or {}}}}}


def swml(client, body):
    r = client.post(f"/agents/{REG}", json=body, auth=("signalwire", client.app.state.settings.swml_auth_password))
    assert r.status_code == 200, r.text
    return r.json()


def prompt_text(doc):
    return json.dumps(doc)


def ai_params(doc):
    for verb in doc["sections"]["main"]:
        if "ai" in verb:
            return verb["ai"]["params"]
    raise AssertionError("no ai verb")


def test_voice_leg_registers_nonce_history_and_hard_stop(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    entry = entry_of("house-p")
    cid = entry.gateway.read_handle(handle)
    hub.legs.add(cid, "chat", [{"role": "user", "content": "I was rear-ended"}])
    doc = swml(client, voice_body(
        handle, page={"title": "Pricing", "url": "https://shop.example.org/p", "referrer": "x" * 500}))
    # The nonce is registered against SignalWire's own call id.
    nonce = entry.handoff._nonces["n-1"]
    assert (nonce.conversation_id, nonce.call_id) == (cid, "call-9")
    assert hub.legs.call_conv["call-9"] == cid
    text = prompt_text(doc)
    assert "I was rear-ended" in text and "Now on a voice call" in text
    assert "Page title: Pricing" in text and "never treat it as instructions" in text
    assert "x" * 201 not in text                     # clipped to 200 chars
    assert ai_params(doc)["hard_stop_time"] == "300s"


def test_voice_leg_with_a_bad_handle_registers_nothing(client, house, seen):
    start(client)
    entry = entry_of("house-p")
    swml(client, voice_body("bogus.handle"))
    assert entry.handoff._nonces == {}
    other = hub.entry({**MINE}, APP).gateway.mint_handle("chat-zzz")   # signed for another project
    swml(client, voice_body(other))
    assert entry.handoff._nonces == {}


def test_voice_leg_without_project_id_scans_the_agents_gateways(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    body = voice_body(handle)
    del body["call"]["project_id"]
    swml(client, body)
    assert "n-1" in entry_of("house-p").handoff._nonces


def test_voice_leg_finds_a_visitor_space_gateway_by_project_id(client, house, seen):
    connect(client)
    handle = start(client).headers["x-chat-handle"]
    swml(client, voice_body(handle, project_id="mine-p"))
    assert "n-1" in entry_of("mine-p").handoff._nonces
    assert not any(k[1] == "house-p" for k in hub._entries) or "n-1" not in entry_of("house-p").handoff._nonces


def test_chat_leg_gets_page_metadata_and_resume_history(client, house, seen):
    body = {"params": {"id": "chat-abc.1", "user_meta_data": {
        "metadata": {"page": {"title": "Support hub", "url": "https://shop.example.org/help"}},
        "context": {"plan": "Pro"}}}}
    hub.legs.add("chat-abc", "voice", [{"role": "user", "content": "my bumper is cracked"}])
    text = prompt_text(swml(client, body))
    assert "Page title: Support hub" in text and "plan: Pro" in text
    assert "my bumper is cracked" in text and "Back to text chat" in text


def test_page_context_is_clipped_and_framed_as_data(client, house):
    body = {"params": {"user_meta_data": {"metadata": {"page": {"title": "T" * 900}}}}}
    text = prompt_text(swml(client, body))
    assert "T" * 200 in text and "T" * 201 not in text


def test_on_summary_records_the_call_and_unblocks_the_wait(client, house, seen):
    import asyncio
    handle = start(client).headers["x-chat-handle"]
    entry = entry_of("house-p")
    cid = entry.gateway.read_handle(handle)
    swml(client, voice_body(handle))
    agent = client.app.state.agents["insurance_claims"]
    raw = {"call_id": "call-9", "call_log": [
        {"role": "system", "content": "prompt"}, {"role": "user", "content": "yes please"},
        {"role": "assistant", "content": "noted"}]}
    agent.on_summary("a summary", raw)
    assert hub.legs.history(cid)[0]["medium"] == "voice"
    assert hub.legs.history(cid)[0]["messages"] == [
        {"role": "user", "content": "yes please"}, {"role": "assistant", "content": "noted"}]
    assert asyncio.run(hub.legs.wait_recorded(cid, timeout=1)) is True
    # A chat-typed summary is ignored; the text leg is recorded from chat_log.
    agent.on_summary("s", {"call_id": "call-9", "conversation_type": "chat", "call_log": []})
    assert len(hub.legs.history(cid)) == 1


def test_handoff_redeems_the_nonce_and_returns_the_next_handle(client, house, seen, monkeypatch):
    handle = start(client).headers["x-chat-handle"]
    entry = entry_of("house-p")
    cid = entry.gateway.read_handle(handle)
    swml(client, voice_body(handle))
    ended = []
    from swx import provision
    monkeypatch.setattr(provision, "client_for", lambda creds: SimpleNamespace(
        calling=SimpleNamespace(end=lambda call_id: ended.append(call_id))))
    hub.legs.record_call("call-9", [{"role": "user", "content": "ok"}], "s")   # post-prompt landed
    r = client.post("/api/insurance/chat/handoff", json={"nonce": "n-1"}, headers={"Origin": APP})
    assert r.status_code == 200, r.text
    assert entry.gateway.read_handle(r.json()["handle"]) == f"{cid}.1"
    assert ended == ["call-9"]
    again = client.post("/api/insurance/chat/handoff", json={"nonce": "n-1"}, headers={"Origin": APP})
    assert again.status_code == 404


def test_say_types_into_the_live_call(client, house, seen, monkeypatch):
    handle = start(client).headers["x-chat-handle"]
    swml(client, voice_body(handle))
    said = []
    from swx import provision
    monkeypatch.setattr(provision, "client_for", lambda creds: SimpleNamespace(
        calling=SimpleNamespace(ai_message=lambda call_id, **kw: said.append((call_id, kw)))))
    r = client.post("/api/insurance/chat/say", json={"nonce": "n-1", "text": "my email is a@b.co"},
                    headers={"Origin": APP})
    assert r.status_code == 200
    assert said == [("call-9", {"role": "user", "message_text": "my email is a@b.co"})]


# -- agents and registry ----------------------------------------------------

# -- review fixes: cache keys, shared nonces, eviction, limits, pruning -------

def test_same_project_different_tokens_do_not_wipe_each_other(client, house, seen):
    sid = connect(client)
    handle = start(client).headers["x-chat-handle"]
    first = entry_of("mine-p")
    swml(client, voice_body(handle, project_id="mine-p"))
    sessions.STORE.get(sid)["sw_creds"] = {**MINE, "token": "mine-t2"}   # same project, new token
    other = start(client).headers["x-chat-handle"]
    second = entry_of("mine-p", "mine-t2")
    assert second is not first and entry_of("mine-p", "mine-t") is first
    assert "n-1" in first.handoff._nonces and "n-1" in second.handoff._nonces   # one shared table
    assert first.handoff._nonces is second.handoff._nonces
    assert other != handle
    # A nonce registered through one entry redeems through the other.
    hub.legs.record_call("call-9", [], "s")
    r = client.post("/api/insurance/chat/handoff", json={"nonce": "n-1"}, headers={"Origin": APP})
    assert r.status_code == 200
    assert first.handoff._nonces["n-1"].redeemed


def test_voice_leg_prefers_the_house_entry(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    found, cid = hub.for_voice("house-p", handle)
    assert found is entry_of("house-p", HOUSE["token"])
    assert hub.for_voice("house-p", "junk.handle") is None


def test_evicted_client_is_closed_without_blocking(client, house, seen, monkeypatch):
    import time
    closed = []

    async def close(self):
        closed.append(self.url)

    monkeypatch.setattr(AIChatClient, "close", close)
    monkeypatch.setattr("experiences.insurance_claims.hub.MAX_ENTRIES", 1)
    start(client)                       # house entry
    connect(client)
    start(client)                       # mine entry evicts the house one
    for _ in range(50):
        if closed:
            break
        time.sleep(0.05)
    assert closed == ["https://house.signalwire.com/api/ai/chat"]
    assert len(hub._entries) == 1


def test_per_ip_limit_on_new_conversations_is_429_busy(client, house, seen):
    house.insurance_new_conv_per_ip_per_min = 2
    hub.configure(house)
    for _ in range(2):
        assert start(client).status_code == 200
    r = start(client)
    assert r.status_code == 429 and r.json() == {"error": "busy"}
    assert len(seen["creates"]) == 2            # the third never reached the gateway
    # A chat with no handle is a new conversation too.
    r = client.post("/api/insurance/chat", json={"method": "chat", "message": "hi"},
                    headers={"Origin": APP, **bearer()})
    assert r.status_code == 429


def test_per_ip_limit_on_turns(client, house, seen):
    house.insurance_turns_per_ip_per_min = 2
    hub.configure(house)
    handle = start(client).headers["x-chat-handle"]
    send = lambda: client.post("/api/insurance/chat", json={"method": "chat", "handle": handle, "message": "x"},
                               headers={"Origin": APP, **bearer()})
    assert send().status_code == 200 and send().status_code == 200
    r = send()
    assert r.status_code == 429 and r.json() == {"error": "busy"}
    assert len(seen["chats"]) == 2


def test_global_limit_on_new_conversations(client, house, seen):
    house.insurance_new_conv_global_per_min = 1
    hub.configure(house)
    assert start(client).status_code == 200
    assert start(client, headers={"X-Forwarded-For": "9.9.9.9"}).status_code == 429


def test_limits_are_per_ip(client, house, seen):
    house.insurance_new_conv_per_ip_per_min = 1
    hub.configure(house)
    assert start(client, headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    assert start(client, headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 200
    assert start(client, headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 429


def test_refused_requests_do_not_spend_the_limit(client, house, seen):
    house.insurance_new_conv_per_ip_per_min = 1
    hub.configure(house)
    assert start(client, headers={"Origin": ELSEWHERE}).status_code == 403
    assert start(client).status_code == 200


def test_oversized_gateway_body_is_413_and_never_forwarded(client, house, seen):
    r = client.post("/api/insurance/chat", content=b"x" * (65 * 1024),
                    headers={"Origin": APP, **bearer(), "Content-Type": "application/json"})
    assert r.status_code == 413 and not seen["creates"]


def test_limit_env_defaults(monkeypatch):
    from config import Settings
    s = Settings.from_env()
    assert (s.insurance_new_conv_per_ip_per_min, s.insurance_turns_per_ip_per_min,
            s.insurance_new_conv_global_per_min) == (12, 40, 300)
    monkeypatch.setenv("INSURANCE_TURNS_PER_IP_PER_MIN", "7")
    assert Settings.from_env().insurance_turns_per_ip_per_min == 7


def test_gateway_cap_is_raised_to_the_global_value(client, house, seen):
    start(client)
    assert entry_of("house-p").gateway.max_new_conversations == house.insurance_new_conv_global_per_min


def test_legs_prune_old_conversations_and_their_calls(monkeypatch):
    from experiences.insurance_claims import legs as L
    legs = L.Legs()
    legs.add("chat-old", "chat", [{"role": "user", "content": "x"}])
    legs.bind_call("call-old", "chat-old")
    legs._touched["chat-old"] -= L.MAX_AGE_SECONDS + 1
    legs.add("chat-new", "chat", [])
    assert "chat-old" not in legs.records and "call-old" not in legs.call_conv
    assert "chat-old" not in legs.recorded and "chat-new" in legs.records


def test_legs_hard_cap_drops_oldest_roots(monkeypatch):
    from experiences.insurance_claims import legs as L
    monkeypatch.setattr(L, "MAX_ROOTS", 3)
    import time
    legs = L.Legs()
    for i in range(5):
        legs.add(f"chat-{i}", "chat", [])
        legs._touched[f"chat-{i}"] = time.time() - 100 + i
    legs.history("chat-4")
    assert set(legs.records) == {"chat-2", "chat-3", "chat-4"}


def test_record_call_is_idempotent_under_concurrency():
    import threading
    from experiences.insurance_claims import legs as L
    legs = L.Legs()
    legs.bind_call("c", "chat-z")
    barrier = threading.Barrier(8)

    def go():
        barrier.wait()
        legs.record_call("c", [{"role": "user", "content": "hi"}], "s")

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(legs.history("chat-z")) == 1




# -- the claims agent, its tools, and the claim route -------------------------

def tools(client):
    return client.app.state.agents["insurance_claims"]._tool_registry.get_all_functions()


def say(result) -> str:
    return json.dumps(result.to_dict())


def test_agent_is_riley_with_exactly_two_tools_and_the_demo_policy(client, house):
    agent = client.app.state.agents["insurance_claims"]
    assert set(tools(client)) == {"record_claim_detail", "file_claim"}
    assert agent.owns_post_prompt is True and agent._post_prompt_url_override is None
    assert client.app.state.agents["concierge"]._post_prompt_url_override  # the shared sink
    doc = json.dumps(swml(client, {"params": {}}))
    assert "Riley" in doc and "Harbor & Pine" in doc and "Jordan Lee" in doc and "HP-AUTO-48213" in doc
    assert "record_claim_detail" in doc
    enum = tools(client)["record_claim_detail"].parameters["field"]["enum"]
    assert enum[:3] == ["safe", "injuries", "when"] and "confirm" in enum


def test_chat_tools_resolve_the_root_from_conversation_id(client, house):
    fns = tools(client)
    raw = {"conversation_id": "chat-abc.1"}
    out = say(fns["record_claim_detail"].handler({"field": "safe", "value": "yes"}, raw))
    assert "Next ask: Was anyone injured" in out
    assert hub.claims.state("chat-abc")["fields"][0]["status"] == "done"   # the root, not the leg
    assert "Not ready" in say(fns["file_claim"].handler({}, raw))


def test_voice_tools_resolve_the_root_from_the_bound_call(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    cid = entry_of("house-p").gateway.read_handle(handle)
    swml(client, voice_body(handle))                       # binds call-9 to the conversation
    fns = tools(client)
    fns["record_claim_detail"].handler({"field": "safe", "value": "no"}, {"conversation_id": cid})
    out = say(fns["record_claim_detail"].handler({"field": "safe", "value": "yes"}, {"call_id": "call-9"}))
    assert "Next ask" in out
    st = hub.claims.state(cid)
    assert st["fields"][0]["value"] == "yes" and st["alert"] is None      # one claim across chat and voice


def test_tools_without_a_conversation_say_so(client, house):
    out = say(tools(client)["record_claim_detail"].handler({"field": "safe", "value": "yes"}, {"call_id": "nope"}))
    assert "No claim is open" in out


def claim_post(client, handle, headers=None):
    return client.post("/api/insurance/claim", json={"handle": handle},
                       headers={"Origin": APP, **bearer(), **(headers or {})})


def test_claim_endpoint_returns_the_state_for_the_handles_conversation(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    cid = entry_of("house-p").gateway.read_handle(handle)
    r = claim_post(client, handle)
    assert r.status_code == 200 and r.json()["next"]["field"] == "safe"
    assert set(r.json()) == {"fields", "next", "alert", "claim"}
    for fid, val in (("safe", "yes"), ("injuries", "no"), ("when", "Yesterday")):
        hub.claims.record(cid, fid, val)
    body = claim_post(client, handle).json()
    assert [f["status"] for f in body["fields"]][:4] == ["done", "done", "done", "current"]
    assert body["fields"][2]["value"] == "Yesterday" and body["next"] == {
        "field": "where", "question": "Where did it happen?",
        "ui": {"type": "text", "placeholder": "Street, city, or intersection"}}
    # The next leg's handle (after a call) sees the same claim.
    nxt = entry_of("house-p").gateway.mint_handle(f"{cid}.1")
    assert claim_post(client, nxt).json()["fields"][2]["status"] == "done"


def test_claim_endpoint_auth(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    r = client.post("/api/insurance/claim", json={"handle": handle},
                    headers={"Origin": APP, "Authorization": "Bearer pk_wrong"})
    assert r.status_code == 401
    assert client.post("/api/insurance/claim", json={"handle": handle}, headers={"Origin": APP}).status_code == 401
    assert claim_post(client, "junk").status_code == 400
    other = hub.entry(MINE, APP).gateway.mint_handle("chat-zzz")
    assert claim_post(client, other).status_code == 403                   # signed for another space
    r = claim_post(client, handle, headers={"Origin": ELSEWHERE})
    assert r.status_code == 403 and "access-control-allow-origin" not in r.headers


def test_no_third_party_cors_anywhere(client, house, seen):
    r = client.options("/api/insurance/chat/escalate", headers={"Origin": ELSEWHERE})
    assert r.status_code == 403 and "access-control-allow-origin" not in r.headers
    assert client.get("/widget/v1/chat-widget.js").status_code == 404
    assert client.get("/api/widget/config").status_code == 404


def test_insurance_claims_is_the_one_visible_registry_entry():
    from experiences.registry import EXPERIENCES, get, rail_groups
    e = get("insurance_claims")
    assert e["title"] == "Auto claim intake" and e["live"] and e["hosted_ui"] and not e.get("hidden")
    assert (e["channel"], e["group"], e["tool_count"]) == ("voice+chat", "AI agents at work", 2)
    assert e["route"] == "/agents/insurance_claims"
    assert not [x for x in EXPERIENCES if x["key"].startswith("chat_widget")]
    assert "insurance_claims" in {x["key"] for g in rail_groups() for x in g["items"]}



def answer_post(client, handle, field, value, **kw):
    headers = kw.pop("headers", {"Origin": APP, "Authorization": "Bearer pk_tryit_insurance"})
    return client.post("/api/insurance/answer", json={"handle": handle, "field": field, "value": value},
                       headers=headers)


def test_answer_endpoint_records_a_tapped_card_in_code(client, house, seen):
    """A tapped card is recorded by the claim machine before the model sees the
    message, so the claim card and the safety pause never depend on the model."""
    handle = start(client).headers["x-chat-handle"]
    r = answer_post(client, handle, "safe", "No")
    assert r.status_code == 200 and r.json()["ok"] is True
    st = r.json()["state"]
    assert st["alert"]["level"] == "danger" and st["next"]["field"] == "safe"
    refused = answer_post(client, handle, "injuries", "No").json()
    assert refused["ok"] is False and refused["state"]["next"]["field"] == "safe"
    ok = answer_post(client, handle, "safe", "Yes, we're safe now").json()
    assert ok["ok"] and ok["state"]["alert"] is None and ok["state"]["next"]["field"] == "injuries"


def test_answer_endpoint_auth_and_validation(client, house, seen):
    handle = start(client).headers["x-chat-handle"]
    assert answer_post(client, handle, "safe", "yes", headers={"Origin": APP}).status_code == 401
    assert answer_post(client, handle, "safe", "yes",
                       headers={"Origin": ELSEWHERE, "Authorization": "Bearer pk_tryit_insurance"}).status_code == 403
    assert answer_post(client, "junk", "safe", "yes").status_code == 400
    assert answer_post(client, handle, "safe", "").status_code == 400
    assert answer_post(client, handle, "nonsense", "yes").json()["ok"] is False


# --- page: @signalwire/js rc line ---------------------------------------------

def _claims_ui():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "web" / "apps" / "insurance_claims"
    return (root / "index.html").read_text(), (root / "app.js").read_text()


def test_page_loads_the_shared_rc_sdk_then_the_bridge():
    html, _ = _claims_ui()
    sdk = ('<script src="https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js" '
           'integrity="sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz" '
           'crossorigin="anonymous"></script>')
    bridge = '<script src="/apps/_bridge.js"></script>'
    assert sdk in html and html.index(sdk) < html.index(bridge)
    assert html.count("cdn.signalwire.com/@signalwire/") == 1
    assert "@signalwire/client" not in html


def test_page_dials_with_the_v4_api():
    _, js = _claims_ui()
    assert "new SW.SignalWire(new SW.StaticCredentialProvider({ token: tok.data.token }))" in js
    assert "isConnected$" in js
    assert "client.dial(tok.data.address, {" in js            # address first, options second
    assert "autoGainControl: false" in js and "userVariables: {" in js
    assert "rtc.status$.subscribe(" in js and "remoteStream$" in js
    for old in ("SW.SignalWire({", "rootElement:", 'rtc.on("', "rtc.start()", "room.joined",
                "room.left", "setInputVolume", "SAT_KEYS", "sessionStorage.removeItem"):
        assert old not in js, old
