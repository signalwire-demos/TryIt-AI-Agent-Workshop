"""Dedicated inbound lines: pinned once, never silently repointed.

The bug these guard against is not "provisioning fails" — it is provisioning
succeeding against the WRONG host. The app is served on several domains, so the
URL an existing line points at routinely differs from the one the current
process would derive; the generic handler path treats that drift as a reason to
rewrite. For four live phone numbers that means whichever process booted last
quietly redirects them at itself.
"""
import pytest

import workshop_lines
from swx import provision


def _house(client):
    """Give the app a house space, so discovery has something to ask."""
    s = client.app.state.settings
    s.sw_host = "house.signalwire.com"
    s.project_id = "house-proj"
    s.token = "house-tok"
    return s


class _FakeWebhooks:
    def __init__(self, existing=None):
        self.existing = existing or {}   # name -> (id, url)
        self.created = []
        self.updated = []
        self._seq = 0

    def list(self):
        return {"data": [{"id": rid, "display_name": name,
                          "swml_webhook": {"primary_request_url": url}}
                         for name, (rid, url) in self.existing.items()]}

    def create(self, name, used_for, primary_request_url, primary_request_method):
        self._seq += 1
        rid = f"res-{self._seq}"
        self.existing[name] = (rid, primary_request_url)
        self.created.append((name, primary_request_url))
        return {"id": rid}

    def update(self, resource_id, name, used_for, primary_request_url,
               primary_request_method):
        self.existing[name] = (resource_id, primary_request_url)
        self.updated.append((name, primary_request_url))

    def list_addresses(self, resource_id):
        return {"data": [{"id": f"addr-{resource_id}",
                          "channels": {"audio": "/public/x", "video": "/public/xv"}}]}


class _FakeClient:
    def __init__(self, existing=None):
        self.fabric = type("F", (), {})()
        self.fabric.swml_webhooks = _FakeWebhooks(existing)


@pytest.fixture
def settings_stub():
    return type("S", (), {"app_url": "https://canonical.example",
                          "swml_auth_user": "u", "swml_auth_password": "p"})()


@pytest.fixture
def fake_client(monkeypatch):
    holder = {}

    def _install(existing=None):
        c = _FakeClient(existing)
        holder["client"] = c
        monkeypatch.setattr(provision, "client_for", lambda creds: c)
        return c

    return _install


CREDS = {"space": "house.signalwire.com", "project_id": "p", "token": "t"}


# --- naming: a line is never the browser-call handler --------------------

def test_line_resource_name_is_distinct_from_the_browser_call_handler():
    """Browser calls mint and repoint showcase-workshop-{slug}[-sid] freely; a
    dedicated line must not be the same resource or it inherits that churn."""
    assert provision.workshop_line_name("hello") == "showcase-workshop-hello-line"
    assert provision.workshop_line_name("hello") != provision.handler_name("workshop-hello")


def test_line_url_carries_no_session_id(settings_stub):
    """An inbound PSTN caller has no browser session to correlate to."""
    url = provision.workshop_line_url(settings_stub, "hello")
    assert "sid=" not in url
    assert url.endswith("/agents/workshop/hello")


def test_line_url_honours_an_explicit_canonical_origin(settings_stub):
    url = provision.workshop_line_url(settings_stub, "tool",
                                      app_url="https://other.example")
    assert url.startswith("https://u:p@other.example/")
    assert "canonical.example" not in url


def test_line_url_keeps_live_swml_auth_when_origin_is_overridden(settings_stub):
    """The override proxies settings rather than copying it, so a rotated
    password is picked up instead of a stale one being baked into the URL."""
    settings_stub.swml_auth_password = "rotated"
    url = provision.workshop_line_url(settings_stub, "tool",
                                      app_url="https://other.example")
    assert "u:rotated@" in url


# --- the pinning guarantee ----------------------------------------------

def test_existing_line_is_not_repointed_when_the_domain_differs(fake_client, settings_stub):
    """The multi-domain case: another host runs provisioning and must NOT
    steal the line."""
    c = fake_client({"showcase-workshop-hello-line":
                     ("res-live", "https://u:p@canonical.example/agents/workshop/hello")})
    out = provision.ensure_workshop_line(CREDS, "hello", settings_stub,
                                         app_url="https://preview.example")
    assert out["created"] is False
    assert out["repointed"] is False
    assert out["current_url"] == "https://u:p@canonical.example/agents/workshop/hello"
    assert c.fabric.swml_webhooks.updated == []
    assert c.fabric.swml_webhooks.created == []


