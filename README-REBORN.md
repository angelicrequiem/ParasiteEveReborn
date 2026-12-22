# Parasite Eve Reborn

A definitive PC remaster fork built on top of [`khasinski/parasite-eve-pc`](https://github.com/khasinski/parasite-eve-pc) — adding full scene-directed AI voice acting, CLUT-aware HD UI & 3D model texture replacement, natural CGI-upscaled FMV auto-detection, cutscene performance optimizations, a built-in FPS counter toggle, and optional ReShade presets.

> **No game data or disc images are included.** Provide your own legally obtained *Parasite Eve (USA)* Disc 1 & Disc 2 images.

## Key Additions
- **AI Voice Acting Mod (`mods/pe_voices/`):**
  - Loads `.pevoice` voice packs directly in-game (tested with 2,233 scene-directed Gemini 3.8 lines across all English dialogue banks + PE Phone Calls).
  - Smooth **smart BGM ducking** (120 ms attack / 160 ms hold / 450 ms release).
  - **Location-aware room acoustics** (Off / Subtle / Strong early-reflection presets per room).
  - **One-click retake flagging** (`voice_retakes.txt`).
- **CLUT-Aware HD Texture Hook (`patches/psyz-reborn.patch`):**
  - Auto-enables `mods/hd_textures/model-index.bin` (falling back to `tim_hd/model-index.bin`) with exact `XXH3_64bits` pixel + CLUT matching.
  - Dual-plane material + RGB555 reference upload so both **textured polygons** (3D character/weapon models) and **textured sprites/rects** (UI, logos, `.TIM`s) preserve transparency, STP, and palette swaps.
- **HD FMV Cutscenes (`src/overlays/menu_memcard/video_frame.inc` + `patches/psyz-reborn.patch`):**
  - Auto-detects `fmv_hd/` beside `parasite-eve-pc.exe` (no `PE_FMV_DIR` env var needed).
  - Zero-copy RGBA32 WebP loading, bulk GPU upload `memcpy`, and a 1-frame async lookahead WebP pre-decode worker (`MoviePrefetchWorker`).
- **Cutscene Performance Optimizations (`patches/psyz-reborn.patch`):**
  - Per-page / per-CLUT-row VRAM revision counters, 512-bucket O(1) palette hash index, 1024-entry negative-result cache, and division-free RGB555 reference generation.
- **Built-in FPS Counter Toggle (`src/main/boot/settings_overlay.h`, `src/main/boot/main.c`):**
  - **Settings → Graphics → Show FPS** (`Off` / `On`), saved under `[interface] show_fps`.
- **Optional ReShade Presets (`shaders/`):**
  - `ParasiteEve-Cinematic.ini`, `ParasiteEve-CRT-Soft.ini`, `ParasiteEve-Clean-Sharp.ini`, plus `README-RESHADE.txt`.
- **Asset & Voice Tooling (`tools/pe_voices/`, `tools/pe_fmv/`, `tools/pe_assets/`):**
  - Pure-Python `.STR` FMV extractor & Real-ESRGAN Vulkan upscaler with Lanczos blend support.
  - Unified `.TIM` + `PE.IMG` `SceneAssetBlob` 3D model texture extractor and `PEDUCK01` `model-index.bin` builder (`xxh3_bridge.c`).
- **Windows Branding & Installer (`packaging/windows/`, `packaging/installer/`):**
  - Embedded mitochondria DNA icon (`parasite_eve.ico` / `parasite_eve.rc`) and Inno Setup 6 script (`parasite_eve_pc.iss`).

## Applying the PsyZ Patch
Because `third_party/psyz` is an upstream submodule, our GPU/FMV enhancements are tracked as `patches/psyz-reborn.patch`:

```bash
git submodule update --init --recursive
git -C third_party/psyz apply ../../patches/psyz-reborn.patch
```

## Building on Windows (MSYS2 UCRT64)
```powershell
$env:PATH = "C:\msys64\ucrt64\bin;" + $env:PATH
cmake --build build-ucrt64 --target parasite-eve-pc --parallel
```

## Credits
Built on [`khasinski/parasite-eve-pc`](https://github.com/khasinski/parasite-eve-pc) and PsyZ. All upstream copyrights and licenses remain intact.
