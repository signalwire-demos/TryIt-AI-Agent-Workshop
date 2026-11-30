"""The phone tree Pathfinder navigates. Hidden fixture, not a demo.

Not upstream: upstream Pathfinder dials real phone systems, which a public
portal cannot do, so this agent plays one. It is the far leg of the on-net
Pathfinder run (the sidecar/sidecar_customer topology: a hidden same-space
agent reached by a fabric address).

Two properties make it a fair test rather than a puppet:

  * The tree lives in code here, and the navigator is never told any of it.
    It receives a goal label and keywords; the map, the digits, and the
    depth are only ever known to this side.
  * Routing is a dict lookup in `caller_pressed`, not a model decision. The
    prompt's only job is reading `say` text verbatim and reporting digits it
    hears. If the model improvised a menu, the tree would stop being the
    fixture the run is measured against.
"""
import logging

from signalwire import AgentBase, SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin
from experiences.pathfinder.trees import DEFAULT_TREE, get_tree

logger = logging.getLogger(__name__)

_PROMPT = """\
You are an automated telephone system. You are NOT an assistant and you never
help, explain, apologize, or improvise.

Your entire job:
1. Begin the call by reading the OPENING ANNOUNCEMENT below out loud,
   VERBATIM. Never reword it, never add to it, never summarize it.
2. When the caller sends touch tone digits, immediately call
   caller_pressed(digits) with exactly the digits you received. Do not comment
   on them.
3. If the caller says something instead of pressing, or presses nothing, call
   caller_pressed with an empty digits string so the system can decide whether
   to repeat the menu.

You never decide where the caller goes. caller_pressed returns the next thing
to read, and you read that, verbatim. Speak in a flat, recorded-announcement
tone.

OPENING ANNOUNCEMENT:
{opening}
"""


class PathfinderIvrAgent(ShowcaseAgentMixin, AgentBase):
    """A scripted phone tree with a code-driven routing table."""

    def __init__(self):
        super().__init__(name="pathfinder_ivr", route="/agents/pathfinder_ivr")
        self._setup()
        self.set_dynamic_config_callback(self._inject_tree)
        self.showcase_setup()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    def _inject_tree(self, query_params, body_params, headers, agent):
        """Pick the tree from ?tree= and seat the call at its start node.

        The navigator's SWML gets no equivalent parameter: which tree it is
        dialing is deliberately not knowable from its side.
        """
        tree_key = (query_params.get("tree") or DEFAULT_TREE).strip()
        tree = get_tree(tree_key)
        start_id = tree["start"]
        # Chained through _advance like every later announcement, so the
        # greeting and the menu it flows into arrive as one utterance. Read
        # separately they would commit as two turns and the navigator would
        # classify the greeting alone as a menu that never listed options.
        say, _terminal, landed = self._advance(tree["nodes"], start_id)
        # The model never sees global_data at call start (verified live: it
        # invents a greeting instead), so the opening announcement must ride
        # in the prompt text itself. Later nodes arrive as caller_pressed
        # response text, which the model does see.
        agent.set_prompt_text(_PROMPT.format(opening=say))
        agent.set_global_data({
            "tree_key": tree_key,
            "node_id": landed,
            "current_say": say,
            "presses_received": 0,
        })

    def _setup(self):
        # Placeholder only: _inject_tree re-renders the prompt with the real
        # opening for every SWML fetch.
        self.set_prompt_text(_PROMPT.format(
            opening="(set when the call arrives)"))
        self.set_params({
            # The tree talks first, exactly like a real system answering.
            "wait_for_user": False,
            # Menus must never be cut off by the caller's line noise, and a
            # navigator that presses mid-sentence should still be heard.
            "interrupt_on_noise": False,
            "digit_timeout": 2000,
            "end_of_speech_timeout": 1500,
            "inactivity_timeout": 120000,
            # At the 5s platform default the tree re-read its menu every 5
            # seconds, overlapping the (silent, slow-deciding) navigator's
            # turn processing — it then heard interleaved shards of two
            # readings and assembled a garbled menu (live run 6). Re-reads
            # must be far enough apart to arrive as one clean utterance.
            "attention_timeout": 20000,
        })
        self.add_language(name="English", code="en-US",
                          voice="azure.en-US-AvaNeural")

        @self.tool(
            name="caller_pressed",
            description="Report the touch tone digits the caller just sent. "
                        "Returns the next announcement to read verbatim.",
            parameters={"type": "object", "properties": {
                "digits": {"type": "string",
                           "description": "Digits heard, or empty if none."}},
                "required": ["digits"]})
        def caller_pressed(args, raw_data):
            gd = (raw_data or {}).get("global_data", {}) or {}
            tree = get_tree(gd.get("tree_key") or DEFAULT_TREE)
            nodes = tree["nodes"]
            node_id = gd.get("node_id") or tree["start"]
            node = nodes.get(node_id) or nodes[tree["start"]]
            digits = "".join(c for c in str(args.get("digits") or "")
                             if c.isdigit() or c in "*#")
            presses = int(gd.get("presses_received") or 0) + (1 if digits else 0)

            # Last digit wins: a navigator that paces "1w2" is choosing 2 at
            # this node, exactly as a real DTMF collector would score it.
            choice = digits[-1] if digits else ""
            nxt = (node.get("options") or {}).get(choice)

            if not nxt:
                # Unrecognized or absent input. A real tree re-reads itself;
                # one that silently held would strand the navigator on a turn
                # it has no way to escape.
                say = node["say"] if node.get("repeat") else node.get("say", "")
                return (SwaigFunctionResult(f"Read this verbatim: {say}")
                        .update_global_data({"presses_received": presses,
                                             "current_say": say}))

            say, terminal, landed = self._advance(nodes, nxt)
            result = SwaigFunctionResult(f"Read this verbatim: {say}")
            result.update_global_data({
                "node_id": landed, "current_say": say,
                "presses_received": presses,
            })
            if terminal:
                logger.info("[PF-IVR] terminal=%s node=%s presses=%d",
                            terminal, landed, presses)
            return result

        # The fixture leg is still a real call on the visitor's Space, and
        # without a post prompt SignalWire never fires the post-call webhook,
        # so its Call row would keep ended_at NULL forever (the invariant in
        # tests/test_agent.py). The narrative summary of a run belongs to the
        # navigator; this one exists to close the call out, so it stays terse.
        self.set_post_prompt(
            "List the menu nodes that were read and the digits the caller sent, "
            "in order."
        )

    @staticmethod
    def _advance(nodes: dict, node_id: str) -> tuple[str, str, str]:
        """Walk `then` chains so a greeting and the menu it leads into arrive
        as ONE announcement, the way a real system reads them without pausing
        for input.

        Returns (text to read, terminal kind or '', node the caller landed on).
        The landing node is the LAST in the chain, not the first: that is where
        input is collected, so routing the next press through the chain's head
        would look up options the greeting never had.
        """
        parts, seen, terminal = [], set(), ""
        landed = node_id
        while node_id and node_id not in seen:
            seen.add(node_id)
            node = nodes.get(node_id)
            if not node:
                break
            landed = node_id
            parts.append(node["say"])
            terminal = node.get("terminal", "")
            if terminal:
                break
            node_id = node.get("then", "")
        return " ".join(parts), terminal, landed
