"""Mock CRM + competitive-intel data for the Sales Copilot demo.

Copied and trimmed from signalwire-demos/sidecar/sample_data.py: same three
mock accounts and ten competitors, curated-data-only (the source's live SEC
EDGAR / GDELT fallback lookup is out of scope for this showcase port).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

def _days_out(days: int) -> str:
    """A renewal date `days` from today. Fixed dates went stale: the demo's
    opener said the renewal was "coming up" on a date already past. Computed
    at import, so it refreshes on every deploy/restart."""
    return (date.today() + timedelta(days=days)).isoformat()


ACCOUNTS: dict[str, dict[str, Any]] = {
    "APER-001": {
        "name": "Aperture Science",
        "tier": "enterprise",
        "mrr": 48_500,
        "renewal_date": _days_out(45),
        "nps": 72,
        "open_tickets": 1,
        "products": ["portal-suite", "test-chambers", "neurotoxin-monitor"],
        "owner": "Cave Johnson",
        "notes": "Highly technical buyer; dislikes vague timelines.",
    },
    "BLK-MESA-7": {
        "name": "Black Mesa Research",
        "tier": "growth",
        "mrr": 12_900,
        "renewal_date": _days_out(20),
        "nps": 41,
        "open_tickets": 4,
        "products": ["anomalous-materials", "lambda-core"],
        "owner": "Eli Vance",
        "notes": "Renewal at risk; pricing complaints in Q1.",
    },
    "TYRELL-9": {
        "name": "Tyrell Corporation",
        "tier": "enterprise",
        "mrr": 87_200,
        "renewal_date": "2027-01-08",
        "nps": 58,
        "open_tickets": 0,
        "products": ["nexus-platform", "memory-implants"],
        "owner": "Eldon Tyrell",
        "notes": "Procurement gatekeeps; align on legal early.",
    },
}


COMPETITORS: dict[str, dict[str, Any]] = {
    "ACME": {
        "pricing": "$99/seat/mo billed annually; no monthly option.",
        "weak_points": [
            "No SSO on standard plan",
            "EU data residency only on enterprise tier",
            "Notoriously slow support (avg 36h response)",
        ],
        "strong_points": [
            "Aggressive discounting on multi-year",
            "Strong brand recognition in mid-market",
        ],
        "win_rate_vs_us": 0.62,
        "talking_points": [
            "We're 20% cheaper at $79 fully-loaded vs their $99, and SSO is included.",
            "Their EU data residency is enterprise-tier only; we ship it on every plan.",
            "Their average support response is 36 hours; ours is under 4. Pull up an SLA comparison.",
            "If they've been quoted a multi-year discount, anchor on Year-1 vs Year-1: ours wins net.",
        ],
    },
    "GLOBEX": {
        "pricing": "$135/seat/mo, mandatory $20k onboarding.",
        "weak_points": [
            "$20k onboarding fee kills SMB deals",
            "Roadmap stalled since 2025-Q3",
            "Implementation typically 90+ days",
        ],
        "strong_points": [
            "Deep ServiceNow integration",
        ],
        "win_rate_vs_us": 0.78,
        "talking_points": [
            "They charge $20k just to turn it on; our onboarding is included.",
            "Their last major release shipped Q3 2025, nothing in 9 months. Ask when they last saw a feature delivered.",
            "If ServiceNow integration is the reason, we ship a certified ServiceNow connector, same depth, no rip-and-replace.",
            "Total Year-1 vs Year-1 with onboarding included: we save them ~$28k on a 50-seat deal.",
        ],
    },
    "INITECH": {
        "pricing": "$59/seat/mo, but caps at 250 seats.",
        "weak_points": [
            "Hard 250-seat cap forces re-platform at scale",
            "No audit log export; compliance blocker",
            "Single-region only (us-east)",
        ],
        "strong_points": [
            "Cheapest entry point in the segment",
        ],
        "win_rate_vs_us": 0.41,
        "talking_points": [
            "$59/seat looks great until you hit 250 users, then you migrate. Ask their target headcount in 18 months.",
            "If SOC2, HIPAA, or FedRAMP comes up: they have no audit log export. Hard blocker.",
            "They run single-region us-east. If the prospect has any non-US footprint, surface latency and DR.",
            "Frame it as paying less now and twice later; re-platform cost averages $180k once you hit the cap.",
        ],
    },
    "WEYLAND": {
        "pricing": "Quote-only enterprise model; typical 3-year minimum.",
        "weak_points": [
            "3-year lock-in with no out clause",
            "Roadmap controlled by their largest customer",
            "Per-API-call billing on top of seat fees",
        ],
        "strong_points": [
            "Mature audit + compliance tooling",
            "Strong with regulated industries",
        ],
        "win_rate_vs_us": 0.52,
        "talking_points": [
            "Ask: 'Are you OK signing a 3-year lock-in with no exit clause?' That alone kills 40% of their deals.",
            "Their roadmap is driven by their number one account; surface the risk that the prospect's priorities won't move.",
            "Run their hidden API costs against ours: at 1M calls/mo they invoice $8k on top of seats. Ours is unlimited.",
            "We match them on SOC2, ISO27001, HIPAA, same compliance posture, no 3-year lock.",
        ],
    },
    "UMBRELLA": {
        "pricing": "$149/seat/mo, security tier locked behind +$30/seat.",
        "weak_points": [
            "Security features price-walled into the top tier",
            "Customer reference checks frequently mention aggressive renewal pricing",
            "Browser-only client; no native desktop or mobile",
        ],
        "strong_points": [
            "FedRAMP High authorisation",
            "Public-sector references",
        ],
        "win_rate_vs_us": 0.55,
        "talking_points": [
            "Their security features cost +$30/seat as an add-on. Ours are included, comparable feature, $30 cheaper per seat.",
            "Ask their procurement to check the public reference reviews; renewal pricing is the top complaint.",
            "If mobile or desktop matters at all: they're browser-only. Pull up our native client roadmap.",
            "FedRAMP is real, but if the prospect isn't actually public-sector, they're paying for compliance they don't need.",
        ],
    },
    "CYBERDYNE": {
        "pricing": "$89/seat/mo, plus consumption-based AI fees.",
        "weak_points": [
            "AI usage billed per-token; bills are unpredictable",
            "No on-prem or VPC option",
            "Recent leadership churn (3 CTOs in 18 months)",
        ],
        "strong_points": [
            "Very strong AI/ML marketing presence",
        ],
        "win_rate_vs_us": 0.66,
        "talking_points": [
            "Ask for one current customer's last 3 months of AI invoices. They won't share; bills are wildly inconsistent.",
            "Our AI is included up to fair-use; their token billing has averaged $40/seat/mo overage in our win-loss data.",
            "If the prospect needs on-prem or VPC deployment, they literally cannot offer it. Hard differentiator.",
            "Three CTOs in 18 months; if product stability matters is on the eval criteria, surface this fast.",
        ],
    },
    "MASSIVE-DYNAMIC": {
        "pricing": "$120/seat/mo, custom contracts standard.",
        "weak_points": [
            "Legacy codebase, slow to ship",
            "Heavy professional-services dependency",
            "Industry-average NPS (32)",
        ],
        "strong_points": [
            "Long-established (founded 1998), large customer base",
            "Mature partner ecosystem",
        ],
        "win_rate_vs_us": 0.49,
        "talking_points": [
            "They're the safe, legacy choice; ask the prospect what they want their stack to look like in 5 years.",
            "Their PS dependency means $50k to $200k of services on top of license. Ours is configurable in-product.",
            "Their public NPS is 32. Ours is in the high 60s. Pull up the comparison.",
            "If one throat to choke is the buying criterion, surface our partner network, same coverage, better economics.",
        ],
    },
    "SOYLENT": {
        "pricing": "$45/seat/mo flat; appears as the cheapest option.",
        "weak_points": [
            "No 24/7 support, no enterprise SLA",
            "Single-tenant only on +$200/seat business tier",
            "Recent S-1 filing shows runway under 14 months",
        ],
        "strong_points": [
            "Headline price beats everyone",
            "Vocal user community",
        ],
        "win_rate_vs_us": 0.71,
        "talking_points": [
            "$45/seat headline, but ask about uptime SLA; they don't offer one below the $200 tier.",
            "Their S-1 disclosed 14 months of runway. If the prospect needs a vendor in 2027, ask how they'd feel about that risk.",
            "Single-tenant is +$200/seat; your effective enterprise price is $245, more than us.",
            "Frame it as cheapest tool, biggest risk; fine for hobby teams, not for production.",
        ],
    },
    "WALLACE": {
        "pricing": "$105/seat/mo, recently acquired by a private-equity firm.",
        "weak_points": [
            "PE acquisition in Q1; pricing changes flagged for 2026-Q3 renewal cycle",
            "Two of three product VPs left post-acquisition",
            "Support ticket SLA quietly increased from 24h to 72h",
        ],
        "strong_points": [
            "Strong integrations into Salesforce and HubSpot",
        ],
        "win_rate_vs_us": 0.58,
        "talking_points": [
            "They were acquired by PE in Q1. Renewal pricing typically rises 20-40% in the second year post-PE. Surface that math.",
            "Two product VPs left after the acquisition; ask the prospect to check LinkedIn before signing.",
            "Their support SLA quietly went from 24h to 72h. Pull up the contract comparison.",
            "If the integration depth is the lock-in, our Salesforce and HubSpot connectors are functionally equivalent; switching cost is days, not months.",
        ],
    },
}


def lookup_account(account_id: str) -> dict[str, Any] | None:
    return ACCOUNTS.get((account_id or "").upper())


def lookup_competitor(name: str) -> dict[str, Any] | None:
    return COMPETITORS.get((name or "").upper())


# The buyer on the far leg of the sidecar call. Kept here, beside ACCOUNTS, so
# the persona prompt, the coach's lookups, and the opening line all read one
# source and cannot contradict each other on a live call.
BUYER: dict[str, str] = {
    "first_name": "Jordan",
    "full_name": "Jordan Mills",
    "role": "procurement lead",
    "account_id": "APER-001",
}

DEFAULT_STAGE = "discovery"

# One ready-to-speak line per stage of the call. `say` is what the rep says
# word for word; `why` is the one clause the coach compresses into its insight.
#
# WHY this exists: the prompt requires an insight on every tick, but an insight
# with no lookup behind it puts nothing new on the rep's screen. Requiring a
# tool call on every turn is only safe when some tool is always appropriate,
# and get_next_move is that tool. Without it the model reaches for
# lookup_competitor or get_account_status on turns they do not fit and paints
# a misleading card.
PLAYBOOK: dict[str, dict[str, str]] = {
    "opening": {
        "say": "I know I caught you cold, so I will be quick about why I called.",
        "why": "Earn the next thirty seconds before pitching anything.",
    },
    "discovery": {
        "say": "What is working well with your current provider, and what is not?",
        "why": "An open question surfaces the pain the rest of the call hangs on.",
    },
    "objection": {
        "say": "That is fair. Can you tell me more about what is behind that?",
        "why": "Acknowledge first. A rebutted objection hardens, an explored one softens.",
    },
    "pricing": {
        "say": "Before I quote anything, how many seats would this need to cover?",
        "why": "Anchor on total cost. A number without context always sounds high.",
    },
    "closing": {
        "say": "Would it make sense to get your technical team on a call this week?",
        "why": "Ask for a small next step, not the signature.",
    },
    "wrapup": {
        "say": "I will send a short recap today so you have it in writing.",
        "why": "A written recap keeps the deal alive after the call ends.",
    },
}


def next_move(stage: str | None) -> dict[str, str]:
    """Playbook line for `stage`. Unknown, blank, or None falls back to
    discovery rather than raising: the model picks this string freely, and a
    typo must never cost the rep their line for that turn."""
    key = (stage or "").strip().lower()
    if key not in PLAYBOOK:
        key = DEFAULT_STAGE
    move = PLAYBOOK[key]
    return {"stage": key, "say": move["say"], "why": move["why"]}


def opener() -> str:
    """The rep's opening line, pushed the moment the call connects.

    Scripted, not model-generated: `ai_sidecar` only ticks on speech, so a
    generated opener cannot be relied on to exist before the rep has to talk.
    Built from the buyer's own account record so it names a real renewal date
    and cannot contradict what get_account_status returns later.
    """
    account = ACCOUNTS[BUYER["account_id"]]
    renewal = datetime.fromisoformat(account["renewal_date"])
    when = f"{renewal.strftime('%B')} {renewal.day}"
    return (
        f"Hi {BUYER['first_name']}, this is Alex calling from SignalWire. "
        f"I know you have the {account['name']} renewal coming up on {when}. "
        f"Do you have two minutes to go over it?"
    )


# ---------------------------------------------------------------- scenario
#
# The one set of facts both legs read. Before this the buyer's prompt asked
# Jordan to cite seats, spend and ACME's quote but gave no numbers, so every
# call invented different ones (10, 20, 30 seats; $500 to $2,000 a month)
# and no coaching line could cite a figure without contradicting the call.
# The buyer's prompt renders buyer_fact_sheet() and the coach's turn lines
# (COACH_LINES) quote the same values, so they cannot drift apart.
#
# The story: Aperture Science is a current SignalWire customer. ACME's quote
# looks 20% cheaper, but only on a three-year term, which the buyer does not
# volunteer. The coach's job is to surface that.
SCENARIO: dict[str, Any] = {
    "seats": 500,
    "current_monthly": "$48,500",
    "acme_quote_monthly": "$39,000",
    "acme_term": "three years",
    "acme_list_per_seat": "$99",
    "acme_support": "36 hours",
    "our_offer_per_seat": "$79",
    "our_offer_monthly": "$39,500",
    "our_term": "one-year",
    "our_support": "under 4 hours",
    "open_ticket": "dropped calls on the Chicago office line, open for two weeks",
}


def buyer_fact_sheet() -> str:
    """Jordan's account facts, rendered into the buyer's prompt."""
    account = ACCOUNTS[BUYER["account_id"]]
    renewal = datetime.fromisoformat(account["renewal_date"])
    sc = SCENARIO
    return (
        f"You are a current SignalWire customer. Your renewal date is "
        f"{renewal.strftime('%B')} {renewal.day}. You have {sc['seats']} seats and "
        f"pay {sc['current_monthly']} a month today. ACME quoted you "
        f"{sc['acme_quote_monthly']} a month, about twenty percent less. That "
        f"quote only holds on a {sc['acme_term'].replace(' years', '-year')} term; do not volunteer that, "
        f"but admit it if the rep asks about ACME's terms. You have one open "
        f"support ticket: {sc['open_ticket']}. You do not want to commit for "
        f"longer than a year while that ticket is open. Use only these numbers "
        f"and never invent others."
    )


# One line per buyer intent, in the order the coach hands them out within a
# call: the first is the sharpest move, later ones go one step deeper so a
# buyer who repeats an objection never gets the same line twice. Every line
# ANSWERS the buyer; none answers a question with a question about the
# question (the old fallback had the rep say "Can you tell me more about
# what's behind that?" twice to a buyer who had asked something direct).
_sc = SCENARIO
COACH_LINES: dict[str, list[str]] = {
    "price": [
        f"Ask: \"Is ACME's {_sc['acme_quote_monthly']} on a one-year term, or is that their multi-year rate?\"",
        f"Say: \"On a one-year term we can bring you to {_sc['our_offer_per_seat']} a seat, "
        f"{_sc['our_offer_monthly']} a month, with SSO included.\"",
        f"Say: \"ACME's list price is {_sc['acme_list_per_seat']} a seat. Their quote only "
        f"beats us because it locks you in for {_sc['acme_term']}.\"",
    ],
    "value": [
        f"Say: \"Three things ACME charges extra for or lacks: SSO, EU data residency, "
        f"and support that answers in {_sc['our_support']}.\"",
        "Say: \"You keep the numbers, routing and integrations you already run, so "
        "there is no migration project to pay for.\"",
    ],
    "support": [
        f"Say: \"Our support responds in {_sc['our_support']}. ACME averages "
        f"{_sc['acme_support']}. I will get your Chicago ticket escalated today.\"",
        "Say: \"I will put a named engineer on the Chicago ticket and send you the "
        "fix plan before we talk terms.\"",
    ],
    "contract": [
        f"Say: \"Our renewal is a {_sc['our_term']} term. ACME's price needs "
        f"{_sc['acme_term']}, so we are the shorter commitment.\"",
        "Say: \"Renew for one year, and if the Chicago ticket is not fixed in thirty "
        "days, we revisit the terms.\"",
    ],
    "switching": [
        "Say: \"Staying means no number porting and no cutover risk in the middle of "
        "your quarter.\"",
        "Ask: \"Has your team priced the time to port numbers and retest every "
        "integration with ACME?\"",
    ],
    "closing": [
        "Ask: \"If I send a year-one comparison against ACME's quote today, can we "
        "review it together Thursday?\"",
        "Ask: \"Besides you, who signs off on the renewal, and what do they need "
        "to see?\"",
    ],
    "positive": [
        "Ask: \"Great. Shall I send the one-year renewal at that rate so you can "
        "compare it side by side?\"",
        "Ask: \"What would stop you from renewing with us this quarter?\"",
    ],
    "fallback": [
        "Ask: \"Before your renewal, how has the service been for your team this "
        "year?\"",
        "Ask: \"What would you need from us to renew without going out to bid?\"",
        "Ask: \"What matters most in this decision: price, support, or "
        "flexibility?\"",
    ],
}