def test_repoint_flag_rewrites_the_url(fake_client, settings_stub):
    c = fake_client({"showcase-workshop-hello-line":
                     ("res-live", "https://u:p@old.example/agents/workshop/hello")})
    out = provision.ensure_workshop_line(CREDS, "hello", settings_stub,
                                         app_url="https://new.example", repoint=True)
    assert out["repointed"] is True
    assert c.fabric.swml_webhooks.updated[0][1] == \
        "https://u:p@new.example/agents/workshop/hello"


def test_missing_line_is_created(fake_client, settings_stub):
    c = fake_client({})
    out = provision.ensure_workshop_line(CREDS, "skills", settings_stub,
                                         app_url="https://canonical.example")
    assert out["created"] is True
    assert c.fabric.swml_webhooks.created == [
        ("showcase-workshop-skills-line",
         "https://u:p@canonical.example/agents/workshop/skills")]


def test_line_never_prefers_video_even_for_complete(fake_client, settings_stub):
    """`complete` prefers video for its browser call; a PSTN line has no video
    leg, so the audio address is the right one."""
    fake_client({})
    out = provision.ensure_workshop_line(CREDS, "complete", settings_stub,
                                         app_url="https://canonical.example")
    assert out["address"] == "/public/x"


# --- persistence + read path --------------------------------------------

def test_stored_numbers_round_trip(client):
    workshop_lines.record("hello", "+15550001111", "res-1", "https://canonical.example")
    workshop_lines.record("tool", "+15550002222", "res-2", "https://canonical.example")
    assert workshop_lines.stored_numbers() == {"hello": "+15550001111",
                                               "tool": "+15550002222"}


def test_record_is_an_upsert_keyed_on_slug(client):
    workshop_lines.record("hello", "+15550001111", "res-1", "https://a.example")
    workshop_lines.record("hello", "+15559999999", "res-2", "https://b.example")
    assert workshop_lines.stored_numbers() == {"hello": "+15559999999"}
    rows = workshop_lines.stored_rows()
    assert len(rows) == 1 and rows[0]["app_url"] == "https://b.example"


def test_forget_drops_the_row(client):
    workshop_lines.record("hello", "+15550001111", "res-1", "https://a.example")
    assert workshop_lines.forget("hello") is True
    assert workshop_lines.forget("hello") is False
    assert workshop_lines.stored_numbers() == {}


def test_env_step_numbers_win_over_provisioned_rows(client):
    """Precedence mirrors app_secrets: an operator-set env var is absolute."""
    s = client.app.state.settings
    s.step_numbers = {"hello": "+15551110000"}
    workshop_lines.record("hello", "+15552220000", "res-1", "https://a.example")
    assert workshop_lines.effective_numbers(s) == {"hello": "+15551110000"}


def test_provisioned_rows_are_served_without_a_restart(client):
    """The endpoint reads the table per request; a boot-time cache would leave
    the cards number-less until someone restarted the app."""
    client.app.state.settings.step_numbers = {}
    workshop_lines.record("complete", "+15550004444", "res-9", "https://a.example")
    body = client.get("/api/workshop/numbers").json()
    assert body["numbers"] == {"complete": "+15550004444"}


def test_numbers_endpoint_stays_ungated_with_provisioned_lines(client):
    client.app.state.settings.step_numbers = {}
    workshop_lines.record("hello", "+15550001111", "res-1", "https://a.example")
    assert client.get("/api/workshop/numbers").status_code == 200


# --- bugs found while provisioning the real lines -------------------------

def test_origin_of_strips_the_swml_password():
    """The row records an origin, not a credentialed URL — the password lives
    in app_secrets and must not be duplicated into this table."""
    assert workshop_lines.origin_of(
        "https://signalwire:hunter2@host.example/agents/workshop/hello") \
        == "https://host.example"
    assert workshop_lines.origin_of("https://host.example:8443/x") \
        == "https://host.example:8443"
    assert workshop_lines.origin_of("") == ""


