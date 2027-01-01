# HypeRadar domain

HypeRadar finds what AI developers are hyping, and RomBot sends a once-a-day digest of it over WhatsApp. That daily digest is the product; the website is secondary.

## Terms

- **Trending repo**: a repo listed on a github.com/trending page (all languages, or a language page, daily or weekly) on the day it was parsed. Its **trending rank** is its position on that page that day. It is displayed, never scored.
- **Stars this week**: the sum of a repo's last 7 complete days in GitHub's `stargazers/history`, with the day in progress excluded. **Stars today** is the last complete day. The number GitHub prints on the trending page is kept only as a cross-check (`trending_snapshots`).
- **In scope**: a repo whose topics or About line name an AI or dev-tools keyword, or whose README names two. A repo its own name, About line or topics mark as sexual content is never posted or sent (ADR 0009).
- **Breakout**: an in-scope project with unusually strong recent adoption. A repo takes a repo slot only with at least 100 stars this week, and @github-radar posts no repo below that. Discovery is trending plus topic and creation-age searches (ADR 0009), with findarepo's daily list as a backup (ADR 0010). While the value judge is on, its relevance answer replaces "in scope" and "on topic" here and in Slot.
- **Hype score**: the score that measures how hard a repo is rising (ADR 0007, ADR 0009). It orders repo and gem candidates by itself when the value judge is off, and adds to their value when it is on (ADR 0010). It is built from stars this week, relative growth, acceleration and capped HN points, and applies to GitHub repos only.
- **Acceleration**: the latest complete day's stars against the daily pace of the days before it, counting only days the repo existed. Under 3 complete prior days, or with no known creation date, it is neutral.
- **Value judge**: the AI reader that decides whether an item is relevant to people who build with AI and worth sending, from the item's own public text and never its stars (ADR 0010). Its scores give the item's **value**, 1 to 5, where usefulness and novelty count double.
- **Word rules**: the keyword scope check that decides relevance only when the value judge is off or down, finds nothing worth sending, or could not read that item.
- **Re-entry**: a published repo no digest has featured competes again for 7 days, on that day's star history.
- **Momentum score**: hidden-gems' breakout-prediction score, built from star velocity and acceleration over tracked snapshots (ADR 0003). It is not the hype score. @github-radar stores its hype-derived post score (25 × hype, capped at 100) in `project.momentumScore` too, so the web feed orders its repos alongside hidden-gems'.
- **Slot**: a place in the daily digest reserved for one kind of item: up to 5 repos, then up to 2 hidden gems, 2 Reddit threads, 1 HN post and 1 video, 10 items at most (ADR 0008). Each kind is ranked only within its own kind, and an empty slot stays empty. A thin day stays short; nothing below its floor tops the digest up. A non-repo slot takes only an on-topic item with a believed verdict (not `inflated` or `cooling`) and, for a gem, Reddit and HN, a validated What. Every repo needs a What too. A repo slot takes a repo outside @github-radar only when it is on topic too.
- **Hidden gem**: a repo @hidden-gems found on its own GitHub scan, past its momentum and fake-star gates. It takes a gem slot only with at least 30 stars this week and, when the total is known, at most 2,000 stars, unless it already leads as a trending repo.
- **What**: one plain sentence (at most 25 words) saying what an item is. Every number and every content word in it appears in its sources (About line, README excerpt, topics or post body); anything else rejects it, and the item falls back to its cleaned About line. A Reddit thread with neither enough text of its own nor any link falls back to its headline instead.
- **Stat line**: an item's numbers (stars this week, trending rank, upvotes, points, views), taken only from evidence and never written by an LLM.
- **rankScore**: the web feed's ordering score. It does not order the digest.
- **digestScore**: the retired cross-kind digest score, replaced by slots.
