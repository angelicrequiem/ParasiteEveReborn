/* Voice pack discovery, pack.json manifest parsing, and folder / .pevoice zip reading. */
#include "pe_voices_pack.h"

#include <SDL3/SDL.h>
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "miniz.h"
#include "pe_mod_host.h"

#define MOD_ID "pe_voices"
#define MANIFEST_MAX (512u * 1024u)

size_t pe_voice_bank_size(const unsigned char *bank, size_t max_bytes) {
    size_t i = 0;
    if (!bank || max_bytes < 2 || bank[0] != 0xFE) return 0;
    while (i + 1 < max_bytes && bank[i] == 0xFE) {
        size_t j = i + 2;
        while (j < max_bytes && bank[j] != 0xFF && bank[j] != 0xF9) {
            if (bank[j] == 0xFC || bank[j] == 0xFD) j += 2;
            else if (bank[j] == 0xFB && j + 1 < max_bytes) j += (bank[j + 1] == 7 || bank[j + 1] == 9) ? 3 : 2;
            else j += 1;
        }
        if (j >= max_bytes) return 0;
        i = j + 1;
    }
    return i;
}

uint32_t pe_voice_crc32(const unsigned char *data, size_t size) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < size; ++i) {
        crc ^= data[i];
        for (int k = 0; k < 8; ++k) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

static int compare_bank_entry(const void *a, const void *b) {
    const PeVoiceBankEntry *x = a, *y = b;
    return (x->crc32 > y->crc32) - (x->crc32 < y->crc32);
}

static int safe_rel_path(const char *rel) {
    if (!rel || !*rel || rel[0] == '/' || rel[0] == '\\') return 0;
    for (const char *p = rel; *p; ++p) {
        if (*p == '\\' || *p == ':') return 0;
        if (p[0] == '.' && p[1] == '.' && (p == rel || p[-1] == '/') && (p[2] == '/' || p[2] == '\0')) return 0;
    }
    return 1;
}

static int parse_hex32(const char *s, uint32_t *out) {
    uint32_t val = 0;
    int digits = 0;
    if (!s) return 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) s += 2;
    for (; *s; ++s) {
        unsigned d;
        if (*s >= '0' && *s <= '9') d = (unsigned)(*s - '0');
        else if (*s >= 'a' && *s <= 'f') d = (unsigned)(*s - 'a' + 10);
        else if (*s >= 'A' && *s <= 'F') d = (unsigned)(*s - 'A' + 10);
        else return 0;
        if (++digits > 8) return 0;
        val = (val << 4) | d;
    }
    if (!digits) return 0;
    *out = val;
    return 1;
}

static uint8_t *read_file_bytes(const char *path, size_t max_bytes, size_t *out_size) {
    FILE *f = fopen(path, "rb");
    long sz;
    uint8_t *buf;
    if (!f) return NULL;
    if (fseek(f, 0, SEEK_END) != 0 || (sz = ftell(f)) <= 0 || (size_t)sz > max_bytes || fseek(f, 0, SEEK_SET) != 0) {
        fclose(f);
        return NULL;
    }
    buf = malloc((size_t)sz + 1);
    if (!buf || fread(buf, 1, (size_t)sz, f) != (size_t)sz) {
        free(buf);
        fclose(f);
        return NULL;
    }
    buf[sz] = 0;
    fclose(f);
    *out_size = (size_t)sz;
    return buf;
}

