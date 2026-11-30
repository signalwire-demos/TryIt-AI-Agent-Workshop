from .step04_hello import HelloAgent
from .step08_weather import WeatherJokeAgent
from .step10_skills import SkillsAgent
from .step11_complete import (CompleteAgent, CompleteOutboundAgent,
                              CompleteVideoAgent)

WORKSHOP_AGENTS = [
    ("hello", HelloAgent),
    ("tool", WeatherJokeAgent),
    ("skills", SkillsAgent),
    ("complete", CompleteAgent),
]

# The channel variants of Complete Sigmond. Mounted as their own routes and
# resources so each call path gets SWML tuned for its channel, but deliberately
# NOT in WORKSHOP_AGENTS: that list drives VALID_ROUTES and the four selectable
# versions in the workshop UI, and these are not versions the visitor picks.
# To the visitor all three are "Version 4 - Complete Sigmond".
WORKSHOP_CHANNEL_AGENTS = [
    ("complete-video", CompleteVideoAgent),
    ("complete-outbound", CompleteOutboundAgent),
]
