# YouTube video slot

Outcome: the channel list points at the right channels, and the publish gate sees every recent video, so the digest's video slot can fill.
Status: implemented; review pending. Checked on the working tree over 6f6d936.

## Documentation basis (read 2027-01-01)

| Question | Source | Rule and decision | Check |
|---|---|---|---|
| Is `forHandle` right, with or without `@`? | https://developers.google.com/youtube/v3/docs/channels/list | "can optionally begin with the `@` symbol"; returns "zero or more" channels. Keep the call; an unknown handle yields no items and stays silent. | passed: 22 handles resolve to the intended names (public channel pages); live API call pending |
| Can `videos.list` take all candidates? | https://developers.google.com/youtube/v3/docs/videos/list | "up to 50 IDs per request". The existing batching by 50 covers the larger, uncapped set. | passed: tests with a faked API; live call pending |
| Does removing the cap cost quota? | https://developers.google.com/youtube/v3/determine_quota_cost and /revision_history (2026-06-01) | `search.list` has its own 100-call daily bucket. Search calls depend on channels, not candidates; only `videos.list` calls grow. | passed: source read against the change; search calls = 22 channels |

Not stated by the docs read: the `search.list` `maxResults` range (unchanged at 20).
