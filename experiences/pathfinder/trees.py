"""Mock phone trees for the Pathfinder demo, and the goals aimed at them.

Not upstream. Upstream Pathfinder dials real phone systems; a public demo
portal cannot, so the target is a mock IVR agent (experiences/pathfinder_ivr)
that reads these nodes aloud and reacts to DTMF. The trees are DATA on
purpose: the navigator has never seen them, and nothing here is shared with
it — it gets a goal, not a map. That is the whole claim the demo makes, so
keeping the map out of the navigator's reach is a correctness property, not
tidiness.

Node shape:
    say       what the IVR reads when the node is entered
    options   digit -> next node id (the tree's own routing, IVR-side only)
    terminal  "human" | "voicemail" when entering the node ends the run
    repeat    re-read `say` when the caller presses nothing / an invalid digit
"""

TREES = {
    "pharmacy": {
        "label": "Northside Health",
        "goal": {
            # Keyword groups are PRIORITY ORDERED: group 0 outranks group 1.
            # "refill" deliberately does not appear — the goal is a person, and
            # listing it here made the automated refill line the top match at
            # the pharmacy menu, which is how a real goal spec goes wrong.
            "goal_label": "a human in the pharmacy department",
            "target_keywords": [["pharmacy", "prescription"],
                                ["staff", "agent", "representative", "human",
                                 "someone", "speak"]],
            "limits": {"max_depth": 4, "max_presses": 6},
        },
        "start": "greeting",
        "nodes": {
            "greeting": {
                "say": "Thank you for calling Northside Health. Your call may "
                       "be recorded for quality assurance.",
                "then": "main",
            },
            "main": {
                "say": "For billing and insurance, press 1. For the pharmacy, "
                       "press 2. For clinic hours and locations, press 3. To "
                       "repeat this menu, press 9.",
                "options": {"1": "billing", "2": "pharmacy", "3": "hours",
                            "9": "main"},
                "repeat": True,
            },
            "billing": {
                "say": "You have reached billing. All representatives are "
                       "assisting other callers. To return to the main menu, "
                       "press 8.",
                "options": {"8": "main"},
                "repeat": True,
            },
            "hours": {
                "say": "Our clinic is open weekdays, 8 AM to 6 PM. To return "
                       "to the main menu, press 8.",
                "options": {"8": "main"},
                "repeat": True,
            },
            "pharmacy": {
                "say": "Pharmacy services. For automated refills, press 1. To "
                       "speak with a pharmacy staff member, press 2.",
                "options": {"1": "refill_bot", "2": "pharmacy_human"},
                "repeat": True,
            },
            "refill_bot": {
                "say": "Automated refill line. Please enter your prescription "
                       "number, followed by the pound sign. To speak with "
                       "someone instead, press 0.",
                "options": {"0": "pharmacy_human"},
                "repeat": True,
            },
            "pharmacy_human": {
                "say": "Pharmacy, this is Dana. How can I help you today?",
                "terminal": "human",
            },
        },
    },
    "utility": {
        "label": "Lakeside Power",
        "goal": {
            "goal_label": "a human in outage support",
            "target_keywords": [["outage", "power", "emergency"],
                                ["agent", "representative", "human", "operator"]],
            "limits": {"max_depth": 4, "max_presses": 6},
        },
        "start": "greeting",
        "nodes": {
            "greeting": {
                "say": "Welcome to Lakeside Power. Please listen carefully as "
                       "our menu options have changed.",
                "then": "main",
            },
            "main": {
                "say": "To pay your bill, press 1. To report a power outage, "
                       "press 2. For new service, press 3. For all other "
                       "questions, press 0.",
                "options": {"1": "pay", "2": "outage", "3": "new_service",
                            "0": "operator"},
                "repeat": True,
            },
            "pay": {
                "say": "Automated payments. Please enter your account number.",
                "options": {},
                "repeat": True,
            },
            "new_service": {
                "say": "New service requests are handled online. To return to "
                       "the main menu, press 8.",
                "options": {"8": "main"},
                "repeat": True,
            },
            # The "everything else" queue every real tree has: it sounds like
            # progress and goes nowhere, so pressing 0 to escape is punished.
            "operator": {
                "say": "All of our representatives are currently assisting "
                       "other customers. Returning you to the main menu.",
                "then": "main",
            },
            "outage": {
                "say": "Outage reporting. If your outage is already known to "
                       "us, press 1. To speak with an outage specialist, "
                       "press 2.",
                "options": {"1": "outage_status", "2": "outage_human"},
                "repeat": True,
            },
            "outage_status": {
                "say": "There are no known outages in your area. To speak with "
                       "a specialist, press 2.",
                "options": {"2": "outage_human"},
                "repeat": True,
            },
            "outage_human": {
                "say": "Outage support, this is Marcus. Are you calling about a "
                       "power failure?",
                "terminal": "human",
            },
        },
    },
}

DEFAULT_TREE = "pharmacy"


def get_tree(key: str) -> dict:
    return TREES.get(key) or TREES[DEFAULT_TREE]


def tree_choices() -> list[dict]:
    """Rail-facing summary: what a visitor can point the navigator at.

    Carries the goal and its budget (both things the navigator is also told)
    but never a node, digit, or menu string — the page must not be able to
    render the tree before the navigator has heard it.
    """
    return [
        {"key": k, "label": t["label"], "goal": t["goal"]["goal_label"],
         "nodes": len(t["nodes"]), "limits": dict(t["goal"]["limits"])}
        for k, t in TREES.items()
    ]


def shortest_path(tree: dict) -> list[str]:
    """Digits that reach the tree's terminal human by the shortest route.

    The navigator is never given this. It exists so tests can assert the tree
    is actually solvable within its own press budget — a tree with no reachable
    human would make the demo fail for reasons that have nothing to do with
    the navigator.
    """
    start, nodes = tree["start"], tree["nodes"]
    seen, queue = {start}, [(start, [])]
    while queue:
        node_id, digits = queue.pop(0)
        node = nodes[node_id]
        if node.get("terminal") == "human":
            return digits
        follow = node.get("then")
        if follow and follow not in seen:
            seen.add(follow)
            queue.append((follow, digits))
        for digit, nxt in (node.get("options") or {}).items():
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, digits + [digit]))
    return []
