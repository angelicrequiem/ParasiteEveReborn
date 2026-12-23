/* PE Enhancements: Voice Packs (pe_voices)
 *
 * Plays character-voiced AI audio clips synchronized to dialogue boxes (including
 * 0xF8 {wait} sub-pages) and PE Phone Calls.
 *
 * Pack locations (user-folder copies override exe-folder copies with the same id):
 *   <exe>/voices/<folder>/pack.json  or  <exe>/voices/<name>.pevoice
 *   <prefs>/voices/<folder>/pack.json or <prefs>/voices/<name>.pevoice
 *
 * Managed under F1 > PE Enhancements > Voices. Cosmetic-only: runs even when
 * All mods is off (like Language packs and Font), unless turned off in Manage mods
 * or Voice pack is set to Off. */
#include <SDL3/SDL.h>
#include <psyz/audio.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "common.h"
#include "pe1/pad_state.h"
#include "pe1/pe_image.h"
#include "pe1/textbox.h"
#include "pe_hooks.h"
#include "pe_mod_host.h"
#include "pe_mod_menu.h"
#include "pe_pages.h"
#include "pe_services.h"
#include "pe_voices_audio.h"
#include "pe_voices_pack.h"

#define MOD_ID "pe_voices"
#define CHOICE_FILE "pe_voices_selection.txt"
#define RETAKE_FILE "voice_retakes.txt"
#define MAX_BANK_BYTES 0x20000u

static PeVoicePack s_packs[PE_VOICES_MAX_PACKS];
static unsigned s_pack_count;
static char s_labels[PE_VOICES_MAX_PACKS][PE_VOICES_NAME_MAX + 24];
static const char *s_names[PE_VOICES_MAX_PACKS + 1];
static int s_choice; /* 0 = Off, 1..s_pack_count = s_packs[s_choice - 1] */

/* Saved settings (pe_mods.ini) */
enum {
    PE_VOICES_STOP_NEXT_LINE = 0, /* finish naturally on close; cut only when a new line or scene starts */
    PE_VOICES_STOP_ON_CLOSE = 1,  /* cut immediately when the dialogue box closes */
    PE_VOICES_STOP_NEVER = 2,     /* finish naturally (still replaced when a new voice clip starts) */
};
static const char *const k_stop_modes[] = {"On next line", "On box close", "Never"};
static const char *const k_acoustics_modes[] = {"Off", "Subtle", "Strong"};
static const float k_acoustics_scales[] = {0.0f, 1.0f, 1.75f};
static int s_volume_pct = 100;
static int s_duck_pct = 30;
static int s_acoustics_mode = 1; /* 0 = Off, 1 = Subtle (default), 2 = Strong */
static int s_stop_mode = PE_VOICES_STOP_NEXT_LINE;
static int s_queue_cutscene_lines = 0;
static int s_phone_voices = 1;
static Uint64 s_last_confirm_ms;

/* Smart BGM ducking state */
static int s_base_master_vol = -1;
static int s_last_applied_game_vol = -1;
static float s_duck_cur = 1.0f;
static Uint64 s_last_duck_ms;
static Uint64 s_last_voice_active_ms;

/* Bank CRC cache (measured once per loaded room message bank) */
static const unsigned char *s_bank;
static uint32_t s_bank_crc;
static int s_bank_known;

/* Active dialogue box tracking for 0xF8 ({wait}) sub-page transitions & close detection */
typedef struct TrackedBox {
    int active;
    char bank_key[16];
    unsigned page_id;
    unsigned segment;
    const unsigned char *last_msg;
} TrackedBox;

static TrackedBox s_tracked[4];
static int s_phone_active;
static int s_last_master_vol = -1;
static char s_last_key[96];
static char s_last_rel[160];
static int s_last_hit;
static unsigned s_flagged_count;