static int parse_manifest(PeVoicePack *pack, const char *json_text) {
    cJSON *root = cJSON_Parse(json_text);
    const cJSON *fmt, *id, *name, *ver, *lang, *game, *clips, *sample, *banks, *b;
    if (!root || !cJSON_IsObject(root)) {
        cJSON_Delete(root);
        return 0;
    }
    fmt = cJSON_GetObjectItemCaseSensitive(root, "format");
    id = cJSON_GetObjectItemCaseSensitive(root, "id");
    name = cJSON_GetObjectItemCaseSensitive(root, "name");
    ver = cJSON_GetObjectItemCaseSensitive(root, "version");
    lang = cJSON_GetObjectItemCaseSensitive(root, "language");
    game = cJSON_GetObjectItemCaseSensitive(root, "game");
    clips = cJSON_GetObjectItemCaseSensitive(root, "clip_count");
    sample = cJSON_GetObjectItemCaseSensitive(root, "sample_clip");
    banks = cJSON_GetObjectItemCaseSensitive(root, "banks");

    if (!cJSON_IsNumber(fmt) || fmt->valueint != 1 ||
        !cJSON_IsString(id) || !id->valuestring[0] ||
        !cJSON_IsString(name) || !name->valuestring[0]) {
        cJSON_Delete(root);
        return 0;
    }
    if (cJSON_IsString(game) && game->valuestring[0] &&
        strcmp(game->valuestring, "pe1") != 0 && strcmp(game->valuestring, "any") != 0) {
        cJSON_Delete(root);
        return 0;
    }

    snprintf(pack->id, sizeof pack->id, "%s", id->valuestring);
    snprintf(pack->name, sizeof pack->name, "%s", name->valuestring);
    snprintf(pack->version, sizeof pack->version, "%s", cJSON_IsString(ver) ? ver->valuestring : "1.0");
    snprintf(pack->language, sizeof pack->language, "%s", cJSON_IsString(lang) ? lang->valuestring : "en");
    snprintf(pack->game, sizeof pack->game, "%s", cJSON_IsString(game) ? game->valuestring : "pe1");
    if (cJSON_IsNumber(clips) && clips->valueint > 0) pack->clip_count = (unsigned)clips->valueint;
    if (cJSON_IsString(sample) && safe_rel_path(sample->valuestring))
        snprintf(pack->sample_clip, sizeof pack->sample_clip, "%s", sample->valuestring);

    pack->bank_count = 0;
    if (cJSON_IsObject(banks)) {
        cJSON_ArrayForEach(b, banks) {
            uint32_t crc;
            if (pack->bank_count >= PE_VOICES_MAX_BANKS) break;
            if (!b->string || !cJSON_IsString(b) || !b->valuestring[0]) continue;
            if (!parse_hex32(b->string, &crc)) continue;
            pack->banks[pack->bank_count].crc32 = crc;
            snprintf(pack->banks[pack->bank_count].key, sizeof pack->banks[0].key, "%s", b->valuestring);
            ++pack->bank_count;
        }
        qsort(pack->banks, pack->bank_count, sizeof pack->banks[0], compare_bank_entry);
    }

    cJSON_Delete(root);
    return 1;
}

static int load_folder_pack(PeVoicePack *pack, const char *folder_path) {
    char manifest_path[PE_VOICES_PATH_MAX];
    size_t sz = 0;
    uint8_t *bytes;
    int ok;
    memset(pack, 0, sizeof *pack);
    snprintf(pack->path, sizeof pack->path, "%s", folder_path);
    {
        size_t n = strlen(pack->path);
        if (n > 0 && pack->path[n - 1] != '/' && pack->path[n - 1] != '\\' && n + 1 < sizeof pack->path) {
            pack->path[n] = '/';
            pack->path[n + 1] = '\0';
        }
    }
    snprintf(manifest_path, sizeof manifest_path, "%spack.json", pack->path);
    bytes = read_file_bytes(manifest_path, MANIFEST_MAX, &sz);
    if (!bytes) return 0;
    ok = parse_manifest(pack, (const char *)bytes);
    free(bytes);
    return ok;
}

