---
name: social-daily-publish
description: Daily runbook for the Yireh Careers social agency - on a posting day, re-measure numbers, re-open featured roles, re-render, and schedule that day's posts in Buffer through the publishing gate. Use when a scheduled daily session fires, or when KT says "schedule today's posts".
---

# Daily publish (posting days: Tue to Sat and Mon; no Sunday)

The gate decides; this session does not override it. Read `social/state.json` first.

1. **Today's posts.** Find today's date in `social/calendar/*.posts.json`. None? Stop quietly.
2. **Mode.** `drafts-only` or `hold`: stop and say so in one line. KT's "no" for the week: stop. KT's yes: continue. No answer and the deadline (23:00 Istanbul on the Wednesday before the week starts; weeks run Thursday to Wednesday since 3 Dec 2026) has passed: **backup** — run `python3 social/tools/backup.py <posts.json> --date <today>` first; it swaps unapproved posts for KT-approved ones of the same series or holds them. Say in the report which posts ran as backups and which were held. Before the deadline with no answer: stop and remind KT once.
3. **Fresh numbers and roles** (CLAUDE.md: numbers measured on the post day; roles re-opened that day):
   - `curl -s https://yirehcareers.vercel.app/jobs.json -o <scratchpad>/jobs.json`
   - Set each post's `measured_on` to today. Re-render: `python3 social/tools/render_posts.py <posts.json> --feed <scratchpad>/jobs.json --only <post id>` then `node social/tools/shoot.js <dir>`.
   - `node social/tools/verify-open.js <dir>/manifest.json`. A failure: add the job to `social/data/exclude_jobs.json` and `social/board-issues.md`, re-render, verify again. Two failures in a row: skip the post, tell KT.
   - Format plan (on since 27 Nov): Friday's single role goes out as a video: `python3 social/tools/slides_to_video.py <dir>` after rendering. The gate adds a tagged board link to Facebook captions and an Instagram Story (slide 1 + link sticker, 30 minutes after the post) on roles-carousel days.
   - Weekly video with a presenter: rendered in the Monday run after KT's yes; download the finished MP4 into the post's output folder as `video.mp4`. If today's or tomorrow's presenter video is still missing and its render is approved: render and compose it now (social-weekly-plan step 3, "After KT's yes"); if it can't be finished by the post time, use the free version. Week approved but no yes on the render estimate: make the free version: `python3 social/tools/free_video.py <posts.json> <post id>` (approved on-screen lines as slides, live-board footage in the middle, today's number refreshed, AI flags cleared). Week not approved: the backup applies.
   - A post with a `rebuild` command (for example Zee's board demo): run it first. It re-films the board and rebuilds the video from today's cards (free). If it refuses, skip the post and send KT one PushNotification.
4. **Check.** `python3 social/tools/check_post.py <posts.json> --mode schedule` must show 0 blocked for today's posts.
5. **Publish media.** First `python3 social/tools/buffer_payloads.py <posts.json> --date <today> --dry-run` (it makes the Story image and catches rule problems early), then commit and push the new images and story.jpg (Buffer fetches them from raw.githubusercontent.com).
6. **Gate.** `python3 social/tools/buffer_payloads.py <posts.json> --date <today>`. "Not publicly reachable yet" right after a push is GitHub's file cache (new files can show 404 for a few minutes): wait 5 minutes and retry, up to 4 times. Any other refusal: report the reason and stop. Never edit the gate, the state file or a post to get past a refusal (KT changes state; the post gets fixed properly).
7. **Schedule.** For each payload, call Buffer `create_post` with exactly those fields (drop the keys starting with `_`). Call `get_account` first for the organisation and current time; the gate already converted `dueAt` to the account's time zone.
8. **Record.** `python3 social/tools/buffer_payloads.py <posts.json> --record <post id>:<platform>:<buffer id>` for each, then commit `social/post-log.csv`.
9. **Report** one line per post: scheduled for when, on which platforms, Buffer id. Any refusal or skipped post: also send one PushNotification to KT saying which post and why (they may not open the session).

## Look-ahead (KT, 3 Dec 2026: "I don't want to be limited by you going offline"; a session or tokens can end at any time)
- After today's posts are scheduled, also prepare and schedule **the next posting day's** posts (skip Sundays): run steps 3-8 for that date. The gate allows posts that show live board facts (featured roles or dated numbers) at most **one day** before their post day, with numbers measured and roles re-opened **today**; their captions must not say "today". Check the dates on the slides stay true (they say when the board was counted).
- Posts with **no live facts** (scam tips, region explainers, tips, the CV-check post, presenter videos without job cards) may be scheduled further ahead whenever Buffer's cap allows. Buffer's plan shows `scheduledPosts: 10`; count what is scheduled first (`list_posts` status scheduled) and never fill more than 8, so the next day's run always has room. A refusal from Buffer for the cap: stop scheduling further ahead and say so.
- A post whose day has passed without being scheduled (the session was down): report it to KT; never backfill it by publishing now, and never move a later post earlier. Ask KT how to re-slot.
- A post that already exists in Buffer (check `post-log.csv` and `list_posts`) is never created twice.

Never: reply to comments or DMs (KT's), spend BHuman credits beyond `bhuman_monthly_credit_budget`, publish "now" instead of scheduling, or post to a channel not listed in the agency skill.

After publishing or logging results, run `python3 social/tools/catalog.py` and commit `social/CATALOG.*`.
