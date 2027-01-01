# ADR 0010: An AI judge decides what is worth sending

**Date:** 2026-12-22
**Status:** Accepted. Rom approved the plan on 2026-12-22. Amended 2027-01-01: the Gemini provider, key and off switch named below are replaced (see the last section). Supersedes "no LLM in selection" of ADR 0007, "Grove never chooses" of ADR 0008 for selection (Grove still only writes), and the scope rule of ADR 0009 while the judge is on.

## Context

The hype score answers "what is getting stars?". The digest should answer "what is worth knowing today?". On 2026-12-22 the keyword scope rule dropped openai/math, MiniMax-AI/MFlashKV and unclebob/ub-mode, whose About lines are empty, and career-ops for the word "interview". The day before, it had let an Xbox compatibility layer into the message because its README says "developer" and "SDK". No keyword list fixes both sides.

## Decision

- **Judge:** `_shared/value_judge.py` sends each item's own public text to `gemini-4-hydrogen` and gets back whether it is relevant, 1 to 5 for useful, new, tryable and substance, and a one-line reason. It never sees stars, points or votes.
- **Code decides what scores mean:** value is `(2·useful + 2·new + tryable + substance) / 6`. An item is worth sending when it is relevant with a value of at least `MIN_VALUE`. Repos and gems rank by `value + HYPE_WEIGHT × hype score`, other kinds by value, items past their engagement floor first.
- **Radar:** repos already sent or inside the cooldown are skipped first. The judge then reads the 150 strongest of the rest by hype, before the 10-post cap.
- **Digest:** every candidate past the floors, memory, content and verdict rules is judged, in every slot. A video needs only to be relevant, since its stored text is a byline.
- **Hard rules stay in code:** sexual content in every slot, awesome-* lists, the farm check, star and engagement floors, the 30-day memory. No judgement overrides them.
- **Reddit:** a thread that links an article may take a slot once judged. Before, a thread needed 200 characters of its own text or a GitHub link, so news threads never qualified.
- **Findarepo:** its public daily list (`findarepo.com/data/trending.json`) is a backup discovery route, mainly for fast risers over a year old. Only repo names are used, and every number is measured here. Failing, it costs nothing else.
- **Failure:** with no `GEMINI_API_KEY`, when Gemini judges under half of the items within 180 seconds, or when nothing it chose can go out, the word rules and the old order decide and the digest still goes out, stored with `judged: false`. An item Gemini cannot read is asked about once more, then left to the word rules at the lowest passing value.
- **Untrusted text:** items are sent as JSON data under a system instruction that says so, the reply is schema-bound, and out-of-range scores are discarded.
- **Reasons stay private:** scores and reasons are stored on the digest document beside `items`, because the public API serves `items` as stored. The Actions log is public too, so it carries scores and never reasons.

## Consequences

- Selection is no longer fully reproducible. At temperature 0, repeat runs on 40 items gave the same relevance on 40 of 40 and on 39 of 40; a value can still move.
- Two judgements of one repo on the same day (radar, then digest) can differ. The digest's stands.
- Public project text goes to Google. Community messages never do: `@community-radar` is outside the daily digest.
- Removing the secret switches the judge off without a release.

## Known gaps

- A thread that links an article is judged on its title and link; the article is not read.
- Topics that appear across several sources are not grouped yet.

## Amendment 2027-01-01: the judge uses the agents' provider

The judge judged 0 items on every production run from 12-23: the Google account had passed its spending cap (429), and the key was later invalid. It now sends the same instructions to the provider and model in `GROVE_*` (`deepseek/deepseek-v4.1-flash` on OpenScale), as a `json_schema` chat completion. `GEMINI_API_KEY` is no longer read.

- On the 40 candidates of 12-22, DeepSeek agreed with the stored Gemini answers on send or skip for 37 of 40 and 38 of 40 in two runs, and on relevance for 38 of 40.
- Public project text now goes to OpenScale and DeepSeek instead of Google.
- There is no separate off switch. The word rules still take over when the judge fails.

## Amendment 2027-01-01: judged threads with no text of their own

The Reddit endpoint returns no outbound link, and many of the biggest news threads have no body, so the content rule dropped them however the judge scored them.

- A Reddit thread with neither 200 characters of its own text nor a GitHub link may now take a slot when the judge finds it worth sending. Without the judge it still does not. The engagement floors and the 30-day memory are unchanged.
- The judge and Grove see its headline and whatever short text it has. When Grove's sentence fails the grounding check, the headline stands in as the `what`, except for a thread that links an article, which behaves as before. A headline cut to length ends in an ellipsis, and one that reads as a link or markup (a name like `Z.ai`) stands in for nothing.
- The headline is a Reddit user's claim, and nothing checks it against a source.
- With no link, an image or video post can no longer be told apart from a text post; the judge alone keeps memes out.
