import asyncio
import json
import os
import re
import subprocess
import edge_tts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(ROOT, "script.json")
OUT_DIR = os.path.join(ROOT, "assets")
TMP_DIR = os.path.join(OUT_DIR, "tmp")
OUT_MP3 = os.path.join(OUT_DIR, "voice.mp3")
OUT_TIMINGS = os.path.join(OUT_DIR, "timings.js")
INDEX_PATH = os.path.join(ROOT, "index.html")


def get_duration(path: str) -> float:
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", path
    ], text=True).strip()
    return float(out)


def make_silence(path: str, duration: float):
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r=24000:cl=mono",
        "-t", f"{duration:.3f}", "-q:a", "9", "-acodec", "libmp3lame", path
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def chunk_words(words, max_words=6):
    chunks = []
    cur = []
    for w in words:
        cur.append(w)
        if len(cur) >= max_words or w["text"].endswith((".", "!", "?", ":", ";")):
            chunks.append({
                "text": " ".join(x["text"] for x in cur),
                "start": cur[0]["start"],
                "end": cur[-1]["start"] + max(cur[-1]["duration"], 0.25)
            })
            cur = []
    if cur:
        chunks.append({
            "text": " ".join(x["text"] for x in cur),
            "start": cur[0]["start"],
            "end": cur[-1]["start"] + max(cur[-1]["duration"], 0.25)
        })
    return chunks


async def main():
    os.makedirs(TMP_DIR, exist_ok=True)
    with open(SCRIPT_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    voice = cfg.get("voice", "fr-FR-HenriNeural")
    rate = cfg.get("rate", "+5%")
    pause = float(cfg.get("pause_between_scenes", 0.35))
    scenes_cfg = cfg["scenes"]

    silence_path = os.path.join(TMP_DIR, "silence.mp3")
    make_silence(silence_path, pause)

    concat_list = []
    scene_timings = {}
    all_subs = []
    cursor = 0.0

    for i, sc in enumerate(scenes_cfg):
        sid = sc["id"]
        text = sc["text"].strip()
        mp3_path = os.path.join(TMP_DIR, f"{i:02d}_{sid}.mp3")

        comm = edge_tts.Communicate(text, voice=voice, rate=rate)
        words = []
        with open(mp3_path, "wb") as af:
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    af.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    words.append({
                        "text": chunk["text"],
                        "start": round(cursor + chunk["offset"] / 10_000_000, 3),
                        "duration": round(chunk["duration"] / 10_000_000, 3),
                    })

        dur = get_duration(mp3_path)
        scene_timings[sid] = {
            "start": round(cursor, 3),
            "duration": round(dur + pause, 3),
            "end": round(cursor + dur + pause, 3),
        }

        if not words:
            # Fallback even distribution if WordBoundary events are absent
            raw_tokens = text.split()
            step = dur / max(len(raw_tokens), 1)
            words = [
                {"text": t, "start": round(cursor + j * step, 3), "duration": round(step, 3)}
                for j, t in enumerate(raw_tokens)
            ]
        all_subs.extend(chunk_words(words, max_words=6))

        concat_list.append(mp3_path)
        concat_list.append(silence_path)
        cursor += dur + pause

    total_duration = round(cursor + 0.5, 2)

    # Concatenate into single clean voice.mp3
    list_file = os.path.join(TMP_DIR, "concat.txt")
    with open(list_file, "w", encoding="utf-8") as lf:
        for p in concat_list:
            lf.write(f"file '{p}'\n")

    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file,
        "-c:a", "libmp3lame", "-b:a", "128k", OUT_MP3
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # Write assets/timings.js for index.html
    payload = {
        "totalDuration": total_duration,
        "scenes": scene_timings,
        "subtitles": all_subs,
    }
    with open(OUT_TIMINGS, "w", encoding="utf-8") as tf:
        tf.write("window.__STUDIO_TIMINGS__ = " + json.dumps(payload, ensure_ascii=False, indent=2) + ";\n")

    # Patch data-duration on #root and <audio> inside index.html so HyperFrames renders exact length
    if os.path.exists(INDEX_PATH):
        with open(INDEX_PATH, "r", encoding="utf-8") as f:
            html = f.read()
        html = re.sub(
            r'(<div id="root"[^>]*data-duration=")[^"]*(")',
            rf'\g<1>{total_duration}\g<2>',
            html,
            count=1,
        )
        html = re.sub(
            r'(<audio[^>]*data-duration=")[^"]*(")',
            rf'\g<1>{total_duration}\g<2>',
            html,
            count=1,
        )
        with open(INDEX_PATH, "w", encoding="utf-8") as f:
            f.write(html)

    print(f"Done! Total video duration: {total_duration:.2f}s across {len(scenes_cfg)} scenes and {len(all_subs)} subtitle chunks.")


if __name__ == "__main__":
    asyncio.run(main())
