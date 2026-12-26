# Conversion formats scan (14 Dec 2026)

**Question (KT, 14 Dec 2026):** What is the fastest route to conversion (board visits, free CV-check requests, WhatsApp orders), and which job-search / remote-work formats are working now on TikTok, Instagram Reels and Facebook?

**LIMIT, read first.** This scan is PARTIAL. The Firecrawl account ran out of credits after two web searches (Oriane/ScrapeCreators view-count pulls refused, HTTP 402; refresh in about 22 h). So the last-60-days examples below are the ones I verified on 9 Dec (still inside 60 days; read from the Oriane index then) plus two search excerpts from today with no numbers. I found 7 examples with numbers, not 8-12. Nothing was watched. **Re-run the Oriane pulls after the credit refresh before building on this.** No format has guaranteed conversion.

Labels: [Observed] public numbers seen · [Reported] excerpt/secondary · [Opinion/Hypothesis]. Tiers per `2026-11-27-question-bank-and-sources.md`.

## 1. Our numbers (Tier 1; `social/reviews/2026-12-11.md`, `social/post-log.csv`, `2026-12-09-growth-reevaluation.md`)
1. TikTok is the only channel with distribution: 400-450 views on 4 of 6 posts (449, 408, 402, 453); others 2 and 132.
2. Average watch 0.9-3.1 s (best: 9 Dec scam video, 3.06 s, 453 views); most 1.7-1.9 s.
3. Instagram 0-27 views a post; Facebook 0-16 impressions; 0 clicks, 0 comments across all posts.
4. GoatCounter 4-11 Dec: 32 board views, 22 tagged facebook (w49-p2 4, w49-p7 2, fb-remote-work-groups 2); none attributed to TikTok or Instagram (bio links untagged), so TikTok's click-through is unknown.
5. No free-check request data in the logs; the 12 Dec free-check post (w50-p3) has no metrics yet.
6. Hooks so far are abstract (no role, employer, country or pay in the first words); see 9 Dec diagnosis.

## 2. Examples (all external; Tier 5)
| # | Account, URL, date | Numbers | Format / hook | CTA mechanism | Tier |
|---|---|---|---|---|---|
| 1 | @skysociety.co, https://www.tiktok.com/@skysociety.co/video/7698408288165039374, 19 Oct | 137,300 views, 9,787 likes, 1,438 shares, 41 s; account median ~8,075 over 20 posts | "Marketing jobs hiring, remote edition"; named employer at 2.6 s; audience named | Board mentioned at the end | Observed |
| 2 | @remoteworkwithceri, .../video/7693629383306677526, 6 Oct | 67,200 views, 76 s | "three full-time remote jobs you can apply for today", text "3 F-T REMOTE JOBS" | Role, employer, pay, links in caption | Observed |
| 3 | @bossfromhome1, .../video/7688003255946710303, 21 Sep | 200,400 views (range 6k-210k) | Caption hook: employer, pay, "entry-level", eligibility warning | Single-job explainer | Observed |
| 4 | @chy.egesimba, https://www.instagram.com/p/DgfkYf1hxuY/, 3 Dec | 6,059 views, 129 likes, 153 comments | "Looking for remote jobs from Nigeria?", flag in caption | **Comment-keyword "JOBS"** | Observed |
| 5 | @vanya_goel05, https://www.instagram.com/reel/DgAFImGKFFD/, 21 Nov | 8,792 plays, 114 likes, 26 comments | "Still struggling to find remote jobs?" + list of 30 platforms | List | Observed |
| 6 | @preshdevvv, .../video/7647943957674069256, 5 Jun (outside 60 d) | 2,588 views, 202 likes, 23 shares | Photo carousel "Job boards in Nigeria" | Save/share | Observed |
| 7 | @itsmorgansanner, 7 Dec (three same-caption posts) | 88,600 / 26,600 / 1,111 | "Please stop typing 'remote' into Indeed" | Same message, huge variance | Observed |
| 8 | Instagram reel https://www.instagram.com/reel/DcqH5XcDYea/ (today's search) | no numbers, date unknown | "Comment 'resume' and I'll send you the viral resume template" | Comment-to-get | Reported (excerpt) |
| 9 | padho_with_pr (Instagram, vacancy reels) | excerpt shows "1.1M", metric and date unverified | "Comment Job or send me this reel in DM" | Comment / DM | Reported (excerpt) |

Also seen: a coach reel "Comment LINKEDIN to book a 15 minute call" (no numbers). Facebook-group posting, WhatsApp channel: no public numbers found; mechanics only (9 Dec note, section 3.2).

**Expected range (the only evidence):** small job accounts 275-644 views a post at about 17k followers (@remotekynurse); consistent mid accounts median ~8k; outliers 100k+. Our 400-450 is the floor, not a defect. Same template varies 1,111 to 88,600, so many distinct attempts beat one polished one. **No evidence ties any format to clicks, CV-check requests or orders.**

## 3. Top 5 formats for Yireh
**A. "3 real listings, country first" video (examples 1-3).** Use: live feed (`feed.py`), card on screen at 0 s, "Three remote <role> jobs open to people in <country>", board named once at the end. Adapt: structure and hook pattern only; our own cards and words. Conflicts: every item must match its card; no hiring-system names; no "you can get this job". Need from KT: tagged bio links, label setting on AI presenters (or use screen-led, no presenter).

**B. Eligibility-question hook ("Can I apply from here?")** (audience comments on 1-3). Use: "type where you live" becomes the answer shown, not the pitch. Conflicts: no worldwide claim (35 of 1,987 on 9 Dec; re-measure). Need: nothing.

**C. Comment-keyword to receive (examples 4, 8, 9).** Observed to drive comments (153 on #4). Our constraint: we cannot reply, and "DM me" is banned. Only a one-word answer prompt ("Which country?") is safe; a keyword-to-get-links flow needs a reply mechanism or a Meta automation tool, plus consent and privacy review. Do not use until KT decides. Need: KT decision.

**D. Free CV-check offer post (w50-p3 exists).** Pair with a real hook ("what recruiters skim"), CTA to the tagged free-check page, not DM. Conflicts: no "guaranteed"; one per person; CV by email. Need: free-check page UTM, any 14-Dec-onward form count.

**E. Facebook groups + WhatsApp Channel job drops.** Only door with measured visits (22 of 32). One real job per post, card image, disclose it is our board, read each group's pinned rules (self-promo days). Channel is broadcast-only, which fits no-reply. Need: KT posts by hand, channel created, list of groups that allow job posts.

## Use in content
- Hook: "Three remote <role> jobs open to people in <country>" with the card on screen.
- Fact: today's country count from `feed.py` (re-measure).
- Myth: "Remote means anywhere."
- Test: country-first vs generic, same template, judged on 3-second hold.

## Don't claim
- Any conversion rate, or that a format "works" for us; no data.
- Views of examples 8 and 9 (excerpt only).
- Competitor wording, footage or captions copied; "comment for links", "DM me", "guaranteed".
