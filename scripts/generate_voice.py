import asyncio
import json
import os
import re
import subprocess
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

import edge_tts

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
IMAGES = ASSETS / "images"
AUDIO_TMP = ASSETS / "tmp_audio"

USER_AGENT = "MotionStudioHyperFrames/2.0 (https://github.com/Le-Pintcheur/motion-studio-hyperframes)"

WIKIMEDIA_CANDIDATES = {
    "messi": [
        "File:Lionel-Messi-Argentina-2022-FIFA-World-Cup (cropped).jpg",
        "File:Lionel Messi 20180626.jpg",
        "File:Lionel Messi WC2022.jpg",
    ],
    "cr7": [
        "File:Cristiano Ronaldo Portugal.jpg",
        "File:Cristiano Ronaldo 2018.jpg",
        "File:Cristiano Ronaldo playing for Al Nassr FC against Persepolis, September 2023 (cropped).jpg",
    ],
}


def normalize(s: str) -> str:
    s = s.lower().strip()
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9,\s-]", "", s)


def fetch_wikimedia_image(key: str, out_path: Path) -> bool:
    IMAGES.mkdir(parents=True, exist_ok=True)
    for title in WIKIMEDIA_CANDIDATES[key]:
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "titles": title,
                "prop": "imageinfo",
                "iiprop": "url",
                "iiurlwidth": "800",
                "format": "json",
            }
        )
        api_url = f"https://commons.wikimedia.org/w/api.php?{params}"
        try:
            req = urllib.request.Request(api_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            pages = data.get("query", {}).get("pages", {})
            for page in pages.values():
                info_list = page.get("imageinfo")
                if not info_list:
                    continue
                img_url = info_list[0].get("thumburl") or info_list[0].get("url")
                if not img_url:
                    continue
                img_req = urllib.request.Request(img_url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(img_req, timeout=25) as img_resp:
                    blob = img_resp.read()
                if len(blob) > 5000:
                    out_path.write_bytes(blob)
                    print(f"[IMAGE] Downloaded {key} -> {out_path.name} ({len(blob)//1024} KB) from {title}")
                    return True
        except Exception as e:
            print(f"[IMAGE] Retry {key} ({title}) failed: {e}")
    print(f"[IMAGE] WARNING: Could not download {key}, falling back to CSS avatar.")
    return False


def ffprobe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    )
    return float(out.decode("utf-8").strip())


async def synth_scene(text: str, voice: str, rate: str, out_mp3: Path):
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate)
    words = []
    with out_mp3.open("wb") as f:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                f.write(chunk["data"])
            elif ctype == "WordBoundary":
                offset_s = chunk.get("offset", 0) / 1e7
                dur_s = chunk.get("duration", 0) / 1e7
                w = chunk.get("text", "").strip()
                if w:
                    words.append(
                        {
                            "word": w,
                            "norm": normalize(w),
                            "start": round(offset_s, 3),
                            "end": round(offset_s + dur_s, 3),
                        }
                    )
    return words


def build_subtitles(words, scene_start: float, scene_dur: float, max_words: int = 6):
    if not words:
        return []
    subs = []
    for i in range(0, len(words), max_words):
        chunk = words[i : i + max_words]
        s = scene_start + chunk[0]["start"]
        e = scene_start + chunk[-1]["end"]
        if e - s < 0.35:
            e = min(scene_start + scene_dur, s + 0.55)
        subs.append(
            {
                "start": round(s, 3),
                "end": round(e, 3),
                "text": " ".join(w["word"] for w in chunk),
            }
        )
    return subs


def find_cue_time(words, patterns, scene_start: float, scene_dur: float, default_frac: float = 0.35) -> float:
    norm_patterns = [normalize(p) for p in patterns]
    for pat in norm_patterns:
        if not pat:
            continue
        pat_tokens = pat.split()
        # Multi-word match
        if len(pat_tokens) > 1:
            for i in range(len(words) - len(pat_tokens) + 1):
                window = " ".join(words[i + k]["norm"] for k in range(len(pat_tokens)))
                if pat in window:
                    return round(scene_start + words[i]["start"], 3)
        # Single-word match
        for w in words:
            if pat == w["norm"] or pat in w["norm"]:
                return round(scene_start + w["start"], 3)
    return round(scene_start + scene_dur * default_frac, 3)


