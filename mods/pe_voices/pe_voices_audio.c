/* Dedicated SDL3 audio playback stream for PE Enhancements Voice Packs.
 * Uses SDL_LoadWAV_IO so both standard 16-bit PCM WAV and compact IMA/MS ADPCM WAV
 * clips decode cleanly with zero extra codec dependencies and automatic resampling.
 * Also applies optional warm, low-pass damped room acoustics at decode time so every
 * location (Sewers, Museum, Hospital, Carnegie Hall, etc.) feels grounded in-space. */
#include "pe_voices_audio.h"

#include <SDL3/SDL.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static SDL_AudioStream *s_stream;
static SDL_AudioSpec s_spec;
static Uint64 s_play_end_ms;

typedef struct RoomTap {
    float delay_ms;
    float gain;
} RoomTap;

typedef struct RoomProfile {
    float lp_hz;
    float tail_ms;
    int tap_count;
    RoomTap taps[4];
} RoomProfile;

static const RoomProfile k_room_profiles[] = {
    /* PE_VOICE_ROOM_DRY */
    { 0.0f, 0.0f, 0, {{0}} },
    /* PE_VOICE_ROOM_PRECINCT: subtle tight interior office */
    { 2600.0f, 140.0f, 2, {{19.0f, 0.06f}, {41.0f, 0.035f}} },
    /* PE_VOICE_ROOM_HALL: warm wood Carnegie Hall */
    { 2400.0f, 240.0f, 3, {{37.0f, 0.08f}, {83.0f, 0.055f}, {149.0f, 0.035f}} },
    /* PE_VOICE_ROOM_HOSPITAL: crisp tiled corridor */
    { 3100.0f, 200.0f, 3, {{23.0f, 0.09f}, {53.0f, 0.06f}, {97.0f, 0.035f}} },
    /* PE_VOICE_ROOM_SEWER: damp stone/concrete tunnel */
    { 2000.0f, 320.0f, 4, {{31.0f, 0.13f}, {73.0f, 0.095f}, {137.0f, 0.065f}, {229.0f, 0.04f}} },
    /* PE_VOICE_ROOM_MUSEUM: tall open stone atrium */
    { 2300.0f, 340.0f, 4, {{43.0f, 0.11f}, {97.0f, 0.08f}, {167.0f, 0.055f}, {251.0f, 0.035f}} },
    /* PE_VOICE_ROOM_TOWER: tall resonant Chrysler Building */
    { 2200.0f, 360.0f, 4, {{47.0f, 0.12f}, {107.0f, 0.085f}, {181.0f, 0.06f}, {271.0f, 0.035f}} },
};

/* Apply warm single-pole low-pass damped early reflections to mono 16-bit PCM.
 * Caller owns returned buffer (free with free()); returns NULL on fallback/no-op. */
static Uint8 *apply_room_acoustics_s16_mono(const Uint8 *pcm, Uint32 pcm_len, int sample_rate,
                                            int room_preset, float scale, Uint32 *out_len) {
    size_t n_in, n_tail, n_out;
    const int16_t *src;
    float *wet;
    int16_t *dst;
    const RoomProfile *prof;
    float alpha, lp_state;
    int delays[4];
    float gains[4];

    if (!pcm || pcm_len < 4 || sample_rate <= 0 || scale <= 0.01f) return NULL;
    if (room_preset <= PE_VOICE_ROOM_DRY ||
        room_preset >= (int)(sizeof k_room_profiles / sizeof k_room_profiles[0])) {
        return NULL;
    }
    prof = &k_room_profiles[room_preset];
    if (prof->tap_count <= 0) return NULL;

    n_in = pcm_len / sizeof(int16_t);
    n_tail = (size_t)((prof->tail_ms * (float)sample_rate) / 1000.0f);
    if (n_tail > (size_t)sample_rate) n_tail = (size_t)sample_rate;
    n_out = n_in + n_tail;

    wet = (float *)malloc(n_in * sizeof(float));
    dst = (int16_t *)malloc(n_out * sizeof(int16_t));
    if (!wet || !dst) {
        free(wet);
        free(dst);
        return NULL;
    }

    src = (const int16_t *)pcm;
    /* One-pole low-pass coefficient so reflections always sound warm, never metallic. */
    alpha = 1.0f - expf(-6.2831853f * prof->lp_hz / (float)sample_rate);
    if (alpha < 0.02f) alpha = 0.02f;
    if (alpha > 1.0f) alpha = 1.0f;
    lp_state = 0.0f;
    for (size_t i = 0; i < n_in; ++i) {
        lp_state += alpha * ((float)src[i] - lp_state);
        wet[i] = lp_state;
    }

    for (int t = 0; t < prof->tap_count; ++t) {
        delays[t] = (int)((prof->taps[t].delay_ms * (float)sample_rate) / 1000.0f);
        gains[t] = prof->taps[t].gain * scale;
    }

    for (size_t i = 0; i < n_out; ++i) {
        float acc = (i < n_in) ? (float)src[i] : 0.0f;
        for (int t = 0; t < prof->tap_count; ++t) {
            int d = delays[t];
            if (d > 0 && i >= (size_t)d && (i - (size_t)d) < n_in) {
                acc += wet[i - (size_t)d] * gains[t];
            }
        }
        /* Gentle soft-clip protection against rare peak overshoot */
        if (acc > 32000.0f) acc = 32000.0f + 767.0f * tanhf((acc - 32000.0f) / 4000.0f);
        else if (acc < -32000.0f) acc = -32000.0f + 767.0f * tanhf((acc + 32000.0f) / 4000.0f);
        if (acc > 32767.0f) acc = 32767.0f;
        if (acc < -32768.0f) acc = -32768.0f;
        dst[i] = (int16_t)acc;
    }

    free(wet);
    *out_len = (Uint32)(n_out * sizeof(int16_t));
    return (Uint8 *)dst;
}

