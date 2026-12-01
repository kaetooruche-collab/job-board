#!/usr/bin/env bash
# Rebuild V2 (screen-led board demo, Daniel's voiceover) with board footage filmed TODAY, so the cards on screen are
# open, verified and say the right "Posted ..." age. Free: reuses Daniel's narration (assets/v2/voiceover.mp3).
#
#   bash social/tools/rebuild_v2_voiced.sh <output dir>      e.g. social/output/2026-12-04/w49-p4
#
# Segments follow the voiceover's sentences (word timings measured 1 Dec 2026): slide 1 0-3.1 s, board 3.1-13.8,
# slide 2 13.8-21.3, slide 3 21.3-26.0, slide 4 26.0-30.4. Refuses (exit 1) if a filmed card fails a check.
set -euo pipefail
OUT="${1:?output dir}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$ROOT"
A=social/video-briefs/assets/v2
T="$(mktemp -d)"
mkdir -p "$OUT"
node social/tools/record-board-footage.js --out "$T/foot" --seconds 12.5 --scroll
FPS=$(python3 -c "import json;print(json.load(open('$T/foot/meta.json'))['fps'])")
ffmpeg -loglevel error -y -framerate "$FPS" -i "$T/foot/frames/f%05d.jpg" -vf "scale=1080:1920,format=yuv420p" -c:v libx264 "$T/board.mp4"
python3 - "$T" "$OUT" <<'EOF'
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
if missing or m.get("countries_visible_at_end"):
    sys.exit(f"REFUSED: filmed cards not in today's feed {missing} or a country on screen")
json.dump({"jobs": [by[c["link"]] for c in shown], "footage": "rebuild_v2_voiced.sh"}, open(f"{out}/manifest.json", "w"), indent=2)
print(len(shown), "cards filmed")
EOF
python3 social/tools/verify_source.py "$OUT/manifest.json"
node social/tools/verify-open.js "$OUT/manifest.json"
NAVY=$(grep -o 'NAVY *= *"[^"]*"' social/tools/slides_to_video.py | cut -d'"' -f2)
SL="scale=1080:1350,pad=1080:1920:0:285:color=$NAVY,setsar=1,fps=30,format=yuv420p"
ffmpeg -loglevel error -y \
  -loop 1 -t 3.1 -i $A/slides/01.jpg -ss 1.4 -t 10.7 -i "$T/board.mp4" -loop 1 -t 7.5 -i $A/slides/02.jpg \
  -loop 1 -t 4.7 -i $A/slides/03.jpg -loop 1 -t 4.4 -i $A/slides/04.jpg -i $A/voiceover.mp3 \
  -filter_complex "[0:v]$SL[a];[1:v]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=$NAVY,setsar=1,fps=30,format=yuv420p[b];[2:v]$SL[c];[3:v]$SL[d];[4:v]$SL[e];[a][b][c][d][e]concat=n=5:v=1[v];[5:a]loudnorm=I=-14:TP=-1.5:LRA=11,volume=1.9dB,aresample=44100,apad[au]" \
  -map "[v]" -map "[au]" -t 30.4 -c:v libx264 -crf 20 -pix_fmt yuv420p -c:a aac -b:a 128k -movflags +faststart "$OUT/video.mp4"
python3 social/tools/voice_qc.py "$OUT/video.mp4" --script $A/voiceover.txt
echo "Rebuilt $OUT/video.mp4 with today's board. Inspect frames before scheduling."
