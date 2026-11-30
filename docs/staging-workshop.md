# The hybrid workshop (staging)

`/staging` is a version of the workshop where attendees rebuild **Sigmond** in four
hybrid versions: personality, then tools, then knowledge, then a state machine. It runs
beside the current workshop at `/`, so the two can be compared before anything replaces
the original.

## A/B testing

| | Current workshop | Staging |
|---|---|---|
| URL | `/` | `/staging` (noindex, unlinked) |
| Agents | `/agents/workshop/{hello,tool,skills,complete}` | `/agents/workshop/staging-{hello,tools,knowledge,complete,complete-video}` |
| Code | `experiences/workshop_steps/` | `experiences/workshop_staging/` |

Both pages are the same template (`templates/workshop.html`), so connecting a space,
browser calls, the step numbers and the post-prompt viewer behave the same. A banner
on `/staging` links back to `/`. Set `WORKSHOP_STAGING=0` to turn `/staging` off.

The step cards on `/staging` have no dedicated phone lines until you provision them
(`scripts/provision_workshop_lines.py --steps staging`). Browser calls and
"connect your own number" work without that.

## The four versions

1. **Hello** (`v1_hello.py`): a class, a prompt and a voice. The prompt sets personality.
2. **Tools** (`v2_tools.py`): live weather and `lookup_signalwire_fact`; facts live in code.
3. **Knowledge** (`v3_knowledge.py`): `datetime`, `math` and `native_vector_search`
   against Sigmond's search server (`SIGMOND_SEARCH_*` env vars).
4. **Complete** (`v4_complete.py`): contexts and steps. `pass_to_signalwire_team` moves
   the call to a gather step and `save_handoff` validates and stores the question.

The page's code panel shows each file's real source (`steps_meta.py` reads it), so
the code shown is always the code that runs.

## Where the knowledge comes from

- **The public docs.** `scripts/build_knowledge.py` turns
  [signalwire/docs](https://github.com/signalwire/docs) (the source of
  signalwire.com/docs) into `knowledge/signalwire_docs.jsonl.gz`, and records the
  docs commit in `knowledge/sources.json`. Every chunk keeps its public page URL.
- **Reviewed answers.** `knowledge/faq.json`: short, speakable answers to the common
  questions, each with the docs page it came from. Entries start as `draft`; set
  `status` to `reviewed` once someone at SignalWire has checked one. Pricing is
  `needs_review` and deliberately quotes no prices.

Search is plain BM25 (`knowledge/search.py`): no model download, about 1 ms per
query. Answers are gated on *coverage* (how much of the question's vocabulary the
match contains), which is what turns "banana bread recipe" away.

### Refreshing it

```bash
python scripts/build_knowledge.py          # latest docs
python scripts/eval_knowledge.py           # check retrieval did not regress
pytest tests/test_knowledge.py
```

Commit both files under `knowledge/`.

### Measuring it

`knowledge/eval_questions.json` holds questions attendees really ask, each with the
page that answers it, plus off-topic questions the guide must turn away.
`scripts/eval_knowledge.py` scores retrieval; `tests/test_knowledge.py` fails if it
regresses. At the docs commit in `sources.json`: hit@3 100%, hit@1 88%, off-topic
turned away 100%. **Every time a real caller stumps the guide, add that question.**

Retrieval is what this measures. Whether the model answers well from the excerpts
takes a call; `qa/converse/scenarios/workshop-guide-*.yaml` cover that with an LLM
judge.

## What the guide could not answer

Two kinds of rows land in the `guide_questions` table:

- `no_docs_match`: a docs search found nothing. This is the to-do list for the docs
  and the FAQ.
- `escalated`: a caller left a question for the SignalWire team, with their contact.

Read them at `/admin/api/guide-questions` (admin login; `?kind=escalated` or
`?kind=no_docs_match`). Set `GUIDE_ESCALATION_WEBHOOK` to a Slack incoming webhook
to get each escalation posted as it happens.

## Attendees' own agents

The same knowledge is served over HTTP in the protocol the SDK's
`native_vector_search` skill speaks, so an agent running anywhere can use it with no
extra code:

```python
self.add_skill("native_vector_search", {
    "remote_url": "https://tryit.signalwire.com/staging/knowledge",
    "index_name": "signalwire",
})
```

`/staging/knowledge/search` is public and rate-limited per IP.