static int bank_room_preset(const char *bank_key) {
    if (!bank_key || !*bank_key) return PE_VOICE_ROOM_DRY;
    /* Carnegie Hall auditorium */
    if (!strcmp(bank_key, "M001") || !strcmp(bank_key, "M026")) return PE_VOICE_ROOM_HALL;
    /* NYPD 17th Precinct interior rooms */
    if (!strcmp(bank_key, "M035") || !strcmp(bank_key, "M041") ||
        !strcmp(bank_key, "M044") || !strcmp(bank_key, "M090")) return PE_VOICE_ROOM_PRECINCT;
    /* St. Francis Hospital corridors */
    if (!strcmp(bank_key, "M125") || !strcmp(bank_key, "M161")) return PE_VOICE_ROOM_HOSPITAL;
    /* Subway / Sewers / Warehouse concrete tunnels */
    if (!strcmp(bank_key, "M166") || !strcmp(bank_key, "M260")) return PE_VOICE_ROOM_SEWER;
    /* American Museum of Natural History stone halls */
    if (!strcmp(bank_key, "M191") || !strcmp(bank_key, "M192")) return PE_VOICE_ROOM_MUSEUM;
    /* Chrysler Building tall marble stairwell */
    if (!strcmp(bank_key, "M288") || !strcmp(bank_key, "M290")) return PE_VOICE_ROOM_TOWER;
    /* Central Park, harbor, helicopter assault, streets, map: outdoors/dry */
    return PE_VOICE_ROOM_DRY;
}

static float current_acoustic_scale(void) {
    if (s_acoustics_mode < 0 || s_acoustics_mode >= (int)(sizeof k_acoustics_scales / sizeof k_acoustics_scales[0])) {
        return 0.0f;
    }
    return k_acoustics_scales[s_acoustics_mode];
}

static void sync_master_vol(void) {
    int cur = (int)Psyz_AudioGetOutputVolume();
    /* If the user changed master volume in Escape > Audio, capture the new base value. */
    if (s_base_master_vol < 0 || (s_last_applied_game_vol >= 0 && cur != s_last_applied_game_vol)) {
        s_base_master_vol = cur;
        s_last_applied_game_vol = cur;
    }
}

static void restore_duck_volume(void) {
    if (s_base_master_vol >= 0 && s_last_applied_game_vol != s_base_master_vol) {
        Psyz_AudioSetOutputVolume((unsigned)s_base_master_vol);
        s_last_applied_game_vol = s_base_master_vol;
    }
    s_duck_cur = 1.0f;
    s_last_duck_ms = 0;
}

static void update_bgm_ducking(int voice_active) {
    Uint64 now = SDL_GetTicks();
    float dt_sec, target, rate;
    int target_vol;

    sync_master_vol();
    if (s_base_master_vol <= 0 || s_duck_pct <= 0) {
        restore_duck_volume();
        return;
    }

    if (voice_active) {
        s_last_voice_active_ms = now;
    }
    /* Hold ducked briefly (160ms) between rapid back-and-forth lines to avoid pumping. */
    int should_duck = voice_active || (s_last_voice_active_ms != 0 && (now - s_last_voice_active_ms) < 160u);
    target = should_duck ? (1.0f - (float)s_duck_pct / 100.0f) : 1.0f;
    if (target < 0.15f) target = 0.15f;

    if (s_last_duck_ms == 0) {
        dt_sec = 0.033f;
    } else {
        Uint64 delta = now - s_last_duck_ms;
        dt_sec = (delta > 200u) ? 0.2f : (float)delta / 1000.0f;
    }
    s_last_duck_ms = now;

    /* Smooth attack (~120ms down) and gentle release (~450ms back up). */
    if (target < s_duck_cur) {
        rate = dt_sec / 0.12f;
        if (rate > 1.0f) rate = 1.0f;
        s_duck_cur += (target - s_duck_cur) * rate;
        if (fabsf(s_duck_cur - target) < 0.005f) s_duck_cur = target;
    } else if (target > s_duck_cur) {
        rate = dt_sec / 0.45f;
        if (rate > 1.0f) rate = 1.0f;
        s_duck_cur += (target - s_duck_cur) * rate;
        if (fabsf(s_duck_cur - target) < 0.005f) s_duck_cur = target;
    }

    target_vol = (int)lroundf((float)s_base_master_vol * s_duck_cur);
    if (target_vol < 0) target_vol = 0;
    if (target_vol > s_base_master_vol) target_vol = s_base_master_vol;
    if (target_vol != s_last_applied_game_vol) {
        Psyz_AudioSetOutputVolume((unsigned)target_vol);
        s_last_applied_game_vol = target_vol;
    }
}

static const PeVoicePack *active_pack(void) {
    return (s_choice > 0 && (unsigned)s_choice <= s_pack_count) ? &s_packs[s_choice - 1] : NULL;
}

