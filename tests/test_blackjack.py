"""Blackjack port: identity, tools, wait files, video params, partial."""
from pathlib import Path

from experiences.registry import get


def test_registry_entry():
    e = get("blackjack")
    assert e["route"] == "/agents/blackjack"
    assert e["group"] == "Video avatars"
    assert e["channel"] == "video" and e["live"] is True


AGENT_SRC = (Path(__file__).resolve().parent.parent
             / "experiences" / "blackjack" / "agent.py")


def test_agent_tools_present():
    agent = get("blackjack")["agent_factory"]()
    fns = agent._tool_registry.get_all_functions()
    assert {"place_bet", "hit", "stand", "double_down", "new_hand",
            "explain_term"} <= set(fns.keys())


def test_wait_files_repointed_to_showcase_static():
    src = AGENT_SRC.read_text()
    assert "/static/blackjack/" in src
    assert 'wait_file="/bet.mp3"' not in src and 'wait_file="/hit.mp3"' not in src


def test_agent_video_files_use_media_url():
    src = AGENT_SRC.read_text()
    assert 'media_url("blackjack/sigmond_bj_idle.mp4")' in src
    assert 'media_url("blackjack/sigmond_bj_talking.mp4")' in src


def test_partial_redirects_to_hosted_ui(client):
    # Blackjack now serves its real signalwire-demos UI in an iframe;
    # the legacy standalone partial route redirects there instead of
    # rendering the retired generic template.
    r = client.get("/experiences/blackjack/partial")
    assert r.status_code == 200  # TestClient follows the redirect
    assert str(r.url).endswith("/apps/blackjack/")
    assert "SignalWire Blackjack" in r.text


def test_card_assets_served(client):
    # rsync copied the source deck; spot-check one card and one sound.
    assert client.get("/static/blackjack/shuffling.mp3").status_code == 200
    assert client.get("/static/blackjack/card_images/ace_of_spades.png").status_code == 200
