import asyncio
import json
import os
import edge_tts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(ROOT, "script.json")
OUT_DIR = os.path.join(ROOT, "assets")
OUT_MP3 = os.path.join(OUT_DIR, "voice.mp3")
OUT_JSON = os.path.join(OUT_DIR, "subtitles.json")


async def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(SCRIPT_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    voice = cfg.get("voice", "fr-FR-HenriNeural")
    rate = cfg.get("rate", "+0%")
    text = cfg["text"].strip()

    communicate = edge_tts.Communicate(text, voice=voice, rate=rate)
    words = []

    with open(OUT_MP3, "wb") as audio_file:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_file.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append({
                    "text": chunk["text"],
                    "start": round(chunk["offset"] / 10_000_000, 3),
                    "duration": round(chunk["duration"] / 10_000_000, 3),
                })

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump({"voice": voice, "text": text, "words": words}, f, ensure_ascii=False, indent=2)

    print(f"Generated {OUT_MP3} with {len(words)} word timings.")


if __name__ == "__main__":
    asyncio.run(main())
