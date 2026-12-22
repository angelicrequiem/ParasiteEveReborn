#ifndef PE_VOICES_PACK_H
#define PE_VOICES_PACK_H

#include <stddef.h>
#include <stdint.h>

#define PE_VOICES_MAX_PACKS   32
#define PE_VOICES_MAX_BANKS   64
#define PE_VOICES_ID_MAX      64
#define PE_VOICES_NAME_MAX    96
#define PE_VOICES_PATH_MAX    4096
#define PE_VOICES_CLIP_MAX    (16u * 1024u * 1024u) /* 16 MiB per clip safety cap */

typedef struct PeVoiceBankEntry {
    uint32_t crc32;
    char key[16]; /* e.g. "M001", "MAP" */
} PeVoiceBankEntry;

typedef struct PeVoicePack {
    char id[PE_VOICES_ID_MAX];
    char name[PE_VOICES_NAME_MAX];
    char version[32];
    char language[16];
    char game[16];
    char path[PE_VOICES_PATH_MAX]; /* folder path (ending in '/') or .pevoice/.zip path */
    int is_zip;
    void *zip_handle;              /* mz_zip_archive* when is_zip != 0 */
    PeVoiceBankEntry banks[PE_VOICES_MAX_BANKS];
    unsigned bank_count;
    unsigned clip_count;           /* informational count from manifest or scan */
    char sample_clip[128];         /* optional sample clip relative path for F1 Test voice */
} PeVoicePack;

/* Measure an English room message bank starting with 0xFE and hash it with CRC32
 * (identical to localization/extract_text.py and pe_lang). */
size_t pe_voice_bank_size(const unsigned char *bank, size_t max_bytes);
uint32_t pe_voice_crc32(const unsigned char *data, size_t size);

/* Scan `dir` (ending in '/' or '\') for folder voice packs (<dir><sub/>pack.json)
 * and archive voice packs (*.pevoice, *.zip). Packs with a duplicate id replace
 * earlier ones so user-folder copies win over exe-folder copies. */
unsigned pe_voice_packs_scan_dir(const char *dir, PeVoicePack *packs, unsigned count, unsigned capacity);

/* Release resources held by a voice pack (open zip handle, etc.). */
void pe_voice_pack_close(PeVoicePack *pack);

/* Look up bank key ("M001", "MAP") by bank CRC32. Returns NULL if unknown. */
const char *pe_voice_pack_bank_key(const PeVoicePack *pack, uint32_t bank_crc);

/* Load a clip (relative path such as "clips/dlg/M001/008_00.wav") into a newly
 * malloc'd buffer. Returns 1 on success (caller frees *out_data), 0 if missing/error. */
int pe_voice_pack_read_clip(const PeVoicePack *pack, const char *rel_path,
                            uint8_t **out_data, size_t *out_size);

/* Find the first available .wav clip inside a pack (for Test voice fallback).
 * Returns 1 and writes into out_rel if found, else 0. */
int pe_voice_pack_find_any_clip(const PeVoicePack *pack, char *out_rel, size_t out_size);

#endif