def test_row_records_where_the_line_actually_points(fake_client, settings_stub,
                                                    client, monkeypatch):
    """Running provisioning from a non-canonical host must not leave a row
    claiming the line points at that host. The line did not move; the row must
    not say it did."""
    fake_client({"showcase-workshop-hello-line":
                 ("res-live", "https://u:p@canonical.example/agents/workshop/hello")})
    monkeypatch.setattr(provision, "assign_number_to_resource",
                        lambda c, r, n: {"resource_id": r})
    workshop_lines.provision_line(CREDS, "hello", "+15550001111", settings_stub,
                                  app_url="https://preview.example")
    row = workshop_lines.stored_rows()[0]
    assert row["app_url"] == "https://canonical.example"


def test_row_records_the_new_origin_on_an_explicit_repoint(fake_client, settings_stub,
                                                           client, monkeypatch):
    fake_client({"showcase-workshop-hello-line":
                 ("res-live", "https://u:p@old.example/agents/workshop/hello")})
    monkeypatch.setattr(provision, "assign_number_to_resource",
                        lambda c, r, n: {"resource_id": r})
    workshop_lines.provision_line(CREDS, "hello", "+15550001111", settings_stub,
                                  app_url="https://new.example", repoint=True)
    assert workshop_lines.stored_rows()[0]["app_url"] == "https://new.example"


# --- the provisioning script's number bookkeeping -------------------------

def _script():
    import importlib
    return importlib.import_module("scripts.provision_workshop_lines")


def test_routed_detection_keys_on_call_handler_not_the_stale_id():
    """Un-routing sets call_handler back to laml_webhooks but the API refuses
    to clear calling_handler_resource_id. Keying off the id strands every
    number that was ever un-routed outside the free pool forever."""
    mod = _script()
    routed = {"call_handler": "relay_script", "calling_handler_resource_id": "res-1"}
    unrouted = {"call_handler": "laml_webhooks", "calling_handler_resource_id": "res-1"}
    pristine = {"call_handler": "laml_webhooks", "calling_handler_resource_id": None}
    assert mod._routed_resource_id(routed) == "res-1"
    assert mod._routed_resource_id(unrouted) is None
    assert mod._routed_resource_id(pristine) is None


def test_redact_hides_the_password_in_script_output():
    mod = _script()
    assert mod._redact("https://signalwire:hunter2@h.example/a") == \
        "https://signalwire:***@h.example/a"
    assert "hunter2" not in mod._redact("https://signalwire:hunter2@h.example/a")


def test_reprovisioning_keeps_each_step_on_its_existing_number(client, monkeypatch):
    """The second-run bug: selecting from the unassigned pool every time meant
    the numbers provisioned last time (no longer unassigned) were replaced,
    while still being routed to the same handler."""
    mod = _script()
    workshop_lines.record("hello", "+15550001111", "r1", "https://a.example")
    workshop_lines.record("tool", "+15550002222", "r2", "https://a.example")
    monkeypatch.setattr(mod, "_unassigned",
                        lambda creds: ["+15550003333", "+15550004444"])

    existing = workshop_lines.stored_numbers()
    slugs = list(workshop_lines.SLUGS)
    free = [n for n in mod._unassigned(CREDS) if n not in set(existing.values())]
    draw = iter(free)
    chosen = [existing.get(s) or next(draw) for s in slugs]

    assert chosen[:2] == ["+15550001111", "+15550002222"]   # kept
    assert chosen[2:] == ["+15550003333", "+15550004444"]   # drawn for the rest
    assert len(set(chosen)) == len(chosen)                  # no number reused


# --- an ephemeral origin must never steal a live handler -------------------
#
# ensure_handler() rewrites a resource's URL whenever it differs from what the
# current process would produce, and the app is served on several origins. So
# opening the dev workspace and loading a page that mints a token repointed
# every live demo at a *.worf.replit.dev preview; a cloudflared session did the
# same with a tunnel that died on exit. Nothing failed loudly — the address
# still resolved, the call still connected, and the platform then fetched SWML
# from a host that was gone. The caller heard "Connecting you to the drive-thru
# ordering demo now" and then silence. Ten handlers were found in that state.

