/* Unit test for pe_voices_pack: bank CRC32, pack.json manifest parsing, folder & .pevoice zip reading. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <SDL3/SDL.h>
#include "pe_voices_pack.h"

/* Minimal stub for pe_mod_log so this test links without the full host. */
void pe_mod_log(const char *mod_id, const char *fmt, ...) {
    (void)mod_id;
    (void)fmt;
}

int main(int argc, char **argv) {
    /* 1. Verify bank sizing & CRC32 on a synthetic 2-page English message bank. */
    static const unsigned char bank[] = {
        0xFE, 0x00, 0x10, 0x11, 0x12, 0xFF,
        0xFE, 0x01, 0x13, 0xF8, 0x14, 0xF9,
        0x00
    };
    size_t sz = pe_voice_bank_size(bank, sizeof bank);
    assert(sz == 12);
    uint32_t crc = pe_voice_crc32(bank, sz);
    assert(crc != 0);

    /* 2. If given a generated pack directory (argv[1]), scan and verify both folder & .pevoice zip packs! */
    if (argc >= 2) {
        PeVoicePack packs[PE_VOICES_MAX_PACKS];
        char dir[PE_VOICES_PATH_MAX];
        snprintf(dir, sizeof dir, "%s/", argv[1]);
        unsigned count = pe_voice_packs_scan_dir(dir, packs, 0, PE_VOICES_MAX_PACKS);
        printf("Scanned %u voice pack(s) in %s\n", count, dir);
        assert(count >= 1);
        const PeVoicePack *p = &packs[0];
        printf("Pack[0]: id=%s name=%s banks=%u clips=%u zip=%d\n",
               p->id, p->name, p->bank_count, p->clip_count, p->is_zip);
        assert(p->bank_count > 0);
        assert(p->clip_count > 0);

        char sample[128] = "";
        assert(pe_voice_pack_find_any_clip(p, sample, sizeof sample) == 1);
        uint8_t *wav = NULL;
        size_t wav_sz = 0;
        assert(pe_voice_pack_read_clip(p, sample, &wav, &wav_sz) == 1);
        assert(wav_sz > 44 && memcmp(wav, "RIFF", 4) == 0 && memcmp(wav + 8, "WAVE", 4) == 0);
        {
            SDL_IOStream *io = SDL_IOFromConstMem(wav, wav_sz);
            SDL_AudioSpec spec;
            Uint8 *pcm = NULL;
            Uint32 pcm_len = 0;
            assert(io != NULL);
            if (!SDL_LoadWAV_IO(io, true, &spec, &pcm, &pcm_len)) {
                fprintf(stderr, "SDL_LoadWAV_IO failed for %s: %s\n", sample, SDL_GetError());
                return 1;
            }
            printf("SDL3 decoded %s: %d Hz, %d ch, %u bytes PCM\n", sample, spec.freq, spec.channels, pcm_len);
            assert(spec.freq == 24000 && spec.channels == 1 && pcm_len > 1000);
            SDL_free(pcm);
        }
        free(wav);

        /* Reject path traversal attempts. */
        assert(pe_voice_pack_read_clip(p, "../pack.json", &wav, &wav_sz) == 0);
        assert(pe_voice_pack_read_clip(p, "/etc/passwd", &wav, &wav_sz) == 0);

        for (unsigned i = 0; i < count; ++i) pe_voice_pack_close(&packs[i]);
    }

    printf("pe_mod_voices_test: PASS\n");
    return 0;
}
