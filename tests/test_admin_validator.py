"""The SWAIG validator: does every registered agent still load, render SWML,
and expose the tools it is supposed to?

The check shells out to the SDK's own `swaig-test` CLI rather than
introspecting in-process, on purpose. The CLI imports the agent file the same
way a deployment does, so it catches an import error, a missing dependency or
a broken SWML render that an in-process registry walk would sail past.
"""
import admin.validator as validator


def test_targets_come_from_the_registry():
    targets = validator.agent_targets()
    keys = {t["key"] for t in targets}
    # Every experience with an agent_factory should be validated.
    assert {"guacamole", "concierge", "bobbys", "ginos", "cinebot"} <= keys
    for t in targets:
        assert t["path"].endswith("agent.py")


def test_targets_carry_the_registry_declared_tool_count():
    """Each registry entry already states how many tools it has. That is the
    baseline the validator checks against, so drift between what a demo
    advertises and what it actually registers shows up as a failure."""
    by_key = {t["key"]: t for t in validator.agent_targets()}
    assert by_key["cinebot"]["expected_count"] == 17
    assert by_key["sidecar_customer"]["expected_count"] == 0


def test_parse_list_tools_reads_names_and_descriptions():
    out = (
        "\nAvailable SWAIG functions:\n"
        "  highlight_pillar - Highlight a pillar. (LOCAL webhook)\n"
        "    Parameters:\n"
        "      pillar (string) (required): Which pillar\n"
        "  transfer_to_demo - Hand off the call. (LOCAL webhook)\n"
        "    Parameters:\n"
        "      demo (string) (required): Which demo\n")
    tools = validator.parse_tools(out)
    assert [t["name"] for t in tools] == ["highlight_pillar", "transfer_to_demo"]
    assert tools[0]["description"] == "Highlight a pillar."
    assert tools[0]["webhook"] == "LOCAL"


def test_parse_tools_ignores_parameter_lines():
    """Parameter lines are indented further and must not be read as tools --
    otherwise every argument inflates the tool count and the page reports
    healthy agents that are missing functions."""
    out = ("  add_item - Add an item (LOCAL webhook)\n"
           "    Parameters:\n"
           "      item_name (string) (required): Name of the menu item\n"
           "      quantity (integer) (required): How many\n")
    assert [t["name"] for t in validator.parse_tools(out)] == ["add_item"]


def test_parse_tools_on_empty_output():
    assert validator.parse_tools("") == []
    assert validator.parse_tools("No functions found") == []


def test_run_one_reports_success(monkeypatch):
    def fake_run(args, timeout):
        if "--list-tools" in args:
            return 0, "  ping - Says hi (LOCAL webhook)\n", ""
        return 0, '{"sections": {"main": []}}', ""

    monkeypatch.setattr(validator, "_invoke", fake_run)
    result = validator.run_one({"key": "demo", "title": "Demo", "path": "x/agent.py"})

    assert result["ok"] is True
    assert result["swml_ok"] is True
    assert [t["name"] for t in result["tools"]] == ["ping"]
    assert result["tool_count"] == 1
    assert result["error"] is None
    assert isinstance(result["duration_ms"], int)


def test_run_one_reports_import_failure(monkeypatch):
    """A non-zero exit is the signal that matters: the agent file does not
    even load, which in production means the demo is dead."""
    def fake_run(args, timeout):
        return 1, "", "ModuleNotFoundError: No module named 'sklearn'"

    monkeypatch.setattr(validator, "_invoke", fake_run)
    result = validator.run_one({"key": "guacamole", "title": "G", "path": "x/agent.py"})

    assert result["ok"] is False
    assert "sklearn" in result["error"]
    assert result["tools"] == []


