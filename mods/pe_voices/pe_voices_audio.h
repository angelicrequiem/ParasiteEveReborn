#ifndef PE_VOICES_AUDIO_H
#define PE_VOICES_AUDIO_H

#include <stddef.h>
#include <stdint.h>

/* Room acoustics presets applied cleanly at clip decode time (free, zero runtime CPU cost). */
enum {
    PE_VOICE_ROOM_DRY = 0,      /* outdoors / phone calls / dry */
    PE_VOICE_ROOM_PRECINCT = 1, /* tight interior room */
    PE_VOICE_ROOM_HALL = 2,     /* Carnegie Hall warm wood hall */
    PE_VOICE_ROOM_HOSPITAL = 3, /* tiled St. Francis Hospital corridor */
    PE_VOICE_ROOM_SEWER = 4,    /* damp concrete sewer / tunnel */
    PE_VOICE_ROOM_MUSEUM = 5,   /* tall stone Museum atrium */
    PE_VOICE_ROOM_TOWER = 6,    /* tall resonant Chrysler Building */
};

/* Decode a WAV buffer (PCM or IMA/MS ADPCM via SDL3) and play it on the dedicated voice stream.
 * If interrupt is non-zero, any currently playing clip is cut off immediately; if 0 and a clip
 * is already playing with a matching format, the new clip queues smoothly behind it so rapid
 * auto-timed cutscene lines never cut each other off.
 * room_preset is one of PE_VOICE_ROOM_*; acoustic_scale is 0.0 (off), 1.0 (subtle), 1.75 (strong).
 * Returns 1 on success, 0 on failure. */
int pe_voices_audio_play_wav(const uint8_t *wav_bytes, size_t wav_size, float gain,
                             int interrupt, int room_preset, float acoustic_scale);

/* Stop any currently playing or queued voice line immediately. */
void pe_voices_audio_stop(void);

/* Update the playback gain (0.0 .. 2.0, already combined with master game volume). */
void pe_voices_audio_set_gain(float gain);

/* Non-zero if voice samples are still playing or queued on the stream. */
int pe_voices_audio_playing(void);

/* Destroy the audio stream on mod shutdown. */
void pe_voices_audio_shutdown(void);

#endif
