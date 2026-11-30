"""Sigmond's knowledge method: the SDK's native_vector_search skill against Sigmond's search server."""
from contextvars import ContextVar
from urllib.parse import quote, urlsplit, urlunsplit

VOICE_NOTE = ("Voice call: answer in one or two spoken sentences. Never read URLs, code or "
              "markup aloud; name the docs page instead.\n\n")
CHAT_NOTE = ("Chat: answer from these results only. Only include URLs that appear in the "
             "results, as bare https links.\n\n")


# The skill hands its response_format_callback the template agent (whose
# _global_data is empty) and no SWAIG request data, so the per-call channel
# is carried here: add_search_skill wraps the tool handler to set it from the
# request's global_data for the duration of the call.
_channel: ContextVar[str] = ContextVar("sigmond_channel", default="audio")


def configured(settings) -> bool:
    return bool(settings.sigmond_search_url)


def _url(settings) -> str:
    parts = urlsplit(settings.sigmond_search_url.rstrip("/"))
    if settings.sigmond_search_user:
        auth = (f"{quote(settings.sigmond_search_user, safe='')}:"
                f"{quote(settings.sigmond_search_password, safe='')}@")
        parts = parts._replace(netloc=auth + parts.netloc)
    return urlunsplit(parts)


def format_results(response, agent, query, results, **kwargs) -> str:
    return (CHAT_NOTE if _channel.get() == "chat" else VOICE_NOTE) + response


def add_search_skill(agent, settings, *, tool_name="search_signalwire_knowledge") -> None:
    """add_skill("native_vector_search") plus per-call channel awareness.

    Use this instead of a bare add_skill, or chat calls get the voice note.
    """
    agent.add_skill("native_vector_search", search_skill_params(settings, tool_name=tool_name))
    fn = agent._tool_registry._swaig_functions[tool_name]
    inner = fn.handler

    def handler(args, raw_data):
        data = (raw_data or {}).get("global_data") or {}
        token = _channel.set(data.get("channel", "audio"))
        try:
            return inner(args, raw_data)
        finally:
            _channel.reset(token)

    fn.handler = handler


def search_skill_params(settings, *, tool_name="search_signalwire_knowledge") -> dict:
    return {
        "tool_name": tool_name,
        "description": "Search SignalWire's documentation and knowledge for a SignalWire question.",
        "remote_url": _url(settings),
        "index_name": settings.sigmond_search_index,
        "count": 5,
        "similarity_threshold": 0.2,
        "response_format_callback": format_results,
        "no_results_message": "There's no documented answer for '{query}'. Say so plainly.",
    }
