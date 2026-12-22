# ADR 0009: Discovery combines Trending and search, and unfeatured repos re-enter

**Date:** 2026-12-20
**Status:** Accepted. Supersedes the "REST search only when Trending fails" part of ADR 0007 and the 2-item top-up of ADR 0008. Selection superseded in part by ADR 0010.

## Context

Launches with tens of thousands of stars were missing while Trending was healthy. A repo that was posted but did not fit that day's digest could not compete again inside the 14-day republish cooldown.

## Decision

- **Discovery:** every run reads the trending pages, one topic-independent search for repos created in the last 14 days with over 100 stars (first 100), the `ai`, `llm` and `agent` topic searches (90 days, first 30 each), and five topic-independent searches by creation age (14-30, 31-60, 61-90, 91-180 and 181-365 days, over 100 stars, first 100 each by stars): nine searches a run. One route failing leaves the others; all failing fails the run.
- **Lookup budget:** every trending repo gets a star-history lookup. The others are ordered by total stars over age in days, ties by slug. At scan start the radar reads GitHub's free `rate_limit` endpoint: with at least 4,000 core requests remaining, the first 700 get a lookup, otherwise 250, which fits the Actions token. An unreadable answer means 250. The chosen budget and the number beyond it are logged.
- **README reads:** the scope check reads at most eight READMEs at once and keeps repo order. HN calls stay one at a time, because HN refused parallel calls.
- **Editor keywords:** "visual studio code", "vscode" and "vs code" are shared keywords and count as one in a README, so VS Code themes and extensions are in scope. File managers, email clients and remote desktops are not.
- **Floor first:** star history is read before the README and HN. A repo under 100 stars this week is dropped there, since it cannot take a repo slot.
- **Lookup failures:** at most eight lookups run at once. Failures are tried once more, at most 50 of them, and what still fails is logged as excluded. Over half failing the first pass fails the batch. The digest shares this.
- **Scope:** topics or the About line naming one AI or dev-tools keyword keep a repo; a README alone needs two distinct ones, as a Show HN story does.
- **Sexual content:** a repo whose GitHub name, About line or topics use an explicit term never becomes a post or a digest item, unless it is a safety tool: a sexual term followed by detection, detector, classifier, moderation, filter or blocker (at most one word between) or preceded by a form of detect, classify, moderate, filter or block (at most two between). A pair negated by no, without, bypass, remove or disable does not count, and a safety word elsewhere means nothing. Plain "adult" and "uncensored" do not match. It applies to the radar scope check, both hidden-gems paths (breakout finalists are re-checked on GitHub before posting) and the digest's repo and gem candidates, on the live profile, or on the stored post text when the profile cannot be read.
- **Gem slot:** it needs a live total of at most 2,000 stars, when the total is known; above that the repo can still win a repo slot. Gems rank by the hype score on today's evidence. The API's `score` is still the post's stored `rankScore`.
- **No repeats:** a Reddit thread that links to a repo chosen for this digest, or featured in the last 30 days, takes no slot, and two threads linking one repo take one slot.
- **Ranking:** the hype score uses acceleration instead of a separate stars-today term, and caps HN.
- **Re-entry:** synced repo posts up to 7 days old that no digest has featured compete again on that day's star history. Nothing new is published from the digest.
- **Digest memory:** the 30-day memory is read twice at most. If both fail, no digest is generated or stored, the run fails and a later schedule tries again. @github-radar's scan logs it, skips no featured repo and keeps posting.
- **Stored numbers:** repo and gem blurbs are built by code from that day's evidence, not written by the model. A stored number that day cannot confirm is null.
- **Short days:** nothing below its floor tops the digest up. A gem needs 30 measured stars this week.

## Known gaps

- A repo older than 365 days is found only through Trending.
- Each search reads one page sorted by total stars, so a slow-starting repo can sit below the cut in its age window.
- A repo past the lookup budget is not measured that day. Without a token that leaves at least 4,000 requests, the budget is 250.
- Upstar and Trendshift are not automatic sources. Five of their visible in-scope repos were missed by discovery, gaining 345 to 1,242 stars that week; a larger budget does not close this. Both serve as a manual recall check. Upstar asks not to have its data copied in bulk or resold, and Trendshift lists API access in a paid plan (both read 2026-12-20). Reconsider if the operator permits it or the target includes repos gaining about 1,000 stars a week.
- Repos over the 10-post cap are logged, not stored, so they cannot re-enter.
- A repo whose only signal is one README keyword is missed, such as a compiler or a model repo with no topics. An off-topic repo whose README names two keywords passes.
- Reddit threads are not judged by the repo they link.
