import asyncio
import json
import re
import subprocess
import unicodedata
from pathlib import Path

import edge_tts

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
AUDIO_TMP = ASSETS / "tmp_audio"


def normalize(s: str) -> str:
    s = s.lower().strip()
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9,\s-]", "", s)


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


def build_subtitles(words, scene_start: float, scene_dur: float, max_words: int = 8):
    if not words:
        return []
    subs = []
    for i in range(0, len(words), max_words):
        chunk = words[i : i + max_words]
        s = scene_start + chunk[0]["start"]
        e = scene_start + chunk[-1]["end"]
        if e - s < 0.4:
            e = min(scene_start + scene_dur, s + 0.6)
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
        if len(pat_tokens) > 1:
            for i in range(len(words) - len(pat_tokens) + 1):
                window = " ".join(words[i + k]["norm"] for k in range(len(pat_tokens)))
                if pat in window:
                    return round(scene_start + words[i]["start"], 3)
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
    """Synthesize a clean, subtle modern explainer ambient bed via FFmpeg."""
    dur = max(5.0, total_duration)
    fade_out_start = max(0.5, dur - 2.8)
    # Soft harmonic pad (C2=65.41, G2=98.0, C3=130.81, E3=164.81) + light warm pulse (1.5 Hz)
    expr = (
        "0.22*sin(2*PI*65.41*t)"
        "+0.14*sin(2*PI*98.00*t)"
        "+0.10*sin(2*PI*130.81*t)"
        "+0.06*sin(2*PI*164.81*t)*(0.5+0.5*sin(2*PI*0.2*t))"
        "+0.09*sin(2*PI*98.00*t)*(0.5+0.5*sin(2*PI*1.5*t))^4"
    )
    af = (
        f"lowpass=f=700,"
        f"volume=0.80,"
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
    print(f"[MUSIC] Generated modern explainer ambient bed ({dur:.1f}s)")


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
            "[1:a]volume=0.11,aresample=44100[m];"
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
    new_html, count = re.subn(r'data-duration="[^"]*"', f'data-duration="{dur_str}"', html)
    index_path.write_text(new_html, encoding="utf-8")
    print(f"[PATCH] Updated {count} data-duration attributes in index.html -> {dur_str}s")


async def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    AUDIO_TMP.mkdir(parents=True, exist_ok=True)

    script_data = json.loads((ROOT / "script.json").read_text(encoding="utf-8"))
    voice = script_data.get("voice", "fr-FR-HenriNeural")
    rate = script_data.get("rate", "+3%")
    gap_seconds = float(script_data.get("gap_seconds", 0.45))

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
            "theme": scene.get("theme", "dark"),
            "start": start,
            "end": end,
            "duration": round(dur, 3),
        }

        all_subs.extend(build_subtitles(words, start, dur, max_words=8))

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

    total_duration = round(cursor + 1.8, 2)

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

    music_wav = AUDIO_TMP / "music_bg.wav"
    final_voice = ASSETS / "voice.mp3"
    try:
        generate_bg_music(total_duration, music_wav)
        mix_voice_and_music(raw_voice, music_wav, final_voice)
    except Exception as e:
        print(f"[MUSIC] WARNING: Music mix failed ({e}), using raw voice.")
        final_voice.write_bytes(raw_voice.read_bytes())

    timings = {
        "totalDuration": total_duration,
        "scenes": scenes_meta,
        "subtitles": all_subs,
        "cues": all_cues,
    }
    timings_js = f"window.TIMINGS = {json.dumps(timings, ensure_ascii=False, indent=2)};\n"
    (ASSETS / "timings.js").write_text(timings_js, encoding="utf-8")
    print(f"[TIMINGS] Wrote assets/timings.js (totalDuration={total_duration:.2f}s, {len(all_subs)} subs, {len(all_cues)} cues)")

    patch_index_html_durations(total_duration)


if __name__ == "__main__":
    asyncio.run(main())