static float current_gain(void) {
    float master;
    sync_master_vol();
    master = (float)(s_base_master_vol >= 0 ? s_base_master_vol : (int)Psyz_AudioGetOutputVolume()) / 100.0f;
    return master * ((float)s_volume_pct / 100.0f);
}

static int play_rel_clip(const PeVoicePack *pack, const char *rel_path, int interrupt, int room_preset) {
    uint8_t *wav = NULL;
    size_t sz = 0;
    int ok = 0;
    if (!pack || !rel_path) return 0;
    if (pe_voice_pack_read_clip(pack, rel_path, &wav, &sz)) {
        ok = pe_voices_audio_play_wav(wav, sz, current_gain(), interrupt, room_preset, current_acoustic_scale());
        free(wav);
    }
    return ok;
}

static void play_dialogue_segment(const char *bank_key, unsigned page_id, unsigned segment, int interrupt) {
    const PeVoicePack *pack = active_pack();
    char rel[160];
    int ok = 0;
    int room = bank_room_preset(bank_key);
    if (!pack || !bank_key || !*bank_key) return;

    snprintf(rel, sizeof rel, "clips/dlg/%s/%03u_%02u.wav", bank_key, page_id, segment);
    ok = play_rel_clip(pack, rel, interrupt, room);
    if (!ok && segment == 0) {
        snprintf(rel, sizeof rel, "clips/dlg/%s/%03u.wav", bank_key, page_id);
        ok = play_rel_clip(pack, rel, interrupt, room);
    }
    snprintf(s_last_key, sizeof s_last_key, "dlg/%s/%03u#%u", bank_key, page_id, segment);
    snprintf(s_last_rel, sizeof s_last_rel, "%s", rel);
    s_last_hit = ok;
    if (!ok && s_stop_mode == PE_VOICES_STOP_ON_CLOSE) {
        pe_voices_audio_stop();
    }
}

static void clear_tracked(void) {
    memset(s_tracked, 0, sizeof s_tracked);
}

static int on_text_page(void *ctx, void *user) {
    PeHookTextPage *box = ctx;
    const PeVoicePack *pack = active_pack();
    const char *bank_key;
    int slot = -1;
    (void)user;
    if (PE_JAPAN || !pack || !box || !box->bank) return 0;

    if (box->bank != s_bank) {
        size_t size = pe_voice_bank_size(box->bank, MAX_BANK_BYTES);
        s_bank = box->bank;
        s_bank_known = size != 0;
        s_bank_crc = s_bank_known ? pe_voice_crc32(box->bank, size) : 0;
    }
    if (!s_bank_known) return 0;
    bank_key = pe_voice_pack_bank_key(pack, s_bank_crc);
    if (!bank_key) return 0;

    /* Find which of the 4 textbox slots is currently in state == 1 for this page_id. */
    for (int i = 0; i < 4; ++i) {
        if (g_TextboxEntries[i].state == 1 && (unsigned)g_TextboxEntries[i].page_id == box->page) {
            slot = i;
            break;
        }
    }
    if (slot >= 0) {
        TrackedBox *t = &s_tracked[slot];
        t->active = 1;
        snprintf(t->bank_key, sizeof t->bank_key, "%s", bank_key);
        t->page_id = box->page;
        t->segment = 0;
        t->last_msg = box->message ? *box->message : g_TextboxEntries[slot].message;
    }

    /* If the player just pressed Cross (manual dialogue advance), interrupt immediately;
     * if the script auto-opened a cutscene box without player input, queue smoothly so
     * short auto-timed cutscene lines never cut off mid-sentence. */
    {
        Uint64 now = SDL_GetTicks();
        int player_advanced = (g_FieldPadPressed & 0x100) != 0 ||
                              (s_last_confirm_ms != 0 && now - s_last_confirm_ms < 250u);
        int interrupt = !s_queue_cutscene_lines || player_advanced || s_stop_mode == PE_VOICES_STOP_ON_CLOSE;
        play_dialogue_segment(bank_key, box->page, 0, interrupt);
    }
    return 0;
}

