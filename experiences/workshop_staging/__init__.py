"""The staging workshop: four hybrid versions of Sigmond.

Same four-version structure as experiences/workshop_steps, served at
/staging for A/B testing against the current workshop at /. The agents are
mounted beside the current ones at /agents/workshop/<slug>, so provisioning,
browser calls and the post-prompt viewer work unchanged.
"""
from .v1_hello import HybridHelloAgent
from .v2_tools import HybridToolsAgent
from .v3_knowledge import HybridKnowledgeAgent
from .v4_complete import HybridCompleteAgent, HybridCompleteVideoAgent
from .help_agent import HelpAgent, HelpVideoAgent

STAGING_AGENTS = [
    ("staging-hello", HybridHelloAgent),
    ("staging-tools", HybridToolsAgent),
    ("staging-knowledge", HybridKnowledgeAgent),
    ("staging-complete", HybridCompleteAgent),
    ("staging-complete-video", HybridCompleteVideoAgent),
    ("help", HelpAgent),
    ("help-video", HelpVideoAgent),
]

# Staging agents that build the native_vector_search skill at construction.
KNOWLEDGE_SLUGS = {"staging-knowledge", "staging-complete",
                   "staging-complete-video", "help", "help-video"}