def make_silence_mp3(duration: float, out_path: Path):
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=24000:cl=mono",
            "-t",
            f"{duration:.3f}",
            "-q:a",
            "9",
            str(out_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def generate_bg_music(total_duration: float, out_wav: Path):
    """Synthesize a sleek, subtle dark-pulse sports-documentary ambient bed via FFmpeg."""
    dur = max(5.0, total_duration)
    fade_out_start = max(0.5, dur - 2.6)
    # Warm minor drone (A1=55Hz, E2=82.41Hz, C3=130.81Hz, A2=110Hz) + subtle rhythmic pulse (~108 BPM = 1.8Hz)
    expr = (
        "0.28*sin(2*PI*55*t)"
        "+0.18*sin(2*PI*82.41*t)"
        "+0.12*sin(2*PI*110*t)"
        "+0.08*sin(2*PI*130.81*t)*sin(2*PI*0.25*t)"
        "+0.14*sin(2*PI*55*t)*(0.5+0.5*sin(2*PI*1.8*t))^4"
    )
    af = (
        f"lowpass=f=780,"
        f"volume=0.85,"
        f"afade=t=in:st=0:d=1.2,"
        f"afade=t=out:st={fade_out_start:.2f}:d=2.5"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc='{expr}':s=44100:d={dur:.2f}",
            "-af",
            af,
            str(out_wav),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(f"[MUSIC] Generated ambient sports pulse bed ({dur:.1f}s)")


def mix_voice_and_music(voice_mp3: Path, music_wav: Path, out_mp3: Path):
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(voice_mp3),
            "-i",
            str(music_wav),
            "-filter_complex",
            "[0:a]volume=1.0,aresample=44100[v];"
            "[1:a]volume=0.14,aresample=44100[m];"
            "[v][m]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            "alimiter=limit=0.95[out]",
            "-map",
            "[out]",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_mp3),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(f"[AUDIO] Mixed voice + background music -> {out_mp3.name}")


def patch_index_html_durations(total_duration: float):
    index_path = ROOT / "index.html"
    if not index_path.exists():
        print("[PATCH] WARNING: index.html not found!")
        return
    html = index_path.read_text(encoding="utf-8")
    dur_str = f"{total_duration:.2f}"
    # CRITICAL FIX: patch EVERY data-duration="..." attribute (not count=1) so NO clip disappears early!
    new_html, count = re.subn(r'data-duration="[^"]*"', f'data-duration="{dur_str}"', html)
    index_path.write_text(new_html, encoding="utf-8")
    print(f"[PATCH] Updated {count} data-duration attributes in index.html -> {dur_str}s")


async def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    AUDIO_TMP.mkdir(parents=True, exist_ok=True)

    # 1. Fetch real CC-licensed portraits of Messi and CR7
    has_messi = fetch_wikimedia_image("messi", IMAGES / "messi.jpg")
    has_cr7 = fetch_wikimedia_image("cr7", IMAGES / "cr7.jpg")

    # 2. Load script.json
    script_data = json.loads((ROOT / "script.json").read_text(encoding="utf-8"))
    voice = script_data.get("voice", "fr-FR-HenriNeural")
    rate = script_data.get("rate", "+4%")
    gap_seconds = float(script_data.get("gap_seconds", 0.4))

    gap_mp3 = AUDIO_TMP / "gap.mp3"
    make_silence_mp3(gap_seconds, gap_mp3)

    concat_list = []
    scenes_meta = {}
    all_subs = []
    all_cues = {}
    cursor = 0.0

    for idx, scene in enumerate(script_data["scenes"]):
        sid = scene["id"]
        scene_mp3 = AUDIO_TMP / f"{sid}.mp3"
        words = await synth_scene(scene["text"], voice, rate, scene_mp3)
        dur = ffprobe_duration(scene_mp3)
        start = round(cursor, 3)
        end = round(cursor + dur, 3)

        scenes_meta[sid] = {
            "id": sid,
            "title": scene.get("title", sid.upper()),
            "start": start,
            "end": end,
            "duration": round(dur, 3),
        }

        all_subs.extend(build_subtitles(words, start, dur, max_words=6))

        cue_defs = scene.get("cues", [])
        n_cues = max(1, len(cue_defs))
        for c_i, cdef in enumerate(cue_defs):
            cid = cdef["id"]
            default_frac = (c_i + 0.6) / (n_cues + 0.6)
            t = find_cue_time(words, cdef.get("match", []), start, dur, default_frac)
            all_cues[cid] = t
            print(f"[CUE] {sid}.{cid} = {t:.2f}s (scene {start:.2f}s..{end:.2f}s)")

        concat_list.append(scene_mp3)
        cursor += dur
        if idx < len(script_data["scenes"]) - 1:
            concat_list.append(gap_mp3)
            cursor += gap_seconds

    # Add 1.5s tail padding on video duration so verdict holds cleanly
    total_duration = round(cursor + 1.5, 2)

    # 3. Concat voice MP3s
    list_file = AUDIO_TMP / "concat.txt"
    list_file.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in concat_list),
        encoding="utf-8",
    )
    raw_voice = AUDIO_TMP / "voice_raw.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(raw_voice),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # 4. Generate subtle background music & mix
    music_wav = AUDIO_TMP / "music_bg.wav"
    final_voice = ASSETS / "voice.mp3"
    try:
        generate_bg_music(total_duration, music_wav)
        mix_voice_and_music(raw_voice, music_wav, final_voice)
    except Exception as e:
        print(f"[MUSIC] WARNING: Music mix failed ({e}), using raw voice.")
        final_voice.write_bytes(raw_voice.read_bytes())

    # 5. Export assets/timings.js
    timings = {
        "totalDuration": total_duration,
        "scenes": scenes_meta,
        "subtitles": all_subs,
        "cues": all_cues,
        "images": {
            "messi": "assets/images/messi.jpg" if has_messi else "",
            "cr7": "assets/images/cr7.jpg" if has_cr7 else "",
        },
    }
    timings_js = f"window.TIMINGS = {json.dumps(timings, ensure_ascii=False, indent=2)};\n"
    (ASSETS / "timings.js").write_text(timings_js, encoding="utf-8")
    print(f"[TIMINGS] Wrote assets/timings.js (totalDuration={total_duration:.2f}s, {len(all_subs)} subs, {len(all_cues)} cues)")

    # 6. Patch ALL data-duration attributes in index.html
    patch_index_html_durations(total_duration)


if __name__ == "__main__":
    asyncio.run(main())