static int on_textboxes(void *ctx, void *user) {
    int any_open = 0;
    int master;
    (void)ctx;
    (void)user;
    if (!active_pack()) return 0;

    if (g_FieldPadPressed & 0x100) {
        s_last_confirm_ms = SDL_GetTicks();
    }

    sync_master_vol();
    master = s_base_master_vol >= 0 ? s_base_master_vol : (int)Psyz_AudioGetOutputVolume();
    if (master != s_last_master_vol) {
        s_last_master_vol = master;
        pe_voices_audio_set_gain(current_gain());
    }

    /* Purely read-only observation of g_TextboxEntries: never mutates game textbox state. */
    for (int i = 0; i < 4; ++i) {
        TrackedBox *t = &s_tracked[i];
        const TextboxEntry *e = &g_TextboxEntries[i];
        if (!t->active) continue;
        if (e->state == 0) {
            t->active = 0;
            continue;
        }
        any_open = 1;
        /* When the player presses Cross on a 0xF8 {wait} break, textbox.c advances
         * e->message to the byte after 0xF8 while keeping e->state == 2. */
        if (e->state == 2 && e->message && e->message != t->last_msg) {
            t->last_msg = e->message;
            ++t->segment;
            play_dialogue_segment(t->bank_key, t->page_id, t->segment, 1);
        }
    }

    if (!any_open && !s_phone_active && s_stop_mode == PE_VOICES_STOP_ON_CLOSE && pe_voices_audio_playing()) {
        /* All tracked dialogue boxes have closed. */
        int raw_open = 0;
        for (int i = 0; i < 4; ++i) {
            if (g_TextboxEntries[i].state != 0) { raw_open = 1; break; }
        }
        if (!raw_open) pe_voices_audio_stop();
    }

    update_bgm_ducking(pe_voices_audio_playing());
    return 0;
}

static int on_scene_or_reset(void *ctx, void *user) {
    (void)ctx;
    (void)user;
    s_bank = NULL;
    s_bank_known = 0;
    s_phone_active = 0;
    clear_tracked();
    pe_voices_audio_stop();
    return 0;
}

static int on_phone_page(void *ctx, void *user) {
    const PePhoneCallPage *ev = ctx;
    const PeVoicePack *pack = active_pack();
    char rel[160];
    int ok;
    (void)user;
    if (!pack || !s_phone_voices || !ev || !ev->call || !ev->call->key) return 0;
    if (ev->line_index < 0) {
        /* Dial/ring or *click* page: stop any previous voice line if set to stop on close. */
        if (s_stop_mode == PE_VOICES_STOP_ON_CLOSE) pe_voices_audio_stop();
        return 0;
    }
    s_phone_active = 1;
    if (!ev->first_box) return 0; /* Continuation box of the same spoken line: keep playing */

    snprintf(rel, sizeof rel, "clips/phone/%s/%02d.wav", ev->call->key, ev->line_index);
    ok = play_rel_clip(pack, rel, 1, PE_VOICE_ROOM_DRY);
    snprintf(s_last_key, sizeof s_last_key, "phone/%s#%02d", ev->call->key, ev->line_index);
    snprintf(s_last_rel, sizeof s_last_rel, "%s", rel);
    s_last_hit = ok;
    if (!ok && s_stop_mode == PE_VOICES_STOP_ON_CLOSE) pe_voices_audio_stop();
    return 0;
}

static int on_phone_ended(void *ctx, void *user) {
    (void)ctx;
    (void)user;
    s_phone_active = 0;
    if (s_stop_mode == PE_VOICES_STOP_ON_CLOSE) pe_voices_audio_stop();
    return 0;
}

/* ---- Pack persistence & F1 menu ---- */

static void save_selection(void) {
    char path[PE_VOICES_PATH_MAX];
    FILE *f;
    if (pe_mod_path(path, sizeof path, CHOICE_FILE) || !(f = fopen(path, "w"))) return;
    if (active_pack()) fputs(active_pack()->id, f);
    fclose(f);
}

static void load_selection(void) {
    char path[PE_VOICES_PATH_MAX];
    char id[PE_VOICES_ID_MAX] = "";
    FILE *f;
    s_choice = 0;
    if (pe_mod_path(path, sizeof path, CHOICE_FILE) || !(f = fopen(path, "r"))) {
        /* First run with at least one installed pack: auto-select the first pack. */
        if (s_pack_count > 0) s_choice = 1;
        return;
    }
    if (fgets(id, sizeof id, f)) {
        id[strcspn(id, "\r\n")] = '\0';
        for (unsigned i = 0; i < s_pack_count; ++i) {
            if (!strcmp(s_packs[i].id, id)) {
                s_choice = (int)i + 1;
                break;
            }
        }
    }
    fclose(f);
}