static int load_zip_pack(PeVoicePack *pack, const char *zip_path) {
    mz_zip_archive *zip = calloc(1, sizeof *zip);
    int idx;
    mz_zip_archive_file_stat stat;
    char *json_buf = NULL;
    int ok = 0;
    memset(pack, 0, sizeof *pack);
    if (!zip) return 0;
    if (!mz_zip_reader_init_file(zip, zip_path, 0)) {
        free(zip);
        return 0;
    }
    idx = mz_zip_reader_locate_file(zip, "pack.json", NULL, MZ_ZIP_FLAG_CASE_SENSITIVE);
    if (idx >= 0 && mz_zip_reader_file_stat(zip, (mz_uint)idx, &stat) &&
        !stat.m_is_directory && !stat.m_is_encrypted && stat.m_is_supported &&
        stat.m_uncomp_size > 0 && stat.m_uncomp_size <= MANIFEST_MAX) {
        json_buf = malloc((size_t)stat.m_uncomp_size + 1);
        if (json_buf && mz_zip_reader_extract_to_mem(zip, (mz_uint)idx, json_buf, (size_t)stat.m_uncomp_size, 0)) {
            json_buf[stat.m_uncomp_size] = '\0';
            ok = parse_manifest(pack, json_buf);
        }
    }
    free(json_buf);
    if (!ok) {
        mz_zip_reader_end(zip);
        free(zip);
        memset(pack, 0, sizeof *pack);
        return 0;
    }
    if (!pack->clip_count) {
        mz_uint n = mz_zip_reader_get_num_files(zip);
        for (mz_uint i = 0; i < n; ++i) {
            char fname[256];
            size_t len = mz_zip_reader_get_filename(zip, i, fname, sizeof fname);
            if (len > 4 && !SDL_strcasecmp(fname + len - 4, ".wav")) ++pack->clip_count;
        }
    }
    snprintf(pack->path, sizeof pack->path, "%s", zip_path);
    pack->is_zip = 1;
    pack->zip_handle = zip;
    return 1;
}

static unsigned insert_pack(PeVoicePack *packs, unsigned count, unsigned capacity, PeVoicePack *loaded) {
    for (unsigned i = 0; i < count; ++i) {
        if (!strcmp(packs[i].id, loaded->id)) {
            pe_voice_pack_close(&packs[i]);
            packs[i] = *loaded;
            pe_mod_log(MOD_ID, "replaced voice pack %s (%s) from %s (%u banks, %u clips)",
                       loaded->id, loaded->name, loaded->path, loaded->bank_count, loaded->clip_count);
            return count;
        }
    }
    if (count >= capacity) {
        pe_voice_pack_close(loaded);
        return count;
    }
    packs[count++] = *loaded;
    pe_mod_log(MOD_ID, "loaded voice pack %s (%s) from %s (%u banks, %u clips)",
               loaded->id, loaded->name, loaded->path, loaded->bank_count, loaded->clip_count);
    return count;
}

typedef struct ScanCtx {
    const char *dir;
    PeVoicePack *packs;
    unsigned count;
    unsigned capacity;
} ScanCtx;

static SDL_EnumerationResult SDLCALL on_dir_entry(void *userdata, const char *dirname, const char *fname) {
    ScanCtx *ctx = userdata;
    char full[PE_VOICES_PATH_MAX];
    SDL_PathInfo info;
    PeVoicePack loaded;
    if (!fname || fname[0] == '.') return SDL_ENUM_CONTINUE;
    snprintf(full, sizeof full, "%s%s", dirname, fname);
    if (!SDL_GetPathInfo(full, &info)) return SDL_ENUM_CONTINUE;
    if (info.type == SDL_PATHTYPE_DIRECTORY) {
        if (load_folder_pack(&loaded, full))
            ctx->count = insert_pack(ctx->packs, ctx->count, ctx->capacity, &loaded);
    } else if (info.type == SDL_PATHTYPE_FILE) {
        size_t len = strlen(fname);
        int is_archive = (len > 8 && !SDL_strcasecmp(fname + len - 8, ".pevoice")) ||
                         (len > 4 && !SDL_strcasecmp(fname + len - 4, ".zip"));
        if (is_archive && load_zip_pack(&loaded, full))
            ctx->count = insert_pack(ctx->packs, ctx->count, ctx->capacity, &loaded);
    }
    return SDL_ENUM_CONTINUE;
}

unsigned pe_voice_packs_scan_dir(const char *dir, PeVoicePack *packs, unsigned count, unsigned capacity) {
    ScanCtx ctx = {dir, packs, count, capacity};
    if (!dir || !*dir || !packs || !capacity) return count;
    SDL_EnumerateDirectory(dir, on_dir_entry, &ctx);
    return ctx.count;
}

void pe_voice_pack_close(PeVoicePack *pack) {
    if (!pack) return;
    if (pack->is_zip && pack->zip_handle) {
        mz_zip_reader_end((mz_zip_archive *)pack->zip_handle);
        free(pack->zip_handle);
    }
    memset(pack, 0, sizeof *pack);
}

