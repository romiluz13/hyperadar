# YouTube video slot

Outcome: the channel list points at the right channels, and the publish gate sees every recent video, so the digest's video slot can fill.
Status: done. Merged as a88c662 (PR 41). Live run 53178628863: 179 candidates, 13 passed the gate, 13 posted, no channel fetch failures. A digest carrying one of them was not yet observed.

## Documentation basis (read 2027-01-01)

| Question | Source | Rule and decision | Check |
|---|---|---|---|
| Is `forHandle` right, with or without `@`? | https://developers.google.com/youtube/v3/docs/channels/list | "can optionally begin with the `@` symbol"; returns "zero or more" channels. Keep the call; an unknown handle yields no items and stays silent. | passed: 22 handles resolve to the intended names (public channel pages); names alone missed an empty `@HaykSimonyan`, replaced by `@hayk.simonyan` after its feed was read |
| Can `videos.list` take all candidates? | https://developers.google.com/youtube/v3/docs/videos/list | "up to 50 IDs per request". The existing batching by 50 covers the larger, uncapped set. | passed: tests with a faked API; passed in live run 53178628863 |
| Does removing the cap cost quota? | https://developers.google.com/youtube/v3/determine_quota_cost and /revision_history (2026-06-01) | `search.list` has its own 100-call daily bucket. Search calls depend on channels, not candidates; only `videos.list` calls grow. | passed: source read against the change; search calls = 22 channels |

`search.list` `maxResults` maximum is 50 (API discovery document, revision 20261222, https://www.googleapis.com/discovery/v1/apis/youtube/v3/rest). Each search now asks for 50.

Open: Shorts are candidates and enter the channel baselines; nothing filters them.
