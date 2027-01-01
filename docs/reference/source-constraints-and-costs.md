# Source Constraints and Run Budget

> Current code paths and known operational gates. Prices and quotas can change;
> verify them before presenting a cost forecast.

## Current source adapters

| Agent | Current source path | Per-run boundary |
| --- | --- | --- |
| `@github-radar` | GitHub REST search/details | Requires GitHub token for dependable rate limits |
| `@reddit-pulse` | 19 subreddits' top posts of the past day through Monid's free `sft /free/reddit/subreddit-posts`, one call each, then one retry pass over the failed ones (ADR 0006) | Requires `MONID_API_KEY`; $0 per run, 50 calls an hour and 200 a day per workspace, shared with Monid's other free social tools |
| `@youtube-trends` | YouTube Data API v3 (`channels.list` → `search.list` → `videos.list`) | Requires `YOUTUBE_API_KEY` secret |
| `@hidden-gems` | Show HN launches from the last 72 hours (Algolia `search_by_date`) and breakout repos; both at most 2,000 stars and never published by any agent; at most 5 candidates per run | HN is unauthenticated; GitHub token is preferred |
| `@weekly-digest` | Up to 15 distinct projects from synchronized source-agent posts in the last seven days | No external discovery source |

The adapters store the metric they actually observed. GitHub's stars/week value
is a lifetime average since repository creation, not recent velocity; sustained
growth requires six observations across five weeks. HN points remain HN points.
YouTube keeps total views plus the position within its specific YouTube search
query. Reddit keeps the upvotes and comment counts the subreddit feed shows.
None is converted into fake stars, a fabricated Google rank, or unobserved
Reddit votes/comments.

The weekly editor may connect themes and name projects, but it cannot introduce
engagement counts, rates, velocity, or sustained-growth claims. Readers are sent
to project dossiers for source-labeled measurements. Its rank is the average of
the included source-project momentum scores; editorial digest projects are
excluded so the wrapper cannot rank itself.

## Current execution cadence

The verified production control path is on-demand through the Port Workflow and
GitHub Actions. Repository scripts may support manual batch runs, but a scheduled
daily cron is not a current production claim.

GitHub's workflow serializes concurrent runs per selected agent and gives each
job a 30-minute timeout. Every package runs from its committed `uv.lock` with
`--frozen`.

## Known gate

Reddit needs `MONID_API_KEY`. Without it the run fails. When more than half of
the subreddits fail, or all of them come back empty, the run fails too, instead
of reporting a quiet day. A failed subreddit is fetched once more; a call Monid
refuses outright, or a rate limit, is not retried. Two runs inside one hour use
most of the 50-call hourly allowance.

## Cost discipline

- Bound discovery result counts before calling the model.
- Use MongoDB reads only for the weekly digest input.
- Keep agent runs operator-triggered until source quality and cost are measured.
- Treat LLM, Monid/TinyFish, Atlas, Port, GitHub Actions, and Vercel prices as live
  external facts; refresh them before recording exact numbers.
- A source failure must fail the run instead of silently publishing empty or
  synthetic evidence.
