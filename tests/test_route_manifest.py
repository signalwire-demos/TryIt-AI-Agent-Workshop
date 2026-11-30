"""Route-parity gate for the SDK-Workshop -> Showcase migration.

`route_manifest.json` is a snapshot of every path the app served at the moment
the migration landed. The failure this catches is the quiet one: a router that
stops importing (a bad `from routes.x import ...`, a renamed module, a missing
dependency) does not raise at boot — `create_server()` just never registers
those routes, and every request to them 404s in production while the rest of
the suite stays green.

Adding routes is free. Removing one is a deliberate act that has to be recorded
by regenerating the manifest:

    python -c "
    from app import create_server; import json
    s = create_server(); spec = s.app.openapi()
    json.dump({'paths': {p: sorted(m.upper() for m in ops)
                         for p, ops in spec['paths'].items()},
               'agent_keys': sorted(list(s.app.state.agents)
                                    + list(s.app.state.workshop_agents))},
              open('tests/route_manifest.json', 'w'), indent=1, sort_keys=True)"
"""
import json
import pathlib

MANIFEST = pathlib.Path(__file__).parent / "route_manifest.json"


def _expected():
    return json.loads(MANIFEST.read_text())


def test_no_path_disappears(_app):
    live = {p: sorted(m.upper() for m in ops)
            for p, ops in _app.openapi()["paths"].items()}
    missing = sorted(p for p in _expected()["paths"] if p not in live)
    assert not missing, (
        f"{len(missing)} route(s) vanished — a router probably failed to "
        f"import in app.create_server(): {missing[:15]}")


def test_no_method_disappears(_app):
    live = {p: {m.upper() for m in ops}
            for p, ops in _app.openapi()["paths"].items()}
    lost = {p: sorted(set(methods) - live[p])
            for p, methods in _expected()["paths"].items()
            if p in live and set(methods) - live[p]}
    assert not lost, f"paths lost HTTP methods: {lost}"


def test_every_agent_still_registers(_app):
    """The 12 demo agents + 4 workshop steps must all survive boot.

    A demo whose module raises during import would otherwise just quietly
    drop off the rail with no test noticing.
    """
    live = set(_app.state.agents) | set(_app.state.workshop_agents)
    missing = sorted(set(_expected()["agent_keys"]) - live)
    assert not missing, f"agents failed to register: {missing}"


def test_workshop_step_routes_are_the_migrated_ones(_app):
    """Pins the rename that broke provisioned SWML handlers.

    The SDK Workshop served these at /hello, /tool, /skills, /complete. If a
    future change moves them again, every webhook already written into a
    customer's SignalWire Space silently 404s — so the new paths are a
    contract, not an implementation detail.
    """
    paths = set(_app.openapi()["paths"])
    for slug in ("hello", "tool", "skills", "complete"):
        assert f"/agents/workshop/{slug}/" in paths, f"workshop/{slug} moved"
        assert f"/agents/workshop/{slug}/swaig/" in paths, (
            f"workshop/{slug} lost its SWAIG endpoint")