class _Stab:
    """Settings stub whose stable_public_host is whatever the test says."""
    def __init__(self, app_url, stable):
        self.app_url = app_url
        self.swml_auth_user = "u"
        self.swml_auth_password = "p"
        self.stable_public_host = stable


def test_ephemeral_origin_may_not_repoint_an_existing_handler(monkeypatch):
    from swx import provision
    c = _FakeClient({provision.handler_name("guacamole"):
                     ("res-1", "https://u:p@tryit.signalwire.com/agents/guacamole")})
    monkeypatch.setattr(provision, "client_for", lambda creds: c)
    reg = provision.ensure_handler(
        {}, "guacamole", _Stab("https://abc.worf.replit.dev", False))
    assert c.fabric.swml_webhooks.updated == [], (
        "a preview host stole a live demo handler")
    # It still returns a usable address, so the dev page does not just break.
    assert reg["address_id"] == "addr-res-1"


def test_stable_origin_still_repoints(monkeypatch):
    """The guard must not make deliberate moves impossible — that is what the
    repoint script does."""
    from swx import provision
    c = _FakeClient({provision.handler_name("guacamole"):
                     ("res-1", "https://u:p@old.example/agents/guacamole")})
    monkeypatch.setattr(provision, "client_for", lambda creds: c)
    provision.ensure_handler(
        {}, "guacamole", _Stab("https://tryit.signalwire.com", True))
    assert len(c.fabric.swml_webhooks.updated) == 1
    assert "tryit.signalwire.com" in c.fabric.swml_webhooks.updated[0][1]


def test_ephemeral_origin_may_still_create_a_missing_handler(monkeypatch):
    """Creating what does not exist harms nobody; only theft is refused.
    Without this a dev workspace could not bring up a new demo at all."""
    from swx import provision
    c = _FakeClient({})
    monkeypatch.setattr(provision, "client_for", lambda creds: c)
    provision.ensure_handler(
        {}, "guacamole", _Stab("https://abc.worf.replit.dev", False))
    assert len(c.fabric.swml_webhooks.created) == 1


def test_refusal_is_logged_without_the_swml_password(monkeypatch, caplog):
    """The operator has to be able to find out why their local change did
    nothing — but these URLs carry the basic-auth password."""
    from swx import provision
    c = _FakeClient({provision.handler_name("ginos"):
                     ("res-9", "https://u:sup3rsecret@tryit.signalwire.com/agents/ginos")})
    monkeypatch.setattr(provision, "client_for", lambda creds: c)
    with caplog.at_level("WARNING", logger="swx.provision"):
        provision.ensure_handler(
            {}, "ginos", _Stab("https://abc.worf.replit.dev", False))
    assert "refusing to repoint" in caplog.text
    assert "tryit.signalwire.com" in caplog.text
    assert "sup3rsecret" not in caplog.text


# --- video experiences must not dial the audio-pinned address --------------

def test_video_experience_dials_the_bare_address():
    """`?channel=audio` PINS the leg to audio, so the SDK's video:true never
    got a say: the AI avatar had nowhere to render and vision nothing to see.
    A swml_webhook address only ever advertises an audio channel, so the bare
    address is what lets the platform negotiate video."""
    from swx import provision
    got = provision._resolve_address(
        {"audio": "/public/showcase-workshop-complete-lartaxax?channel=audio"},
        True, "showcase-workshop-complete")
    assert got == "/public/showcase-workshop-complete-lartaxax"
    assert "channel=" not in got


def test_an_explicit_video_channel_still_wins():
    from swx import provision
    got = provision._resolve_address(
        {"audio": "/public/x?channel=audio", "video": "/public/x?channel=video"},
        True, "showcase-thing")
    assert got == "/public/x?channel=video"


def test_audio_experiences_keep_the_audio_address():
    """Most demos are audio by design and must be untouched by this."""
    from swx import provision
    got = provision._resolve_address({"audio": "/public/x?channel=audio"},
                                     False, "showcase-ginos")
    assert got == "/public/x?channel=audio"


def test_stripping_the_channel_keeps_other_query_params():
    """Workshop handlers carry ?sid=... ; dropping it would unstamp the
    session the Live Wire feed is keyed on."""
    from swx import provision
    got = provision._without_channel("/public/x?channel=audio&sid=abc123")
    assert got == "/public/x?sid=abc123"
    got2 = provision._without_channel("/public/x?sid=abc123&channel=audio")
    assert got2 == "/public/x?sid=abc123"


