"""Selection rules for scripts/prune_workshop_handlers.py. A wrong rule here
deletes a live demo or a phone line, so each keep/delete case is pinned."""
from datetime import datetime, timedelta, timezone

from scripts import prune_workshop_handlers as prune

SLUGS = {"hello", "tool", "complete", "complete-video", "staging-hello"}
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
OLD = "2026-11-01T00:00:00Z"


def hook(id_, name, created=OLD):
    return {"id": id_, "display_name": name, "created_at": created,
            "swml_webhook": {"primary_request_url": f"https://u:p@h/{name}?sid=s"}}


def run(hooks, routed=()):
    deleted, kept = prune.plan(hooks, set(routed), SLUGS, timedelta(hours=1), now=NOW)
    return [h["id"] for h, _ in deleted], [h["id"] for h, _ in kept]


def test_session_suffix_detection():
    s = prune.session_scoped_slug
    assert s("showcase-workshop-hello-9400HCQ0", SLUGS) == "hello"
    assert s("showcase-workshop-hello-a_b-c1d2", SLUGS) == "hello"
    assert s("showcase-workshop-staging-hello-ZZZZZZZZ", SLUGS) == "staging-hello"
    assert s("showcase-workshop-complete-video-AbCdEf12", SLUGS) == "complete-video"
    # Not per-session: shared handlers, other steps, lines, other demos.
    assert s("showcase-workshop-hello", SLUGS) is None
    assert s("showcase-workshop-complete-video", SLUGS) is None
    assert s("showcase-workshop-hello-line", SLUGS) is None
    assert s("showcase-workshop-hello-toolong123", SLUGS) is None
    assert s("showcase-ginos", SLUGS) is None


def test_per_session_handlers_are_deleted_shared_one_kept():
    deleted, _ = run([hook("shared", "showcase-workshop-hello"),
                      hook("s1", "showcase-workshop-hello-9400HCQ0"),
                      hook("s2", "showcase-workshop-tool-Ab_12-xY")])
    assert sorted(deleted) == ["s1", "s2"]


def test_young_per_session_handler_is_kept():
    young = (NOW - timedelta(minutes=10)).isoformat()
    deleted, kept = run([hook("s1", "showcase-workshop-hello-9400HCQ0", young)])
    assert deleted == [] and kept == ["s1"]


def test_duplicates_keep_the_first_listed_copy():
    deleted, _ = run([hook("first", "showcase-ginos"),
                      hook("dup1", "showcase-ginos"),
                      hook("dup2", "showcase-ginos")])
    assert deleted == ["dup1", "dup2"]


def test_routed_resources_are_never_deleted():
    deleted, kept = run([hook("line", "showcase-workshop-hello-line"),
                         hook("line-dup", "showcase-workshop-hello-line"),
                         hook("s1", "showcase-workshop-hello-9400HCQ0")],
                        routed={"line-dup", "s1"})
    assert "line-dup" not in deleted and "s1" not in deleted
    assert set(kept) == {"line-dup", "s1"}


def test_routed_copy_set_aside_leaves_unrouted_first_copy_alone():
    """If a number is routed to the SECOND copy, the first copy is the only one
    left in the group and must not be deleted as its own duplicate."""
    deleted, _ = run([hook("a", "showcase-ginos"), hook("b", "showcase-ginos")],
                     routed={"b"})
    assert deleted == []


def test_non_showcase_resources_are_ignored():
    deleted, kept = run([hook("x", "someone-elses-handler"),
                         hook("y", "someone-elses-handler")])
    assert deleted == [] and kept == []