static int pack_get(void) { return s_choice; }

static int pack_set(int choice) {
    if (choice < 0 || (unsigned)choice > s_pack_count) return 0;
    s_choice = choice;
    pe_voices_audio_stop();
    save_selection();
    if (active_pack()) {
        char msg[160];
        snprintf(msg, sizeof msg, "Voice pack: %s", active_pack()->name);
        pe_toast(msg);
    } else {
        pe_toast("Voice pack: Off");
    }
    return 1;
}

static void on_test_voice(void) {
    const PeVoicePack *pack = active_pack();
    char rel[160];
    if (!pack) {
        pe_toast("Voices: no voice pack selected.");
        return;
    }
    if (pe_voice_pack_find_any_clip(pack, rel, sizeof rel) && play_rel_clip(pack, rel, 1, PE_VOICE_ROOM_DRY)) {
        char msg[180];
        snprintf(msg, sizeof msg, "Playing sample: %s", rel);
        pe_toast(msg);
    } else {
        pe_toast("Voices: no playable WAV clip found in pack.");
    }
}

static void on_flag_retake(void) {
    char path[PE_VOICES_PATH_MAX];
    char stamp[32] = "unknown-time";
    FILE *f;
    time_t now;
    struct tm *tmv;
    const PeVoicePack *pack = active_pack();
    char msg[180];

    if (!s_last_key[0]) {
        pe_toast("Voices: no line has played yet.");
        return;
    }
    if (pe_mod_path(path, sizeof path, RETAKE_FILE) || !(f = fopen(path, "a"))) {
        pe_toast("Voices: could not write voice_retakes.txt.");
        return;
    }
    now = time(NULL);
    tmv = localtime(&now);
    if (tmv) strftime(stamp, sizeof stamp, "%Y-%m-%d %H:%M:%S", tmv);
    fprintf(f, "%s\t%s\t%s\t%s\t%s\n",
            stamp,
            pack ? pack->id : "none",
            s_last_key,
            s_last_rel[0] ? s_last_rel : "-",
            s_last_hit ? "played" : "missing");
    fclose(f);
    ++s_flagged_count;
    snprintf(msg, sizeof msg, "Flagged for retake (%u): %s", s_flagged_count, s_last_key);
    pe_toast(msg);
    pe_mod_log(MOD_ID, "flagged for retake: %s (%s)", s_last_key, s_last_rel);
}

static void status_text(char *out, unsigned size) {
    const PeVoicePack *pack = active_pack();
    if (!s_pack_count) {
        snprintf(out, size, "no packs in voices/");
    } else if (!pack) {
        snprintf(out, size, "Off (%u pack%s installed)", s_pack_count, s_pack_count == 1 ? "" : "s");
    } else if (s_last_key[0]) {
        snprintf(out, size, "%u clips | last: %s (%s)", pack->clip_count, s_last_key,
                 s_last_hit ? "played" : "no clip");
    } else {
        snprintf(out, size, "%s v%s (%u clips)", pack->name, pack->version, pack->clip_count);
    }
}

static int compare_packs(const void *a, const void *b) {
    return SDL_strcasecmp(((const PeVoicePack *)a)->name, ((const PeVoicePack *)b)->name);
}

static void voices_shutdown(void) {
    restore_duck_volume();
    pe_voices_audio_shutdown();
    for (unsigned i = 0; i < s_pack_count; ++i) pe_voice_pack_close(&s_packs[i]);
    s_pack_count = 0;
    s_choice = 0;
    s_bank = NULL;
    s_base_master_vol = -1;
    s_last_applied_game_vol = -1;
    clear_tracked();
}