def test_stripping_is_a_no_op_without_a_query():
    from swx import provision
    assert provision._without_channel("/public/x") == "/public/x"
    assert provision._without_channel("") == ""


# --- the space is the last-resort source of truth -------------------------
#
# A space can be configured perfectly (each number routed to its
# showcase-workshop-{slug}-line resource, each pointing at the right URL with
# the right SWML password) while both of the app's other sources are wrong,
# and then every step card loses its phone number AND its browser-call button:
#
#   WORKSHOP_STEP_NUMBERS  one missing quote makes json.loads raise, and the
#                          whole map becomes {}.
#   workshop_lines rows    written against the Replit workspace's Postgres,
#                          which the deployment does not share, so prod reads
#                          an empty table.
#
# Both are per-environment descriptions of the space. The space is not.

def test_space_discovery_backs_up_a_broken_secret_and_an_empty_table(client, discovery):
    discovery({"hello": "+17770001111", "complete": "+17770002222"})
    s = _house(client)
    s.step_numbers = {}                       # the mistyped secret
    assert workshop_lines.stored_numbers() == {}   # the wrong database
    assert workshop_lines.effective_numbers(s) == {
        "hello": "+17770001111", "complete": "+17770002222"}


def test_discovery_is_last_behind_both_deliberate_sources(client, discovery):
    """Discovery is an observation; the other two are statements of intent."""
    discovery({"hello": "+17770001111"})
    s = _house(client)
    s.step_numbers = {}
    workshop_lines.record("hello", "+15552220000", "res-1", "https://a.example")
    assert workshop_lines.effective_numbers(s) == {"hello": "+15552220000"}
    s.step_numbers = {"hello": "+15551110000"}
    assert workshop_lines.effective_numbers(s) == {"hello": "+15551110000"}


def test_discovery_is_cached_not_walked_per_page_load(client, discovery):
    """/api/workshop/numbers is polled by every page load; an uncached walk
    would put two REST calls on the house space per visitor per load."""
    seen = discovery({"hello": "+17770001111"})
    s = _house(client)
    s.step_numbers = {}
    for _ in range(5):
        assert client.get("/api/workshop/numbers").json()["numbers"] == {
            "hello": "+17770001111"}
    assert len(seen) == 1


def test_discovery_failure_degrades_to_no_numbers(client, discovery, caplog):
    """A slow or unreachable space must cost the cards their numbers, never
    turn a page load into a 500."""
    discovery({}, boom=RuntimeError("space is down"))
    s = _house(client)
    s.step_numbers = {}
    with caplog.at_level("ERROR", logger="workshop_lines"):
        r = client.get("/api/workshop/numbers")
    assert r.status_code == 200 and r.json()["numbers"] == {}
    assert "could not read workshop lines" in caplog.text


def test_discovery_is_skipped_without_house_creds(client, discovery):
    """No house space, nothing to ask — and no credentials to ask with."""
    seen = discovery({"hello": "+17770001111"})
    s = client.app.state.settings
    s.sw_host = s.project_id = s.token = ""
    s.step_numbers = {}
    assert workshop_lines.effective_numbers(s) == {}
    assert seen == []


def test_provisioning_a_line_clears_the_discovery_cache(client, discovery):
    """record() is how the numbers change; serving a stale walk afterwards
    would hide the very thing the operator just did."""
    seen = discovery({"hello": "+17770001111"})
    s = _house(client)
    s.step_numbers = {}
    assert workshop_lines.effective_numbers(s) == {"hello": "+17770001111"}
    workshop_lines.record("hello", "+15550009999", "res-1", "https://a.example")
    workshop_lines.forget("hello")
    assert workshop_lines.effective_numbers(s) == {"hello": "+17770001111"}
    assert len(seen) == 2


def test_discovery_cache_does_not_answer_for_the_previous_house_space(client, discovery):
    """Moving house spaces is the whole reason discovery exists; a cache that
    kept answering for the old one would reintroduce the fault."""
    seen = discovery({"hello": "+17770001111"})
    s = _house(client)
    s.step_numbers = {}
    assert workshop_lines.effective_numbers(s) == {"hello": "+17770001111"}
    s.sw_host = "workshops.signalwire.com"
    assert workshop_lines.effective_numbers(s) == {"hello": "+17770001111"}
    assert [c["space"] for c in seen] == ["house.signalwire.com",
                                          "workshops.signalwire.com"]