const char *pe_voice_pack_bank_key(const PeVoicePack *pack, uint32_t bank_crc) {
    unsigned lo = 0, hi;
    if (!pack || !pack->bank_count) return NULL;
    hi = pack->bank_count;
    while (lo < hi) {
        unsigned mid = lo + (hi - lo) / 2;
        if (pack->banks[mid].crc32 == bank_crc) return pack->banks[mid].key;
        if (pack->banks[mid].crc32 < bank_crc) lo = mid + 1;
        else hi = mid;
    }
    return NULL;
}

int pe_voice_pack_read_clip(const PeVoicePack *pack, const char *rel_path,
                            uint8_t **out_data, size_t *out_size) {
    if (!pack || !rel_path || !safe_rel_path(rel_path) || !out_data || !out_size) return 0;
    *out_data = NULL;
    *out_size = 0;

    if (pack->is_zip) {
        mz_zip_archive *zip = (mz_zip_archive *)pack->zip_handle;
        mz_zip_archive_file_stat stat;
        int idx;
        uint8_t *buf;
        if (!zip) return 0;
        idx = mz_zip_reader_locate_file(zip, rel_path, NULL, MZ_ZIP_FLAG_CASE_SENSITIVE);
        if (idx < 0) return 0;
        if (!mz_zip_reader_file_stat(zip, (mz_uint)idx, &stat) || stat.m_is_directory ||
            stat.m_is_encrypted || !stat.m_is_supported ||
            !stat.m_uncomp_size || stat.m_uncomp_size > PE_VOICES_CLIP_MAX)
            return 0;
        buf = malloc((size_t)stat.m_uncomp_size);
        if (!buf) return 0;
        if (!mz_zip_reader_extract_to_mem(zip, (mz_uint)idx, buf, (size_t)stat.m_uncomp_size, 0)) {
            free(buf);
            return 0;
        }
        *out_data = buf;
        *out_size = (size_t)stat.m_uncomp_size;
        return 1;
    } else {
        char full[PE_VOICES_PATH_MAX];
        int n = snprintf(full, sizeof full, "%s%s", pack->path, rel_path);
        if (n <= 0 || (size_t)n >= sizeof full) return 0;
        *out_data = read_file_bytes(full, PE_VOICES_CLIP_MAX, out_size);
        return *out_data != NULL;
    }
}

int pe_voice_pack_find_any_clip(const PeVoicePack *pack, char *out_rel, size_t out_size) {
    if (!pack || !out_rel || !out_size) return 0;
    if (pack->sample_clip[0]) {
        uint8_t *tmp = NULL;
        size_t sz = 0;
        if (pe_voice_pack_read_clip(pack, pack->sample_clip, &tmp, &sz)) {
            free(tmp);
            snprintf(out_rel, out_size, "%s", pack->sample_clip);
            return 1;
        }
    }
    if (pack->is_zip && pack->zip_handle) {
        mz_zip_archive *zip = (mz_zip_archive *)pack->zip_handle;
        mz_uint n = mz_zip_reader_get_num_files(zip);
        for (mz_uint i = 0; i < n; ++i) {
            char fname[256];
            size_t len = mz_zip_reader_get_filename(zip, i, fname, sizeof fname);
            if (len > 4 && !SDL_strcasecmp(fname + len - 4, ".wav")) {
                snprintf(out_rel, out_size, "%s", fname);
                return 1;
            }
        }
        return 0;
    }
    /* Folder pack fallback: check common Carnegie Hall opening lines first. */
    static const char *const k_probes[] = {
        "clips/dlg/M001/010_00.wav",
        "clips/dlg/M001/008_00.wav",
        "clips/dlg/M001/009_00.wav",
        "clips/phone/pe1/hall_report/00.wav",
        "clips/phone/pe1/sewer_emergency/00.wav",
    };
    for (unsigned i = 0; i < sizeof k_probes / sizeof *k_probes; ++i) {
        uint8_t *tmp = NULL;
        size_t sz = 0;
        if (pe_voice_pack_read_clip(pack, k_probes[i], &tmp, &sz)) {
            free(tmp);
            snprintf(out_rel, out_size, "%s", k_probes[i]);
            return 1;
        }
    }
    return 0;
}