static int ensure_stream(const SDL_AudioSpec *spec) {
    if (!SDL_WasInit(SDL_INIT_AUDIO)) return 0;
    if (s_stream && s_spec.format == spec->format &&
        s_spec.channels == spec->channels && s_spec.freq == spec->freq) {
        return 1;
    }
    if (s_stream) {
        SDL_DestroyAudioStream(s_stream);
        s_stream = NULL;
        s_play_end_ms = 0;
    }
    s_stream = SDL_OpenAudioDeviceStream(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, spec, NULL, NULL);
    if (!s_stream) return 0;
    s_spec = *spec;
    return 1;
}

int pe_voices_audio_play_wav(const uint8_t *wav_bytes, size_t wav_size, float gain,
                             int interrupt, int room_preset, float acoustic_scale) {
    SDL_IOStream *io;
    SDL_AudioSpec spec;
    Uint8 *pcm = NULL;
    Uint32 pcm_len = 0;
    Uint8 *fx_pcm = NULL;
    const Uint8 *play_pcm;
    Uint32 play_len;
    int ok = 0;

    if (!wav_bytes || !wav_size || !SDL_WasInit(SDL_INIT_AUDIO)) return 0;
    io = SDL_IOFromConstMem(wav_bytes, wav_size);
    if (!io) return 0;
    if (!SDL_LoadWAV_IO(io, true, &spec, &pcm, &pcm_len)) return 0;

    play_pcm = pcm;
    play_len = pcm_len;
    if (spec.format == SDL_AUDIO_S16 && spec.channels == 1 &&
        room_preset > PE_VOICE_ROOM_DRY && acoustic_scale > 0.01f) {
        Uint32 fx_len = 0;
        fx_pcm = apply_room_acoustics_s16_mono(pcm, pcm_len, spec.freq, room_preset, acoustic_scale, &fx_len);
        if (fx_pcm) {
            play_pcm = fx_pcm;
            play_len = fx_len;
        }
    }

    if (ensure_stream(&spec)) {
        int frame_bytes = SDL_AUDIO_FRAMESIZE(spec);
        Uint64 bytes_per_sec = (Uint64)spec.freq * (Uint64)(frame_bytes > 0 ? frame_bytes : 2);
        Uint64 dur_ms = bytes_per_sec > 0 ? ((Uint64)play_len * 1000u) / bytes_per_sec : 0;
        /* Append 120ms of trailing silence so final syllables never clip and queued cutscene
         * lines have a natural brief breath between them. */
        static Uint8 s_zero_pad[8192];
        int pad_bytes = (int)((bytes_per_sec * 120u) / 1000u);
        if (pad_bytes > (int)sizeof s_zero_pad) pad_bytes = (int)sizeof s_zero_pad;
        if (frame_bytes > 0) pad_bytes -= pad_bytes % frame_bytes;

        /* Cap total queued backlog to ~8 seconds so rapid cutscenes never drift far behind. */
        Uint64 now = SDL_GetTicks();
        if (!interrupt && s_play_end_ms > now + 8000u) {
            interrupt = 1;
        }
        if (interrupt) {
            SDL_ClearAudioStream(s_stream);
            s_play_end_ms = now;
        }

        if (gain < 0.0f) gain = 0.0f;
        if (gain > 2.0f) gain = 2.0f;
        if (SDL_SetAudioStreamGain(s_stream, gain) &&
            SDL_PutAudioStreamData(s_stream, play_pcm, (int)play_len) &&
            (pad_bytes <= 0 || SDL_PutAudioStreamData(s_stream, s_zero_pad, pad_bytes)) &&
            SDL_FlushAudioStream(s_stream) &&
            SDL_ResumeAudioStreamDevice(s_stream)) {
            Uint64 base = (s_play_end_ms > now) ? s_play_end_ms : now;
            s_play_end_ms = base + dur_ms + 120u;
            ok = 1;
        }
    }
    free(fx_pcm);
    SDL_free(pcm);
    return ok;
}

void pe_voices_audio_stop(void) {
    s_play_end_ms = 0;
    if (s_stream && SDL_WasInit(SDL_INIT_AUDIO)) {
        SDL_ClearAudioStream(s_stream);
    }
}

void pe_voices_audio_set_gain(float gain) {
    if (!s_stream || !SDL_WasInit(SDL_INIT_AUDIO)) return;
    if (gain < 0.0f) gain = 0.0f;
    if (gain > 2.0f) gain = 2.0f;
    SDL_SetAudioStreamGain(s_stream, gain);
}

int pe_voices_audio_playing(void) {
    if (!s_stream || !SDL_WasInit(SDL_INIT_AUDIO)) return 0;
    if (SDL_GetAudioStreamAvailable(s_stream) > 0 || SDL_GetAudioStreamQueued(s_stream) > 0) return 1;
    return s_play_end_ms != 0 && SDL_GetTicks() < s_play_end_ms;
}

void pe_voices_audio_shutdown(void) {
    s_play_end_ms = 0;
    if (s_stream && SDL_WasInit(SDL_INIT_AUDIO)) {
        SDL_DestroyAudioStream(s_stream);
    }
    s_stream = NULL;
}