# --- moving to a new house space (e.g. workshops.signalwire.com) ------------
#
# Stored lines name numbers on the space they were provisioned on. After the
# house credentials change, those rows point at numbers the new space does not
# own, so --reset forgets them (touching nothing on any space), --steps picks
# which workshop gets lines, and --buy covers a fresh space with no numbers.

class _Settings:
    app_url = "https://tryit.signalwire.com"
    house_creds = CREDS
    swml_auth_user = "u"
    swml_auth_password = "p"


def _main(mod, monkeypatch, *argv):
    import sys
    monkeypatch.setattr(mod, "_boot", lambda: _Settings())
    monkeypatch.setattr(mod, "_canonical", lambda s, url, force: "https://tryit.signalwire.com")
    monkeypatch.setattr(sys, "argv", ["provision_workshop_lines", *argv])
    mod.main()


def test_reset_forgets_every_line_and_touches_no_space(client, monkeypatch, capsys):
    mod = _script()
    workshop_lines.record("hello", "+15550001111", "r1", "https://old.example")
    workshop_lines.record("staging-hello", "+15550002222", "r2", "https://old.example")
    monkeypatch.setattr(provision, "client_for",
                        lambda creds: pytest.fail("reset must not call the space"))
    _main(mod, monkeypatch, "--reset")
    assert workshop_lines.stored_numbers() == {}
    assert "forgot 2 stored line(s)" in capsys.readouterr().out


def test_staging_steps_get_their_own_lines(client, monkeypatch):
    mod = _script()
    provisioned = []
    monkeypatch.setattr(mod, "_unassigned", lambda creds: [f"+1555000{i:04d}" for i in range(8)])
    monkeypatch.setattr(workshop_lines, "provision_line",
                        lambda creds, slug, e164, settings, app_url, repoint=False:
                        provisioned.append((slug, e164)) or {"created": True})
    _main(mod, monkeypatch, "--steps", "staging")
    assert [s for s, _ in provisioned] == list(workshop_lines.STAGING_SLUGS)


def test_a_short_space_needs_an_explicit_buy(client, monkeypatch):
    mod = _script()
    monkeypatch.setattr(mod, "_unassigned", lambda creds: ["+15550000001"])
    monkeypatch.setattr(provision, "purchase_number",
                        lambda creds, n: pytest.fail("bought without --buy"))
    with pytest.raises(SystemExit, match="pass --buy to buy 3"):
        _main(mod, monkeypatch)


def test_buy_purchases_only_the_shortfall(client, monkeypatch):
    mod = _script()
    bought, provisioned = [], []
    monkeypatch.setattr(mod, "_unassigned", lambda creds: ["+15550000001"])
    monkeypatch.setattr(provision, "search_available",
                        lambda creds, area_code, limit:
                        [{"phone_number": f"+1512555{i:04d}"} for i in range(limit)])
    monkeypatch.setattr(provision, "purchase_number",
                        lambda creds, n: bought.append(n) or {"e164": n})
    monkeypatch.setattr(workshop_lines, "provision_line",
                        lambda creds, slug, e164, settings, app_url, repoint=False:
                        provisioned.append((slug, e164)) or {"created": True})
    _main(mod, monkeypatch, "--buy", "--area-code", "512")
    assert len(bought) == 3
    assert [e for _, e in provisioned] == ["+15550000001", *bought]


def test_buy_dry_run_buys_nothing(client, monkeypatch, capsys):
    mod = _script()
    monkeypatch.setattr(mod, "_unassigned", lambda creds: [])
    monkeypatch.setattr(provision, "search_available",
                        lambda creds, area_code, limit:
                        [{"phone_number": f"+1512555{i:04d}"} for i in range(limit)])
    monkeypatch.setattr(provision, "purchase_number",
                        lambda creds, n: pytest.fail("a dry run bought a number"))
    _main(mod, monkeypatch, "--buy", "--dry-run")
    out = capsys.readouterr().out
    assert out.count("would buy") == 4 and "dry run: nothing changed" in out
