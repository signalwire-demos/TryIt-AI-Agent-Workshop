import time
from experiences.order_desk.store import ConversationStore


def test_root_id_strips_leg_suffix():
    assert ConversationStore.root_id("chat-order_desk-abc.3") == "chat-order_desk-abc"
    assert ConversationStore.root_id("chat-order_desk-abc") == "chat-order_desk-abc"


def test_facts_are_shared_across_legs():
    s = ConversationStore()
    s.remember("r1", order_number="4417", address="12 Bridge Street, Bristol")
    assert s.known("r1.2") == {"order_number": "4417", "address": "12 Bridge Street, Bristol"}
    s.remember("r1.2", eta="today before 6pm", address=None)
    assert s.known("r1")["eta"] == "today before 6pm"
    assert s.known("r1")["address"] == "12 Bridge Street, Bristol"


def test_chat_leg_ids_increment_and_track_current():
    s = ConversationStore()
    assert s.current_chat_id("r1") == "r1"
    assert s.next_chat_id("r1") == "r1.1"
    assert s.current_chat_id("r1") == "r1.1"
    assert s.next_chat_id("r1") == "r1.2"


def test_capture_records_medium_and_summary():
    s = ConversationStore()
    root = s.capture("r1.1", "chat", "Customer asked about order 4417.")
    assert root == "r1"
    assert s.last_medium("r1") == "chat"
    assert s.summary("r1") == "Customer asked about order 4417."


def test_context_text_is_none_when_nothing_known():
    assert ConversationStore().context_text("r9") is None


def test_context_text_reads_as_sentences():
    s = ConversationStore()
    s.remember("r1", order_number="4417", address="12 Bridge Street, Bristol")
    s.capture("r1", "chat", "Asked where order 4417 is; told out for delivery.")
    text = s.context_text("r1")
    assert "order number is 4417" in text
    assert "12 Bridge Street, Bristol" in text
    assert "by chat" in text
    assert "Asked where order 4417 is" in text
    assert "*" not in text and "-" not in text.splitlines()[0][:1]


def test_evict_idle_drops_old_roots_only():
    s = ConversationStore()
    s.remember("old", order_number="1")
    s.evict_idle(max_age_s=900, now=time.time() + 10_000)
    s.remember("new", order_number="2")
    s.evict_idle(max_age_s=900)
    assert s.known("old") == {}
    assert s.known("new") == {"order_number": "2"}


def test_capture_twice_keeps_only_the_latest():
    s = ConversationStore()
    s.capture("r1", "chat", "first")
    s.capture("r1.1", "voice", "second")
    assert s.last_medium("r1") == "voice"
    assert s.summary("r1") == "second"
