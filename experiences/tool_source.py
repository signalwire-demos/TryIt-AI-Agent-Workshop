"""Real source for an experience's SWAIG tools, for the Tools drawer.

The registry only carries a hand-written `tools` list for two experiences, so
the console's "view code" was empty for almost every demo. This reads the
actual handler instead: ShowcaseAgentMixin._wrap_tool stashes the undecorated
function on `_sw_orig`, so inspect can recover exactly the code that ran.

Building an agent costs seconds, so results are cached per experience for the
life of the process. Source cannot change without a restart anyway.
"""
import inspect
import textwrap
import threading

_lock = threading.Lock()
_cache = {}


def _source_for(handler):
    """Dedented source of the original handler, or "" if it cannot be read."""
    original = getattr(handler, "_sw_orig", handler)
    try:
        raw = inspect.getsource(original)
    except (OSError, TypeError):
        return ""
    # Handlers are nested inside the agent's __init__, so every line carries
    # eight or twelve spaces of leading indent that waste the drawer's width.
    return textwrap.dedent(raw).rstrip("\n")


def _def_line(source, name):
    """Index of the line that defines the handler, for highlight-on-fire.

    The decorator sits above the def and can span several lines, so the def is
    what a reader's eye should land on, not line zero.
    """
    for i, line in enumerate(source.splitlines()):
        if line.lstrip().startswith(f"def {name}("):
            return i
    return 0


def tools_for(key):
    """[{name, description, source, def_line, lines}] for one experience.

    Returns [] for an experience with no agent, or if the agent cannot be
    built -- the drawer degrades to arguments and output, which is the part
    that matters most anyway.
    """
    with _lock:
        if key in _cache:
            return _cache[key]

    from experiences.registry import get

    entry = get(key)
    factory = (entry or {}).get("agent_factory")
    tools = []
    if factory:
        try:
            agent = factory()
            for name, fn in agent._tool_registry.get_all_functions().items():
                source = _source_for(getattr(fn, "handler", None))
                tools.append({
                    "name": name,
                    "description": getattr(fn, "description", "") or "",
                    "source": source,
                    "def_line": _def_line(source, name) if source else 0,
                    "lines": len(source.splitlines()) if source else 0,
                })
        except Exception:
            tools = []
    tools.sort(key=lambda t: t["name"])

    with _lock:
        _cache[key] = tools
    return tools


def clear_cache():
    with _lock:
        _cache.clear()