static int voices_init(void) {
    char dir[PE_VOICES_PATH_MAX];
    const char *base = SDL_GetBasePath();

    s_pack_count = 0;
    s_last_key[0] = '\0';
    s_last_rel[0] = '\0';
    s_last_hit = 0;
    s_flagged_count = 0;
    s_base_master_vol = -1;
    s_last_applied_game_vol = -1;
    s_duck_cur = 1.0f;
    s_last_duck_ms = 0;
    s_last_voice_active_ms = 0;
    s_bank = NULL;
    s_bank_known = 0;
    s_phone_active = 0;
    clear_tracked();

    if (base) {
        snprintf(dir, sizeof dir, "%svoices/", base);
        s_pack_count = pe_voice_packs_scan_dir(dir, s_packs, s_pack_count, PE_VOICES_MAX_PACKS);
    }
    if (!pe_mod_path(dir, sizeof dir, "voices/")) {
        s_pack_count = pe_voice_packs_scan_dir(dir, s_packs, s_pack_count, PE_VOICES_MAX_PACKS);
    }
    qsort(s_packs, s_pack_count, sizeof s_packs[0], compare_packs);
    load_selection();

    s_names[0] = "Off";
    for (unsigned i = 0; i < s_pack_count; ++i) {
        snprintf(s_labels[i], sizeof s_labels[0], "%s (%s)", s_packs[i].name, s_packs[i].language);
        s_names[i + 1] = s_labels[i];
    }

    pe_menu_begin(PE_MENU_PAGE);
    pe_menu_register_live_choice(PE_PAGE_VOICES, "Voice pack",
                                 "Choose an AI voice pack from voices/ (applies immediately).",
                                 s_names, s_pack_count + 1, pack_get, pack_set);
    pe_menu_register_int(PE_PAGE_VOICES, "Voice volume %",
                         "Dialogue voice volume relative to the game's master volume.",
                         &s_volume_pct, 0, 200, 10);
    pe_menu_register_int(PE_PAGE_VOICES, "Duck game audio %",
                         "Smoothly lower game music/SFX while a voice line is speaking (0 = off).",
                         &s_duck_pct, 0, 80, 10);
    pe_menu_register_choice(PE_PAGE_VOICES, "Room acoustics",
                            "Subtle warm reflections matched to each location (Sewers, Museum, Hospital, Hall).",
                            &s_acoustics_mode, k_acoustics_modes, sizeof k_acoustics_modes / sizeof *k_acoustics_modes);
    pe_menu_register_choice(PE_PAGE_VOICES, "Stop voice",
                            "When to stop a playing clip: On next line keeps lines finishing after a box closes.",
                            &s_stop_mode, k_stop_modes, sizeof k_stop_modes / sizeof *k_stop_modes);
    pe_menu_register_toggle(PE_PAGE_VOICES, "Queue cutscene voices",
                            "Let rapid auto-timed cutscene lines queue smoothly instead of cutting each other off.",
                            &s_queue_cutscene_lines, NULL);
    pe_menu_register_toggle(PE_PAGE_VOICES, "Phone call voices",
                            "Play AI voices for Phone Calls lines when present in the active pack.",
                            &s_phone_voices, NULL);
    pe_menu_register_action(PE_PAGE_VOICES, "Flag last line for retake",
                            "Save the last spoken line ID to voice_retakes.txt so it can be regenerated later.",
                            on_flag_retake);
    pe_menu_register_action(PE_PAGE_VOICES, "Test voice",
                            "Play a sample line from the active voice pack.",
                            on_test_voice);
    pe_menu_register_info(PE_PAGE_VOICES, "Pack status",
                          "Active voice pack info and last dialogue key triggered.",
                          status_text);
    pe_menu_begin(0);

    pe_hook_add(PE_HOOK_TEXT_PAGE, on_text_page, NULL, PE_PRIORITY_LATE, MOD_ID);
    pe_hook_add(PE_HOOK_TEXTBOXES, on_textboxes, NULL, PE_PRIORITY_LATE, MOD_ID);
    pe_hook_add(PE_HOOK_SCENE_START, on_scene_or_reset, NULL, PE_PRIORITY_NORMAL, MOD_ID);
    pe_hook_add(PE_HOOK_NEW_GAME, on_scene_or_reset, NULL, PE_PRIORITY_NORMAL, MOD_ID);
    pe_hook_add(pe_event_id("phone.call_page"), on_phone_page, NULL, PE_PRIORITY_NORMAL, MOD_ID);
    pe_hook_add(pe_event_id("phone.call_ended"), on_phone_ended, NULL, PE_PRIORITY_NORMAL, MOD_ID);

    pe_mod_log(MOD_ID, "initialized: %u pack(s) found, active=%s",
               s_pack_count, active_pack() ? active_pack()->id : "off");
    return 0;
}

const PeMod pe_mod_pe_voices = {
    MOD_ID,
    "PE Enhancements: Voice Packs",
    PE_ENHANCEMENTS_VERSION,
    NULL,
    voices_init,
    voices_shutdown,
};
