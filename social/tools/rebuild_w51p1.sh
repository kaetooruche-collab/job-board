#!/usr/bin/env bash
# Rebuild the week-3 Daniel video (w51-p1, "Hundreds of applications. Nothing back.") with board footage filmed on the
# day before posting, so the cards on screen are live, open and say the right "Posted ..." age. Free: Daniel's render
# and voice are reused (social/video-briefs/assets/w51-p1/presenter.mp4).
#
#   bash social/tools/rebuild_w51p1.sh <output dir>      e.g. social/output/2026-12-17/w51-p1
#
# Refuses (exit 1) if any card filmed fails the employer-data check or the open check: then the post is skipped.
set -euo pipefail
OUT="${1:?output dir}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$ROOT"
A=social/video-briefs/assets/w51-p1
T="$(mktemp -d)"
mkdir -p "$OUT"
node social/tools/record-board-footage.js --out "$T/foot" --seconds 12 --scroll
FPS=$(python3 -c "import json;print(json.load(open('$T/foot/meta.json'))['fps'])")
ffmpeg -loglevel error -y -framerate "$FPS" -i "$T/foot/frames/f%05d.jpg" -vf "scale=1080:1920,format=yuv420p" -c:v libx264 "$T/board.mp4"
python3 - "$T" "$OUT" <<'PY'
import json, sys, urllib.request
t, out = sys.argv[1], sys.argv[2]
feed = json.load(urllib.request.urlopen("https://yirehcareers.vercel.app/jobs.json"))
jobs = feed["jobs"] if isinstance(feed, dict) else feed
by = {j["sourceUrl"]: j for j in jobs}
m = json.load(open(f"{t}/foot/meta.json"))
shown = [c for c in m.get("cards_shown", []) if c.get("link")]
if m.get("last_card", {}).get("link"):
    shown.append(m["last_card"])
shown = list({c["link"]: c for c in shown}.values())
missing = [c["link"] for c in shown if c["link"] not in by]
if missing:
    sys.exit(f"REFUSED: filmed cards not in today's feed {missing}")
json.dump({"jobs": [by[c["link"]] for c in shown], "footage": "rebuild_w51p1.sh"}, open(f"{out}/manifest.json", "w"), indent=2)
print(len(shown), "cards filmed")
PY
python3 social/tools/verify_source.py "$OUT/manifest.json"
node social/tools/verify-open.js "$OUT/manifest.json"
# cards from about 6 s (as the narration says the role is fresh) to 18 s; the end card takes the last 2.2 s
python3 social/tools/compose_video.py --presenter $A/presenter.mp4 --script $A/script.txt --out "$OUT/video.mp4" \
  --broll "6.0:18.0:$T/board.mp4" \
  --emph "fresh,posted,still,feed" --hook "Hundreds of applications. Nothing back." --endcard
rm -f "$OUT/video.captions.ass"
python3 social/tools/voice_qc.py "$OUT/video.mp4" --script $A/script.txt
echo "Rebuilt $OUT/video.mp4 with today's board. Inspect frames before scheduling."