def test_run_one_flags_swml_render_failure_separately(monkeypatch):
    """Tools can list fine while the SWML document fails to render. That is a
    real deployment failure and must not be reported as healthy."""
    def fake_run(args, timeout):
        if "--list-tools" in args:
            return 0, "  ping - Says hi (LOCAL webhook)\n", ""
        return 1, "", "TypeError while rendering"

    monkeypatch.setattr(validator, "_invoke", fake_run)
    result = validator.run_one({"key": "demo", "title": "Demo", "path": "x/agent.py"})

    assert result["swml_ok"] is False
    assert result["ok"] is False
    assert result["tool_count"] == 1


def test_run_one_handles_timeout(monkeypatch):
    def fake_run(args, timeout):
        raise validator.ValidatorTimeout("took too long")

    monkeypatch.setattr(validator, "_invoke", fake_run)
    result = validator.run_one({"key": "slow", "title": "S", "path": "x/agent.py"})
    assert result["ok"] is False
    assert "timed out" in result["error"].lower()


def test_tool_count_drift_is_a_failure(monkeypatch):
    """The regression this page exists to catch: a demo gains or loses a tool
    and the registry still advertises the old number."""
    def fake_run(args, timeout):
        if "--list-tools" in args:
            return 0, "  a - x (LOCAL webhook)\n  b - y (LOCAL webhook)\n", ""
        return 0, "{}", ""

    monkeypatch.setattr(validator, "_invoke", fake_run)
    result = validator.run_one(
        {"key": "demo", "title": "D", "path": "x/agent.py", "expected_count": 3})

    assert result["ok"] is False
    assert result["tool_count"] == 2
    assert result["expected_count"] == 3
    assert "3" in result["error"] and "2" in result["error"]


def test_zero_tools_is_healthy_when_that_is_declared(monkeypatch):
    """The hidden Sales Copilot buyer has no tools on purpose. A blanket
    'zero tools is broken' rule would report it red forever and train the
    operator to ignore the page."""
    def fake_run(args, timeout):
        if "--list-tools" in args:
            return 0, "No functions found\n", ""
        return 0, "{}", ""

    monkeypatch.setattr(validator, "_invoke", fake_run)
    result = validator.run_one(
        {"key": "sidecar_customer", "title": "Buyer", "path": "x/agent.py",
         "expected_count": 0})

    assert result["ok"] is True
    assert result["tool_count"] == 0


def test_expected_tools_mismatch_is_a_failure(monkeypatch):
    """A tool silently disappearing is the exact regression this page exists
    to catch, so a target may pin the names it must expose."""
    def fake_run(args, timeout):
        if "--list-tools" in args:
            return 0, "  ping - hi (LOCAL webhook)\n", ""
        return 0, "{}", ""

    monkeypatch.setattr(validator, "_invoke", fake_run)
    result = validator.run_one(
        {"key": "demo", "title": "D", "path": "x/agent.py",
         "expected_tools": ["ping", "pong"]})

    assert result["ok"] is False
    assert result["missing_tools"] == ["pong"]


def test_run_all_summarises(monkeypatch):
    monkeypatch.setattr(validator, "agent_targets", lambda: [
        {"key": "a", "title": "A", "path": "a/agent.py"},
        {"key": "b", "title": "B", "path": "b/agent.py"},
    ])

    def fake_run_one(target):
        return {"key": target["key"], "title": target["title"], "ok": target["key"] == "a",
                "swml_ok": True, "tools": [], "tool_count": 0, "missing_tools": [],
                "error": None if target["key"] == "a" else "boom", "duration_ms": 5}

    monkeypatch.setattr(validator, "run_one", fake_run_one)
    report = validator.run_all()

    assert report["total"] == 2
    assert report["passed"] == 1
    assert report["failed"] == 1
    assert report["ok"] is False
    assert report["generated_at"]
    # Failures sort first: the page's job is to show what is broken.
    assert report["results"][0]["key"] == "b"


def test_last_report_is_cached(monkeypatch):
    monkeypatch.setattr(validator, "agent_targets", lambda: [])
    assert validator.last_report() is None or isinstance(validator.last_report(), dict)
    report = validator.run_all()
    assert validator.last_report() == report
