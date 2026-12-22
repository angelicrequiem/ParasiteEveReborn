# PE Enhancements: AI Voice Packs (`pe_voices`)

Adds character-acted AI voice acting to **Parasite Eve PC** (`khasinski/parasite-eve-pc`), giving every speaking character and PE Phone Calls caller a distinct voice, personality, and audio treatment (telephone bandpass, radio crackle, Eve's ethereal resonance, Maya's ghost echo, Carnegie Hall opera reverb).

## What's Included

1. **In-Game C Mod (`mods/pe_voices/`)**:
   - Hooks `PE_HOOK_TEXT_PAGE` (room message bank CRC32 + page ID) and `PE_HOOK_TEXTBOXES` (tracks `0xF8` `{wait}` sub-pages and textbox closure).
   - Hooks `pe_phone` via `"phone.call_page"` and `"phone.call_ended"` so PE Phone Calls are voiced too.
   - Plays `.wav` clips (16-bit PCM or compact 4-bit IMA ADPCM) from either an unzipped `voices/<pack>/` folder or a single-file `<pack>.pevoice` (`.zip`) archive via SDL3's dedicated audio stream.
   - Managed in-game via **F1 → PE Enhancements → Voices** (Voice pack selector, Volume %, Stop on advance/close, Phone call voices toggle, Test voice button, live status).
   - Cosmetic-only: runs even when **All mods** is off (like Language packs and Font), unless turned off in **Manage mods** or set to **Off**.

2. **Voice Pack Generator (`tools/pe_voices/`)**:
   - `extract_dialogue.py` — Extracts all ~1,780 character dialogue segments from your own Parasite Eve USA Disc 1 & Disc 2 images plus all ~320 PE Phone Calls lines (skipping UI prompts and environmental inspections).
   - `characters.json` — Personality & casting profiles for all 47+ game speakers and Phone Calls callers.
   - `tts_backends.py` — Pluggable TTS engines:
     - **`kokoro`** *(default)*: local open-source **Kokoro-82M ONNX** (fast on CPU / AMD GPUs, supports weighted voice blending for 47+ unique character voices).
     - **`piper`**: local Piper ONNX CLI.
     - **`openai`**: OpenAI `gpt-4o-mini-tts` (uses character `personality` + per-line emotion prompts directly).
     - **`gemini`**: Google Gemini TTS API (uses character `personality` + acting direction).
     - **`elevenlabs`**: ElevenLabs API.
     - **`sapi`**: built-in Windows SAPI5 (offline smoke test).
   - `audio_fx.py` — Pure-Python/NumPy loudness normalization, pitch shifting, phone/radio/ethereal/ghost/hall FX, and compact 4-bit IMA ADPCM WAV compression (~4× smaller than PCM16).
   - `build_pack.py` — End-to-end builder with incremental SHA-256 caching, resume support, `.pevoice` zip packaging, and direct installation.

## Quick Start

### 1. Install Python dependencies (for local Kokoro ONNX)
```powershell
pip install kokoro-onnx onnxruntime numpy
```

### 2. Generate a quick sample pack (Carnegie Hall opening)
```powershell
python tools\pe_voices\build_pack.py `
  --disc "H:\LaunchBox\Games\Sony Playstation\Parasite Eve (USA) (Disc 1).cue" `
         "H:\LaunchBox\Games\Sony Playstation\Parasite Eve (USA) (Disc 2).cue" `
  --bank M001 --limit 30 --format both `
  --out "..\pe-voice-pack\out" `
  --install-to "C:\Recomp Library\parasite-eve-pc\voices"
```

### 3. Generate the full game voice pack (all dialogue + phone calls)
```powershell
python tools\pe_voices\build_pack.py `
  --disc "H:\LaunchBox\Games\Sony Playstation\Parasite Eve (USA) (Disc 1).cue" `
         "H:\LaunchBox\Games\Sony Playstation\Parasite Eve (USA) (Disc 2).cue" `
  --codec adpcm --format zip `
  --out "..\pe-voice-pack\out" `
  --install-to "C:\Recomp Library\parasite-eve-pc\voices"
```
> Re-running `build_pack.py` automatically skips already-generated clips (via `.build_cache.json`) and only regenerates lines whose text or character profile changed.

### 4. Play in-game
1. Launch your `parasite-eve-pc.exe` built with `-DPE_MODS=ON`.
2. Press **F1 → PE Enhancements → Voices**.
3. Pick your pack under **Voice pack** (or press **Test voice** to preview immediately).

## Voice Pack Format (`.pevoice` or folder)
```
voices/pe1-ai-en.pevoice (standard ZIP) or voices/pe1-ai-en/
├── pack.json
└── clips/
    ├── dlg/<BANK_KEY>/<PAGE_03d>_<SEG_02d>.wav   # e.g. clips/dlg/M001/010_00.wav
    └── phone/<PACK>/<CALL>/<LINE_02d>.wav        # e.g. clips/phone/pe1/hall_report/00.wav
```
