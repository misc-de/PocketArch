/*
 * cc-ai-panel.c
 *
 * Plinius: "Assistant", a panel of its own in the sidebar below Android, for plinius-ai (docs/PLAN-KI.md):
 * - Assistant Button, the first row: the button's page (the panel "assistant") as a page of this
 *   panel (cc-plinius-hubs.c); without plinius-ai it is on the Keyboard page, on a phone without
 *   such a button nowhere.
 * - AI Models: a row per task (tasks[]) with the model it has, or that it is off; a tap opens the
 *   choice of its model. Each task has a link of its own to the chosen file. Last in this list
 *   Access to Your Data.
 * - The Voice Assistant page: on top the switch. It enables the user unit
 *   plinius-ai-assistant.service and starts it ("systemctl --user enable --now"), off disables and
 *   stops it; the language model server (plinius-ai-llm.service, PartOf= the assistant) goes with
 *   it. Whether it is on is the link "systemctl enable" makes, checked without a process. It can
 *   be switched on before there is a language model: both units then wait for one
 *   (ConditionPathExists= the link assistant.gguf), and the button does what is set for it. Once a
 *   model is chosen, downloaded or added, the assistant is restarted and is ready at once. Off, the
 *   page offers no model.
 * - On, below the switch: the models of the catalog below by name, the default marked, in the
 *   order that serves this kind of phone (by MemTotal; one that would leave the apps too little
 *   memory last, not to download), then model files of the user's own: those in
 *   ~/.local/share/plinius-ai/models and those llama.cpp keeps of its own downloads
 *   (~/.cache/huggingface/hub), if they are models that write text (file_kind()). The list
 *   follows both folders while the panel is open. On the right of a row, in one column, the choice
 *   of an installed model or the download of one not there. A tap on the row shows what we know of
 *   it: the results of our test, what was measured on this phone's processor (device.conf), memory,
 *   size, license; and Remove for a model in the folder that is not chosen, Download for one not
 *   there. The one chosen is where the link assistant.gguf in that folder leads; choosing another
 *   sets the link anew and restarts the assistant if it is on. A chosen file that is gone is
 *   replaced by the default model if that is there. A catalog model is downloaded from Hugging Face
 *   at a fixed revision with curl, resumed where an earlier download stopped (<file>.part), and
 *   checked against its SHA-256 before it is put in place; it then becomes the one chosen. The
 *   download belongs to the program, not to the panel: it goes on when the panel is left, a panel
 *   opened again shows it and starts no second one (two curl on one .part spoil the file), and
 *   curl ends with GNOME Settings. Add in the header bar takes a GGUF file from anywhere: a second
 *   name of it in the models folder where the file system allows, a copy otherwise (shown like a
 *   download, one at a time with it); it then becomes the one chosen. About 2.7 GB of memory stay
 *   with a model besides its file (its context, speech recognition, the voice).
 * - The Dictation page, with a plinius-dictate that has spoken corrections: on top their switch
 *   (apply-corrections, also on the Keyboard page), below it the same models. The first choice is
 *   the voice assistant's model, whatever it is (no link dictation.gguf). Another one answers from
 *   a server of its own, plinius-ai-dictation.service, which plinius-dictated starts and stops as
 *   one dictates: without the assistant too, and beside its model while both are in use.
 * - The Image Description page, with a plinius-ai that answers questions about pictures: the models
 *   that see pictures, in place of the others. Such a model is two files, the language model and
 *   the part that reads pictures (mmproj); both are downloaded, linked (image.gguf,
 *   image-mmproj.gguf), added and removed together, but for a file another task uses. The Assistant
 *   app starts their server, plinius-ai-image.service, with a question and stops it. Without a
 *   model the task is off: it needs no switch.
 * - Conversation: the settings org.plinius.ai, which the assistant reads at every press of the
 *   button: waiting for follow-up questions, the form of address, the language of the answers,
 *   reading out new SMS as they come (off, only with a headset, always; only with access to
 *   messages) and whether it answers on the lock screen.
 * - Access to Your Data, a page of its own whose row names what is allowed: one switch per area of
 *   data-access (org.plinius.ai): contacts, calls, messages, email, calendar, notifications, music
 *   and podcasts, files and photos. By default nothing is allowed. The assistant reads the list at
 *   every press; an area switched off is neither read nor used, and asked about it says so.
 * - Online Sources: services on the internet the assistant may ask (online-sources, empty by
 *   default): the weather from Open-Meteo, with the place named or the phone's location rounded.
 *
 * The panel is only listed when plinius-ai is installed (its schema).
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#include "config.h"

#include <errno.h>
#include <signal.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <unistd.h>

#include <adwaita.h>
#include <glib/gi18n.h>
#include <glib/gstdio.h>

#include "cc-ai-panel.h"
#include "panels/common/cc-plinius-device.h"
#include "shell/cc-application.h"
#include "shell/cc-plinius-hubs.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)
#define NP_(Singular, Plural, N) g_dngettext (PLINIUS_DOMAIN, Singular, Plural, N)
#define N_(String) (String)

#define AI_SCHEMA "org.plinius.ai"
#define DICTATE_SCHEMA "org.plinius.dictate"
#define UNIT "plinius-ai-assistant.service"
#define DICTATION_UNIT "plinius-ai-dictation.service"
#define IMAGE_UNIT "plinius-ai-image.service"
#define IMAGE_UNIT_FILE "/usr/lib/systemd/user/" IMAGE_UNIT
/* What the model needs besides its file while the assistant is on: context and buffers of the
 * language model, speech recognition, one voice (measured, docs/PLAN-KI.md) */
#define EXTRA_BYTES (2.7 * 1000 * 1000 * 1000)
/* And a model that sees pictures: context and buffers only (measured with Gemma 4 E2B, 2026-12-27) */
#define IMAGE_EXTRA_BYTES (1.3 * 1000 * 1000 * 1000)
/* Rate and time left of a download only after it has run this long */
#define RATE_AFTER_US (2 * G_USEC_PER_SEC)

/* The settings' nicks in the order of the rows */
static const char *const address_nicks[] = { "auto", "formal", "informal" };
static const char *const language_nicks[] = { "auto", "de", "en", "fr", "es" };
static const char *const read_nicks[] = { "off", "headset", "always" };

/* The areas of data-access in the order of their rows; the nicks as plinius-ai knows them */
typedef struct {
    const char *nick;
    const char *icon;
    const char *title;    /* translated when shown */
    const char *subtitle; /* translated when shown */
} Area;

static const Area areas[] = {
    { "contacts", "x-office-address-book-symbolic", N_("Contacts"),
      N_("Numbers, addresses and birthdays; names for calls and messages") },
    { "calls", "call-start-symbolic", N_("Calls"), N_("Calling, missed calls") },
    { "messages", "chat-message-new-symbolic", N_("Messages"), N_("Unread SMS, reading them out, sending SMS") },
    { "email", "mail-unread-symbolic", N_("Email"), N_("Reading and sending emails, notifications of mail apps") },
    { "calendar", "x-office-calendar-symbolic", N_("Calendar"), N_("Reading, adding, moving and deleting appointments") },
    { "notifications", "preferences-system-notifications-symbolic", N_("Notifications"),
      N_("What other apps report, for “Anything new?”") },
    { "media", "audio-x-generic-symbolic", N_("Music and Podcasts"),
      N_("Library, stations, podcasts, YouTube and voice memos in Emilia; pausing and skipping always work") },
    { "files", "folder-pictures-symbolic", N_("Files and Photos"),
      N_("Finding files and showing photos in your folders") },
};

/* The services of online-sources in the order of their rows, off by default */
static const Area sources[] = {
    { "weather", "weather-few-clouds-symbolic", N_("Weather"),
      N_("Open-Meteo, with the place you name or the phone's location rounded to about a kilometer") },
};

/* The phone as the catalog sees it: by its memory (MemTotal), which goes with how fast it is
 * among the phones measured (a 12 GB Dimensity 7300, a 16 GB Snapdragon 8s Gen 3) */
typedef enum {
    PHONE_SMALL,  /* less than 10 GB */
    PHONE_MEDIUM, /* 10 to 14 GB, and when MemTotal cannot be read */
    PHONE_LARGE,  /* 14 GB and more */
    N_PHONES
} PhoneClass;

#define MEMINFO "/proc/meminfo"
#define DEVICE_CONF "/usr/share/plinius/device.conf"
#define MEDIUM_BYTES (10.0 * 1000 * 1000 * 1000)
#define LARGE_BYTES (14.0 * 1000 * 1000 * 1000)
/* A model fits when it keeps at most this part of MemTotal; the rest stays for the apps */
#define FITS_SHARE 0.8

/* The test of every model (doc/assistant.md, 2026-12-22/23): the requests of the assistant's own
 * stage 1 and 2 prompts, in nine languages, at temperature 0; on the Snapdragon 8s Gen 3, Qwen3.5
 * 2B and 4B on a PC (Gemma 4 E2B gave the same there, but for one language) */
#define TESTED_REQUESTS 116
#define TESTED_DETAILS 76

/* The second file of a model that sees pictures: the part that reads them */
typedef struct {
    const char *file; /* NULL: the model is one file */
    const char *url;
    const char *sha256;
    guint64 size;
} Part;

/* A language model to download: from Hugging Face at a fixed revision, checked against the
 * SHA-256 Hugging Face gives for that file (none gated; checked 2026-12-23) */
typedef struct {
    const char *name;
    const char *file;
    const char *url;
    const char *sha256;
    guint64 size;
    const char *license;
    /* Of the test above: requests whose intent it got, whose language it got, details right
     * (names, numbers, times, texts); 0: not tested */
    guint understood;
    guint languages;
    guint details;
    /* Its place on the page on such a phone (1 first) */
    guint rank[N_PHONES];
    Part image;
} Model;

/* The first is the default on every phone: the assistant is made and measured for it
 * (docs/PLAN-KI.md, M3e and M6). The others in the order they serve on each kind of phone. */
static const Model catalog[] = {
    { "Gemma 4 E2B", "gemma-4-E2B_q4_0-it.gguf",
      "https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf/resolve/"
      "675cff42a74c774d6cb76f76d8eacb49b48c9b93/gemma-4-E2B_q4_0-it.gguf",
      "fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634", G_GUINT64_CONSTANT (3349516256),
      "Apache-2.0", 111, 103, 69, { 1, 1, 1 } },
    { "Nemotron 3.5 Bolt E4B", "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf",
      "https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/resolve/"
      "f42033d1f1cbbb6c01610ee05d33644e7a611f49/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf",
      "813360d24b7a366bd376f6ad479d4064d33c00568a9ca69eee514832f31f6514", G_GUINT64_CONSTANT (6180446624),
      "OpenMDW-1.1", 109, 109, 75, { 5, 4, 2 } },
    { "Gemma 4 E4B", "gemma-4-E4B_q4_0-it.gguf",
      "https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf/resolve/"
      "4b4a2c1d584be7264f87aac328a1bc739ce81b6c/gemma-4-E4B_q4_0-it.gguf",
      "676c35070db6dbe52f93e9c864ee0fba4eddea94b9c875d9cb10daff453fbaee", G_GUINT64_CONSTANT (5154941280),
      "Apache-2.0", 112, 107, 72, { 4, 2, 3 } },
    { "Qwen3.5 9B", "Qwen3.5-9B-Q4_0.gguf",
      "https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/resolve/"
      "3885219b6810b007914f3a7950a8d1b469d598a5/Qwen3.5-9B-Q4_0.gguf",
      "17670346b4260ddcb0173965145155885024f3c9a4a24389a3370751edbcde24", G_GUINT64_CONSTANT (5379417312),
      "Apache-2.0", 113, 115, 75, { 6, 5, 4 } },
    { "Qwen3.5 4B", "Qwen3.5-4B-Q4_0.gguf",
      "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/"
      "e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-Q4_0.gguf",
      "298fcb5fe7a77ccc79745ae24751560c5ac56874caff4bb39b1f2055bd72b8bb", G_GUINT64_CONSTANT (2583221408),
      "Apache-2.0", 109, 111, 70, { 3, 3, 5 } },
    { "Qwen3.5 2B", "Qwen3.5-2B-Q4_K_M.gguf",
      "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/"
      "f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf",
      "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223", G_GUINT64_CONSTANT (1280835840),
      "Apache-2.0", 103, 106, 63, { 2, 6, 6 } },
};

/* The models that see pictures, the first the default: the most accurate of them in our test
 * (describing photos, reading a receipt and a sign, 2026-12-27) */
static const Model image_catalog[] = {
    { "Gemma 4 E2B", "gemma-4-E2B_q4_0-it.gguf",
      "https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf/resolve/"
      "675cff42a74c774d6cb76f76d8eacb49b48c9b93/gemma-4-E2B_q4_0-it.gguf",
      "fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634", G_GUINT64_CONSTANT (3349516256),
      "Apache-2.0", 0, 0, 0, { 1, 1, 1 },
      { "gemma-4-E2B-it-mmproj.gguf",
        "https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf/resolve/"
        "675cff42a74c774d6cb76f76d8eacb49b48c9b93/gemma-4-E2B-it-mmproj.gguf",
        "021059cce659fe7f9170d5599761d7bbaf644b798dab9503aca30dc43e6beb14", G_GUINT64_CONSTANT (986833664) } },
    { "LFM3-VL-2B", "LFM3-VL-2B-QAD-Q4_0.gguf",
      "https://huggingface.co/LiquidAI/LFM3-VL-2B-GGUF/resolve/"
      "1add221a5ea6c047fcf1eaaf2d247939d7cf8849/LFM3-VL-2B-QAD-Q4_0.gguf",
      "621c455376cb96a20891697deb9975c6fb47dd5ea98ed3ad1f3b7e8f24f0b1e6", G_GUINT64_CONSTANT (1049615648),
      "LFM Open License 1.0", 0, 0, 0, { 2, 2, 2 },
      { "mmproj-LFM3-VL-2B-Q8_0.gguf",
        "https://huggingface.co/LiquidAI/LFM3-VL-2B-GGUF/resolve/"
        "1add221a5ea6c047fcf1eaaf2d247939d7cf8849/mmproj-LFM3-VL-2B-Q8_0.gguf",
        "c5c5b58d544a18da919172d2d0368090ea1a4a351b6feb7f8a326a264a5918ab", G_GUINT64_CONSTANT (203031872) } },
    { "LFM2.5-VL-450M", "LFM2.5-VL-450M-Q4_0.gguf",
      "https://huggingface.co/LiquidAI/LFM2.5-VL-450M-GGUF/resolve/"
      "1abed04b6fe71314d8c446a1371c03d7c332266d/LFM2.5-VL-450M-Q4_0.gguf",
      "6d2757dd0f0b98aea7dc90477bb5b3a0df1089be85ef92943f8cecb05121ccbf", G_GUINT64_CONSTANT (219311264),
      "LFM Open License 1.0", 0, 0, 0, { 3, 3, 3 },
      { "mmproj-LFM2.5-VL-450m-Q8_0.gguf",
        "https://huggingface.co/LiquidAI/LFM2.5-VL-450M-GGUF/resolve/"
        "1abed04b6fe71314d8c446a1371c03d7c332266d/mmproj-LFM2.5-VL-450m-Q8_0.gguf",
        "ebfc428baa37efad8bae93864f914b2634a09009f91ad59f974fe1a1565d8561", G_GUINT64_CONSTANT (102815168) } },
};

/* How fast a model was on a processor (System > About names it from device.conf): tokens read
 * and written a second (llama-bench, 4 threads), and the median time stage 1 took for one request
 * (0: not measured). The Snapdragon 8s Gen 3 on battery, cooled between the models, 2026-12-21/22;
 * the Dimensity 7300 next to the running assistant, 2026-12-21. */
typedef struct {
    const char *processor; /* the start of Processor= */
    const char *file;
    double read;
    double write;
    double understand;
} Speed;

static const Speed speeds[] = {
    { "Qualcomm Snapdragon 8s Gen 3", "gemma-4-E2B_q4_0-it.gguf", 233, 20.9, 0.47 },
    { "Qualcomm Snapdragon 8s Gen 3", "gemma-4-E4B_q4_0-it.gguf", 62.4, 10.6, 1.01 },
    { "Qualcomm Snapdragon 8s Gen 3", "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf", 33.1, 8.8, 1.15 },
    { "Qualcomm Snapdragon 8s Gen 3", "Qwen3.5-9B-Q4_0.gguf", 19.7, 5.6, 2.14 },
    { "MediaTek Dimensity 7300", "gemma-4-E2B_q4_0-it.gguf", 165, 9.9, 0 },
    { "MediaTek Dimensity 7300", "gemma-4-E4B_q4_0-it.gguf", 47, 4.2, 0 },
};

/* What a language model is used for, each task with a model of its own */
typedef enum {
    TASK_ASSISTANT,
    TASK_DICTATION,
    TASK_IMAGE,
    N_TASKS
} TaskId;

typedef struct {
    const char *title;       /* translated when shown */
    const char *icon;
    const char *tag;         /* of its page */
    const char *link;        /* in the models folder, leads to the chosen file */
    const char *keep;        /* a model file found in place of the link is kept as this */
    const char *image_link;  /* the same for the part that reads pictures; NULL: no such part */
    const char *image_keep;
    const char *description; /* above the models, translated when shown */
    const char *memory;      /* how long it takes the memory, translated when shown */
    const Model *catalog;    /* the first is the default */
    guint n_catalog;
    double extra;            /* memory a model needs besides its files */
} Task;

static const Task tasks[N_TASKS] = {
    { N_("Voice Assistant"), "plinius-ai-symbolic", "ai-language-model", "assistant.gguf", "assistant-own.gguf",
      NULL, NULL,
      N_("The assistant thinks with the model chosen here. The models are "
         "downloaded from Hugging Face and then work on the phone only."),
      /* TRANSLATORS: %s is an amount of memory, e.g. "6.0 GB" */
      N_("%s while the assistant is on"), catalog, G_N_ELEMENTS (catalog), EXTRA_BYTES },
    { N_("Dictation"), "audio-input-microphone-symbolic", "ai-dictation-model", "dictation.gguf", "dictation-own.gguf",
      NULL, NULL,
      N_("The model chosen here understands spoken corrections. Another one than the voice assistant's "
         "takes memory of its own, only while you dictate."),
      /* TRANSLATORS: %s is an amount of memory, e.g. "6.0 GB" */
      N_("%s while you dictate"), catalog, G_N_ELEMENTS (catalog), EXTRA_BYTES },
    { N_("Image Description"), "image-x-generic-symbolic", "ai-image-model", "image.gguf", "image-own.gguf",
      "image-mmproj.gguf", "mmproj-image-own.gguf",
      N_("The model chosen here answers questions about pictures in the Assistant app. It takes memory "
         "only while you ask."),
      /* TRANSLATORS: %s is an amount of memory, e.g. "6.0 GB" */
      N_("%s while you ask about a picture"), image_catalog, G_N_ELEMENTS (image_catalog), IMAGE_EXTRA_BYTES },
};

/* A row of a task's page: a model of the catalog or a file of the user's own */
typedef struct {
    gboolean same;      /* no model: the voice assistant's, whatever it is */
    const Model *model; /* NULL: a file of the user's own */
    char *name;
    char *path;         /* where it is, or where its download goes */
    char *image;        /* the same for the part that reads pictures; NULL: none */
    guint64 size;       /* of the files, there or to download */
    guint64 missing;    /* of those not there */
    guint64 part;       /* bytes there of a model not complete */
    gboolean installed;
    gboolean removable; /* in the models folder, not chosen, and a file of it for no other task */
    gboolean active;    /* the one the task's link leads to */
    gboolean fits;      /* leaves the apps enough memory on this phone */
} Entry;

/* A task's row in the panel and its page: the task on and off, then the models */
typedef struct {
    AdwActionRow *row;
    AdwNavigationPage *page; /* NULL: the phone does not have this task */
    AdwSwitchRow *on_row;    /* NULL: on with a model, off without */
    GtkWidget *add_button;
    AdwPreferencesGroup *models_group;
    GPtrArray *model_rows;
    GPtrArray *entries;
    AdwActionRow *progress_row;
    GtkProgressBar *bar;
    GtkSizeGroup *suffixes; /* the choice and the download in one column */
} TaskPage;

struct _CcAiPanel {
    CcPanel parent_instance;

    TaskPage tasks[N_TASKS];
    AdwSwitchRow *follow_row;
    AdwComboRow *address_row;
    AdwComboRow *language_row;
    AdwComboRow *read_row;
    AdwSwitchRow *lock_row;
    AdwSwitchRow *source_rows[G_N_ELEMENTS (sources)];

    /* The Access to Your Data page */
    AdwActionRow *data_row;
    AdwNavigationPage *data_page;
    AdwSwitchRow *area_rows[G_N_ELEMENTS (areas)];

    gboolean has_button; /* the phone's assistant button */
    GPtrArray *monitors;    /* the folders of the models, watched while the panel is open */
    guint changed_id;

    /* Shows the download (below) while there is one */
    guint poll_id;

    GSettings *settings;
    GSettings *dictate; /* NULL without spoken corrections */
    gboolean syncing; /* the rows are set from the system, not by the user */
};

G_DEFINE_TYPE (CcAiPanel, cc_ai_panel, CC_TYPE_PANEL)

/* A file to copy into the models folder */
typedef struct {
    char *from;
    char *to;
} Copy;

/* The download of a model: one at a time for the whole program, whichever panel started it. A panel
 * opened again finds it here; two curl on one <file>.part would spoil the file. */
static struct {
    const Model *model;        /* NULL: no download */
    guint file;                /* which of its files: 0 the model, 1 the part that reads pictures */
    guint step;                /* of steps: two for every file not there */
    guint steps;
    gboolean checking;         /* downloaded, its SHA-256 is computed */
    gint checked_kib;          /* how far the check is, written by its thread */
    GSubprocess *curl;
    GCancellable *cancellable;
    gint64 rate_since;
    guint64 rate_start;
    CcAiPanel *panel;          /* the panel that shows it (weak), NULL while none is open */
    TaskId task;               /* the task on whose page it was started: the model is chosen for it */
    /* A model file of one's own being copied into the models folder (Add), in place of a
     * download: NULL while there is none */
    char *copy_name;
    GPtrArray *copies;         /* the files still to copy, the first now */
    char *add_path;            /* what is chosen once they are there */
    char *add_image;
    guint64 copy_size;         /* of all files */
    guint64 copied_before;     /* of the files done */
    guint64 copied;
} download;

static void sync_panel (CcAiPanel *self);
static void rebuild_models (CcAiPanel *self);

/* A download or a copy is going on: one at a time */
static gboolean
busy (void)
{
    return download.model != NULL || download.copy_name != NULL;
}

/* MemTotal in bytes; 0 when it cannot be read */
static guint64
mem_total (void)
{
    g_autofree char *meminfo = NULL;
    const char *line;

    if (!g_file_get_contents (MEMINFO, &meminfo, NULL, NULL) || !(line = strstr (meminfo, "MemTotal:")))
        return 0;
    return g_ascii_strtoull (line + strlen ("MemTotal:"), NULL, 10) * 1024;
}

static PhoneClass
phone_class (void)
{
    guint64 total = mem_total ();

    if (total == 0)
        return PHONE_MEDIUM;
    return total >= LARGE_BYTES ? PHONE_LARGE : total >= MEDIUM_BYTES ? PHONE_MEDIUM : PHONE_SMALL;
}

/* The file (0: the model, 1: the part that reads pictures) of a model; file NULL: there is none */
static Part
file_of (const Model *m, guint i)
{
    return i == 0 ? (Part) { m->file, m->url, m->sha256, m->size } : m->image;
}

/* Whether the memory a model keeps for the task leaves the apps enough; unknown memory counts as
 * enough */
static gboolean
fits (TaskId task, const Model *m)
{
    guint64 total = mem_total ();

    return total == 0 || m->size + m->image.size + tasks[task].extra <= total * FITS_SHARE;
}

/* What was measured with the model file on this phone's processor; NULL: nothing */
static const Speed *
speed_of (const char *file)
{
    g_autoptr(GKeyFile) conf = g_key_file_new ();
    g_autofree char *processor = NULL;

    if (!g_key_file_load_from_file (conf, DEVICE_CONF, G_KEY_FILE_NONE, NULL) ||
        !(processor = g_key_file_get_string (conf, "Device", "Processor", NULL)))
        return NULL;
    for (guint i = 0; i < G_N_ELEMENTS (speeds); i++)
        if (g_str_equal (speeds[i].file, file) && g_str_has_prefix (processor, speeds[i].processor))
            return &speeds[i];
    return NULL;
}

/* The assistant is enabled: the link "systemctl enable" makes (WantedBy=graphical-session.target) */
static gboolean
assistant_enabled (void)
{
    g_autofree char *link = g_build_filename (g_get_user_config_dir (), "systemd", "user",
                                              "graphical-session.target.wants", UNIT, NULL);

    return g_file_test (link, G_FILE_TEST_EXISTS);
}

static char *
models_dir (void)
{
    return g_build_filename (g_get_user_data_dir (), "plinius-ai", "models", NULL);
}

static char *
in_models_dir (const char *name)
{
    return g_build_filename (g_get_user_data_dir (), "plinius-ai", "models", name, NULL);
}

/* Whether a file of this name in the models folder is a task's link, no model to list */
static gboolean
is_link (const char *name)
{
    for (guint i = 0; i < N_TASKS; i++)
        if (g_str_equal (name, tasks[i].link) || g_strcmp0 (name, tasks[i].image_link) == 0)
            return TRUE;
    return FALSE;
}

/* The file at path with every link resolved, if it is a regular file */
static char *
real_file (const char *path)
{
    char *real = realpath (path, NULL);
    char *out = NULL;

    if (real && g_file_test (real, G_FILE_TEST_IS_REGULAR))
        out = g_strdup (real);
    free (real);
    return out;
}

static guint64
file_size (const char *path)
{
    GStatBuf st;

    return g_stat (path, &st) == 0 ? (guint64) st.st_size : 0;
}

/* Where a task's link of this name leads; NULL: nowhere */
static char *
linked_file (const char *link)
{
    g_autofree char *path = link ? in_models_dir (link) : NULL;

    return path ? real_file (path) : NULL;
}

/* The model chosen for the task; NULL without one, or with a part of it missing */
static char *
chosen_file (TaskId task)
{
    g_autofree char *image = linked_file (tasks[task].image_link);

    return tasks[task].image_link && !image ? NULL : linked_file (tasks[task].link);
}

/* A file chosen for any task: not to remove */
static gboolean
in_use (const char *real)
{
    for (guint i = 0; i < N_TASKS; i++) {
        g_autofree char *model = linked_file (tasks[i].link);
        g_autofree char *image = linked_file (tasks[i].image_link);

        if (g_strcmp0 (model, real) == 0 || g_strcmp0 (image, real) == 0)
            return TRUE;
    }
    return FALSE;
}

/* A file name without its ".gguf" */
static char *
model_name (const char *path)
{
    char *base = g_path_get_basename (path);

    if (g_str_has_suffix (base, ".gguf"))
        base[strlen (base) - strlen (".gguf")] = '\0';
    return base;
}

/* The numbers and texts of a GGUF header, little-endian as every phone is; FALSE at its end */
static gboolean
take (const char **p, const char *end, gpointer to, gsize n)
{
    if ((gsize) (end - *p) < n)
        return FALSE;
    if (to)
        memcpy (to, *p, n);
    *p += n;
    return TRUE;
}

static char *
take_text (const char **p, const char *end)
{
    guint64 n;
    const char *text;

    if (!take (p, end, &n, sizeof n) || (guint64) (end - *p) < n)
        return NULL;
    text = *p;
    *p += n;
    return g_strndup (text, n);
}

/* Bytes of a GGUF value by its type; 0 for texts (8), arrays (9) and what we do not know */
static const guint8 value_bytes[] = { 1, 1, 2, 2, 4, 4, 4, 1, 0, 0, 8, 8, 8 };
#define GGUF_TEXT 8
#define GGUF_ARRAY 9
#define HEADER_BYTES 65536

typedef enum {
    FILE_TEXT,  /* writes text */
    FILE_IMAGE, /* the part of a model that reads pictures or sound */
    FILE_OTHER
} FileKind;

/* What a model file is, by the start of its header: the picture or sound part of a model has
 * general.type mmproj or the architecture clip; an adapter or a vocabulary writes no text, nor does a
 * decision model (<architecture>.decision.type), which only picks answers. What does not say is
 * taken for one that writes text. */
static FileKind
file_kind (const char *path)
{
    g_autofree char *head = g_malloc (HEADER_BYTES);
    const char *p = head, *end;
    guint32 version, type;
    guint64 tensors, count;
    FILE *f = g_fopen (path, "rb");

    if (f == NULL)
        return FILE_OTHER;
    end = head + fread (head, 1, HEADER_BYTES, f);
    fclose (f);
    if (end - head < 4 || memcmp (head, "GGUF", 4) != 0)
        return FILE_TEXT;
    p += 4;
    if (!take (&p, end, &version, sizeof version) || !take (&p, end, &tensors, sizeof tensors) ||
        !take (&p, end, &count, sizeof count))
        return FILE_TEXT;
    for (guint64 i = 0; i < count; i++) {
        g_autofree char *key = take_text (&p, end);

        if (!key || !take (&p, end, &type, sizeof type))
            break;
        if (g_str_has_suffix (key, ".decision.type"))
            return FILE_OTHER;
        if (type == GGUF_TEXT) {
            g_autofree char *value = take_text (&p, end);

            if (!value)
                break;
            if ((g_str_equal (key, "general.type") && g_str_equal (value, "mmproj")) ||
                (g_str_equal (key, "general.architecture") && g_str_equal (value, "clip")))
                return FILE_IMAGE;
            if (g_str_equal (key, "general.type") && !g_str_equal (value, "model"))
                return FILE_OTHER;
        } else if (type == GGUF_ARRAY) {
            guint32 of;
            guint64 n;

            /* An array of numbers is stepped over; the first of texts is the vocabulary, after
             * what tells the kind of model */
            if (!take (&p, end, &of, sizeof of) || !take (&p, end, &n, sizeof n) ||
                of >= G_N_ELEMENTS (value_bytes) || value_bytes[of] == 0 || n > HEADER_BYTES ||
                !take (&p, end, NULL, n * value_bytes[of]))
                break;
        } else if (type >= G_N_ELEMENTS (value_bytes) || !take (&p, end, NULL, value_bytes[type])) {
            break;
        }
    }
    return FILE_TEXT;
}

/* Where llama.cpp keeps the models it downloads itself (-hf), as other Hugging Face programs do:
 * models--<owner>--<name>/snapshots/<revision>/<file>, links into the repository's blobs */
static char *
hub_dir (void)
{
    return g_build_filename (g_get_user_cache_dir (), "huggingface", "hub", NULL);
}

/* The paths of what is in dir; none if it is not there */
static GPtrArray *
children (const char *dir)
{
    GPtrArray *paths = g_ptr_array_new_with_free_func (g_free);
    g_autoptr(GDir) d = g_dir_open (dir, 0, NULL);
    const char *name;

    while (d && (name = g_dir_read_name (d)))
        g_ptr_array_add (paths, g_build_filename (dir, name, NULL));
    return paths;
}

/* The folders of llama.cpp's downloads that hold files, one per revision of a model */
static GPtrArray *
hub_revisions (void)
{
    GPtrArray *revisions = g_ptr_array_new_with_free_func (g_free);
    g_autofree char *hub = hub_dir ();
    g_autoptr(GPtrArray) repos = children (hub);

    for (guint i = 0; i < repos->len; i++) {
        g_autofree char *snapshots = g_build_filename (repos->pdata[i], "snapshots", NULL);
        g_autoptr(GPtrArray) dirs = children (snapshots);

        for (guint j = 0; j < dirs->len; j++)
            g_ptr_array_add (revisions, g_strdup (dirs->pdata[j]));
    }
    return revisions;
}

static void
entry_free (gpointer data)
{
    Entry *e = data;

    g_free (e->name);
    g_free (e->path);
    g_free (e->image);
    g_free (e);
}

static int
entry_by_name (gconstpointer a, gconstpointer b)
{
    const Entry *x = *(Entry *const *) a;
    const Entry *y = *(Entry *const *) b;

    return g_utf8_collate (x->name, y->name);
}

static gboolean
in_catalog (const char *file)
{
    for (guint t = 0; t < N_TASKS; t++)
        for (guint i = 0; i < tasks[t].n_catalog; i++)
            if (g_str_equal (tasks[t].catalog[i].file, file) ||
                g_strcmp0 (tasks[t].catalog[i].image.file, file) == 0)
                return TRUE;
    return FALSE;
}

/* The part that reads pictures of the model file at path, beside it: mmproj-<its name>, or where
 * others put it the only one in the folder; NULL without one */
static char *
image_beside (const char *path, gboolean only)
{
    g_autofree char *dir = g_path_get_dirname (path);
    g_autofree char *base = g_path_get_basename (path);
    g_autofree char *named = g_strconcat ("mmproj-", base, NULL);
    g_autofree char *beside = g_build_filename (dir, named, NULL);
    g_autoptr(GPtrArray) paths = NULL;
    char *found = NULL;

    if (g_file_test (beside, G_FILE_TEST_IS_REGULAR))
        return g_steal_pointer (&beside);
    if (!only)
        return NULL;
    paths = children (dir);
    for (guint i = 0; i < paths->len; i++) {
        if (!g_str_has_suffix (paths->pdata[i], ".gguf") || !g_file_test (paths->pdata[i], G_FILE_TEST_IS_REGULAR) ||
            file_kind (paths->pdata[i]) != FILE_IMAGE)
            continue;
        if (found) {
            /* Which one, it does not say */
            g_free (found);
            return NULL;
        }
        found = g_strdup (paths->pdata[i]);
    }
    return found;
}

static Entry *
own_entry (const char *path, const char *image, gboolean active, gboolean removable)
{
    Entry *e = g_new0 (Entry, 1);

    e->name = model_name (path);
    e->path = g_strdup (path);
    e->image = g_strdup (image);
    e->size = file_size (path) + (image ? file_size (image) : 0);
    e->installed = TRUE;
    e->active = active;
    e->removable = removable && !active;
    e->fits = TRUE;
    return e;
}

static PhoneClass sort_class;
static TaskId sort_task;

/* The catalog in the order of this kind of phone, the models that do not fit it last */
static int
model_by_rank (gconstpointer a, gconstpointer b)
{
    const Model *x = *(const Model *const *) a;
    const Model *y = *(const Model *const *) b;
    gboolean fx = fits (sort_task, x), fy = fits (sort_task, y);

    if (fx != fy)
        return fx ? -1 : 1;
    return (int) x->rank[sort_class] - (int) y->rank[sort_class];
}

static GPtrArray *
ranked_catalog (TaskId task)
{
    GPtrArray *models = g_ptr_array_new ();

    for (guint i = 0; i < tasks[task].n_catalog; i++)
        g_ptr_array_add (models, (gpointer) &tasks[task].catalog[i]);
    sort_class = phone_class ();
    sort_task = task;
    g_ptr_array_sort (models, model_by_rank);
    return models;
}

/* The user's own models in dir, each file once (seen: the files as they really lie), for pictures
 * only those with the part that reads them. Remove is for the models folder only: what llama.cpp
 * downloaded is its own to clean up. */
static void
add_own (TaskId task, GPtrArray *own, GHashTable *seen, const char *dir, const char *active, gboolean removable)
{
    g_autoptr(GPtrArray) paths = children (dir);

    for (guint i = 0; i < paths->len; i++) {
        const char *path = paths->pdata[i];
        g_autofree char *name = g_path_get_basename (path);
        g_autofree char *real = NULL;
        g_autofree char *image = NULL;

        if (name[0] == '.' || !g_str_has_suffix (name, ".gguf") || is_link (name) ||
            (removable && in_catalog (name)) || !(real = real_file (path)) || file_kind (real) != FILE_TEXT ||
            g_hash_table_contains (seen, real))
            continue;
        if (tasks[task].image_link && !(image = image_beside (path, !removable)))
            continue;
        g_ptr_array_add (own, own_entry (path, image, g_strcmp0 (real, active) == 0, removable && !in_use (real)));
        g_hash_table_add (seen, g_steal_pointer (&real));
    }
}

/* The entry of a catalog model: whether its files are there, and how much of them */
static Entry *
catalog_entry (TaskId task, const Model *m, const char *active, GHashTable *seen)
{
    Entry *e = g_new0 (Entry, 1);
    g_autofree char *active_base = active ? g_path_get_basename (active) : NULL;
    gboolean unused = FALSE;
    char **paths[] = { &e->path, &e->image };

    e->model = m;
    e->name = g_strdup (m->name);
    e->fits = fits (task, m);
    for (guint i = 0; i < 2 && file_of (m, i).file; i++) {
        Part file = file_of (m, i);
        g_autofree char *real = NULL;

        *paths[i] = in_models_dir (file.file);
        real = real_file (*paths[i]);
        if (real) {
            guint64 size = file_size (real);

            e->size += size;
            e->part += size;
            unused |= !in_use (real);
            if (i == 0)
                e->active = g_strcmp0 (real, active) == 0;
            g_hash_table_add (seen, g_steal_pointer (&real));
        } else {
            g_autofree char *part = g_strconcat (*paths[i], ".part", NULL);

            e->size += file.size;
            e->missing += file.size;
            e->part += MIN (file_size (part), file.size);
        }
    }
    if (e->missing > 0 && g_strcmp0 (active_base, m->file) == 0) {
        /* Chosen where it lies (a link out of the folder): not this page's to remove */
        g_free (e->path);
        g_free (e->image);
        e->path = g_strdup (active);
        e->image = linked_file (tasks[task].image_link);
        e->size = file_size (active) + (e->image ? file_size (e->image) : 0);
        e->missing = 0;
        e->active = TRUE;
        unused = FALSE;
    }
    e->installed = e->missing == 0;
    e->active &= e->installed;
    e->removable = e->installed && !e->active && unused;
    return e;
}

/* The rows of a task's page: for dictation first the assistant's model, then the catalog in the
 * order of this kind of phone, then the user's own files by name, then the chosen file if it is
 * none of these (a link out of the folder) */
static GPtrArray *
collect_entries (TaskId task)
{
    GPtrArray *entries = g_ptr_array_new_with_free_func (entry_free);
    g_autoptr(GPtrArray) own = g_ptr_array_new ();
    g_autofree char *dir = models_dir ();
    g_autofree char *active = chosen_file (task);
    g_autoptr(GPtrArray) ranked = ranked_catalog (task);
    g_autoptr(GPtrArray) revisions = hub_revisions ();
    g_autoptr(GHashTable) seen = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    gboolean listed = FALSE;

    if (task == TASK_DICTATION) {
        Entry *e = g_new0 (Entry, 1);

        e->same = e->installed = e->fits = TRUE;
        e->name = g_strdup (P_("Same as Voice Assistant"));
        e->active = active == NULL;
        g_ptr_array_add (entries, e);
    }
    for (guint i = 0; i < ranked->len; i++) {
        Entry *e = catalog_entry (task, ranked->pdata[i], active, seen);

        listed |= e->active;
        g_ptr_array_add (entries, e);
    }

    add_own (task, own, seen, dir, active, TRUE);
    for (guint i = 0; i < revisions->len; i++)
        add_own (task, own, seen, revisions->pdata[i], active, FALSE);
    g_ptr_array_sort (own, entry_by_name);
    for (guint i = 0; i < own->len; i++) {
        listed |= ((Entry *) own->pdata[i])->active;
        g_ptr_array_add (entries, own->pdata[i]);
    }

    if (active && !listed) {
        g_autofree char *image = linked_file (tasks[task].image_link);

        g_ptr_array_add (entries, own_entry (active, image, TRUE, FALSE));
    }
    return entries;
}

/* The chosen model: its name and size; NULL without one */
static Entry *
active_entry (GPtrArray *entries)
{
    for (guint i = 0; i < entries->len; i++)
        if (((Entry *) entries->pdata[i])->active)
            return entries->pdata[i];
    return NULL;
}

static guint
index_of (const char *const *nicks, guint n, const char *nick)
{
    for (guint i = 0; i < n; i++)
        if (g_strcmp0 (nicks[i], nick) == 0)
            return i;
    return 0;
}

/* The areas allowed, as the row of the page names them: "Contacts, Calendar" */
static char *
access_text (const char *const *access)
{
    g_autoptr(GStrvBuilder) names = g_strv_builder_new ();
    g_auto(GStrv) list = NULL;

    for (guint i = 0; i < G_N_ELEMENTS (areas); i++)
        if (g_strv_contains (access, areas[i].nick))
            g_strv_builder_add (names, P_(areas[i].title));
    list = g_strv_builder_end (names);
    return *list ? g_strjoinv (", ", list) : g_strdup (P_("Nothing allowed"));
}

/* ----- All rows ----- */

/* The assistant's row and the top of its page */
static void
sync_assistant (CcAiPanel *self)
{
    TaskPage *t = &self->tasks[TASK_ASSISTANT];
    gboolean enabled = assistant_enabled ();
    g_autoptr(GPtrArray) entries = collect_entries (TASK_ASSISTANT);
    Entry *model = active_entry (entries);
    const char *text;

    adw_switch_row_set_active (t->on_row, enabled);
    /* On without a model: it starts as soon as one is chosen or downloaded */
    if (enabled && !model)
        text = P_("Waiting for a language model");
    else if (enabled)
        text = self->has_button ? P_("Press the assistant button and speak")
                                : P_("Tap the microphone in the Assistant app and speak");
    else
        text = self->has_button ? P_("Off: the button does what is set for it") : "";
    adw_action_row_set_subtitle (ADW_ACTION_ROW (t->on_row), text);

    /* Off, no model to choose: the page shows the switch only */
    gtk_widget_set_visible (GTK_WIDGET (t->models_group), enabled);
    gtk_widget_set_visible (t->add_button, enabled);
    adw_action_row_set_subtitle (t->row, !enabled ? P_("Off")
                                         : model  ? model->name
                                                  : P_("Waiting for a language model"));
}

/* Dictation's: its models can be chosen whether it corrects or not */
static void
sync_dictation (CcAiPanel *self)
{
    TaskPage *t = &self->tasks[TASK_DICTATION];
    g_autoptr(GPtrArray) entries = NULL;
    Entry *model;
    gboolean key, usable, on;

    if (t->page == NULL)
        return;
    entries = collect_entries (TASK_DICTATION);
    model = active_entry (entries);
    key = g_settings_get_boolean (self->dictate, "enabled");
    usable = key && (!model->same || assistant_enabled ());
    on = g_settings_get_boolean (self->dictate, "apply-corrections");

    adw_switch_row_set_active (t->on_row, on);
    gtk_widget_set_sensitive (GTK_WIDGET (t->on_row), usable);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (t->on_row),
                                 !key      ? P_("Needs the microphone key: switch it on under Keyboard")
                                 : !usable ? P_("Needs the voice assistant, or another model chosen below")
                                           : P_("“Two cucumbers, no, two peppers” becomes “two peppers”"));
    adw_action_row_set_subtitle (t->row, usable && on ? model->name : P_("Off"));
}

/* Image description's: on once it has a model */
static void
sync_image (CcAiPanel *self)
{
    TaskPage *t = &self->tasks[TASK_IMAGE];
    g_autoptr(GPtrArray) entries = NULL;
    Entry *model;

    if (t->page == NULL)
        return;
    entries = collect_entries (TASK_IMAGE);
    model = active_entry (entries);
    adw_action_row_set_subtitle (t->row, model ? model->name : P_("Off"));
}

/* All rows as the system and the settings say */
static void
sync_panel (CcAiPanel *self)
{
    g_autofree char *address = g_settings_get_string (self->settings, "address");
    g_autofree char *language = g_settings_get_string (self->settings, "language");
    g_auto(GStrv) access = g_settings_get_strv (self->settings, "data-access");
    g_autofree char *allowed = access_text ((const char *const *) access);
    g_autofree char *read = g_settings_get_string (self->settings, "read-messages");
    g_auto(GStrv) online = g_settings_get_strv (self->settings, "online-sources");
    gboolean messages = g_strv_contains ((const char *const *) access, "messages");

    self->syncing = TRUE;

    sync_assistant (self);
    sync_dictation (self);
    sync_image (self);
    for (guint i = 0; i < N_TASKS; i++)
        if (self->tasks[i].page)
            gtk_widget_set_sensitive (self->tasks[i].add_button, !busy ());

    adw_combo_row_set_selected (self->address_row, index_of (address_nicks, G_N_ELEMENTS (address_nicks), address));
    adw_combo_row_set_selected (self->language_row,
                                index_of (language_nicks, G_N_ELEMENTS (language_nicks), language));
    adw_action_row_set_subtitle (self->data_row, allowed);
    for (guint i = 0; i < G_N_ELEMENTS (areas); i++)
        adw_switch_row_set_active (self->area_rows[i], g_strv_contains ((const char *const *) access, areas[i].nick));
    for (guint i = 0; i < G_N_ELEMENTS (sources); i++)
        adw_switch_row_set_active (self->source_rows[i],
                                   g_strv_contains ((const char *const *) online, sources[i].nick));

    /* New SMS are read out only with access to the messages */
    adw_combo_row_set_selected (self->read_row, index_of (read_nicks, G_N_ELEMENTS (read_nicks), read));
    gtk_widget_set_sensitive (GTK_WIDGET (self->read_row), messages);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->read_row),
                                 messages ? P_("New SMS as they arrive, not during calls") : P_("Needs access to messages"));

    self->syncing = FALSE;
}

/* ----- The assistant on and off ----- */

static void
systemctl_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(CcAiPanel) self = user_data;
    g_autoptr(GError) error = NULL;

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error))
        g_warning ("systemctl failed: %s", error->message);

    /* Also on failure: the switch goes back to what is true */
    gtk_widget_set_sensitive (GTK_WIDGET (self->tasks[TASK_ASSISTANT].on_row), TRUE);
    sync_panel (self);
}

static void
set_assistant (CcAiPanel *self, gboolean on)
{
    /* Stopping the assistant stops its language model too (PartOf= in plinius-ai-llm.service) */
    const char *enable[] = { "systemctl", "--user", "enable", "--now", UNIT, NULL };
    const char *disable[] = { "systemctl", "--user", "disable", "--now", UNIT, NULL };
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;

    gtk_widget_set_sensitive (GTK_WIDGET (self->tasks[TASK_ASSISTANT].on_row), FALSE);
    process = g_subprocess_newv (on ? enable : disable,
                                 G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error);
    if (process == NULL) {
        g_warning ("Cannot run systemctl: %s", error->message);
        gtk_widget_set_sensitive (GTK_WIDGET (self->tasks[TASK_ASSISTANT].on_row), TRUE);
        sync_panel (self);
        return;
    }
    g_subprocess_wait_check_async (process, NULL, systemctl_done_cb, g_object_ref (self));
}

/* Also without a model: the assistant then waits for one (ConditionPathExists=) */
static void
on_assistant_changed (CcAiPanel *self)
{
    gboolean on = adw_switch_row_get_active (self->tasks[TASK_ASSISTANT].on_row);

    /* Set from the system (also late, as the switch passes it on): nothing to do */
    if (self->syncing || on == assistant_enabled ())
        return;
    set_assistant (self, on);
}

/* On and off: the setting, which plinius-dictated reads each time one dictates */
static void
on_corrections_changed (CcAiPanel *self)
{
    if (!self->syncing)
        g_settings_set_boolean (self->dictate, "apply-corrections",
                                adw_switch_row_get_active (self->tasks[TASK_DICTATION].on_row));
}

/* ----- The model of a task ----- */

static void
restarted_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error))
        g_warning ("Cannot restart the language model: %s", error->message);
}

/* The model server takes a new model only when it starts anew, and one that waited for a model
 * starts only now: the assistant restarted brings it along (Wants=, PartOf=) and warms it up. Not
 * on, nothing runs that needs it. The others' servers are only stopped: plinius-dictated starts the one
 * for dictation the next time one dictates, the Assistant app the one for pictures with the next question. */
static void
restart_server (TaskId task)
{
    const char *restart[] = { "systemctl", "--user", "restart", UNIT, NULL };
    const char *stop[] = { "systemctl", "--user", "stop",
                           task == TASK_IMAGE ? IMAGE_UNIT : DICTATION_UNIT, NULL };
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;

    if (task == TASK_ASSISTANT && !assistant_enabled ())
        return;
    process = g_subprocess_newv (task == TASK_ASSISTANT ? restart : stop,
                                 G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error);
    if (process == NULL) {
        g_warning ("Cannot run systemctl: %s", error->message);
        return;
    }
    g_subprocess_wait_check_async (process, NULL, restarted_cb, NULL);
}

/* The link in the models folder leads to target from now on (replaced at once, never missing); NULL: no
 * link. A model file there in place of the link is kept. */
static gboolean
set_link (const char *name, const char *keep_name, const char *target)
{
    g_autofree char *link = in_models_dir (name);
    g_autofree char *hidden = g_strdup_printf (".%s.new", name);
    g_autofree char *next = in_models_dir (hidden);
    GStatBuf st;

    if (g_lstat (link, &st) == 0 && S_ISREG (st.st_mode)) {
        g_autofree char *keep = in_models_dir (keep_name);

        if (g_file_test (keep, G_FILE_TEST_EXISTS) || g_rename (link, keep) != 0) {
            g_warning ("Cannot keep the model file %s", link);
            return FALSE;
        }
    }
    g_unlink (next);
    if (target == NULL) {
        g_unlink (link);
        return TRUE;
    }
    if (symlink (target, next) != 0 || g_rename (next, link) != 0) {
        g_warning ("Cannot link %s to %s: %s", link, target, g_strerror (errno));
        g_unlink (next);
        return FALSE;
    }
    return TRUE;
}

/* The task has this model from now on, image the part that reads pictures (NULL for a task without);
 * target NULL: none of its own, dictation has the voice assistant's then */
static void
choose_file (TaskId task, const char *target, const char *image)
{
    g_autofree char *dir = models_dir ();

    g_mkdir_with_parents (dir, 0755);
    if (tasks[task].image_link && !set_link (tasks[task].image_link, tasks[task].image_keep, image))
        return;
    if (set_link (tasks[task].link, tasks[task].keep, target))
        restart_server (task);
}

/* The task whose page a button, row or dialog belongs to */
static void
set_task (gpointer object, TaskId task)
{
    g_object_set_data (G_OBJECT (object), "plinius-task", GUINT_TO_POINTER (task));
}

static TaskId
task_of (gpointer object)
{
    return GPOINTER_TO_UINT (g_object_get_data (G_OBJECT (object), "plinius-task"));
}

static void
on_model_toggled (GtkCheckButton *check, CcAiPanel *self)
{
    Entry *e;

    if (self->syncing || !gtk_check_button_get_active (check))
        return;
    e = g_object_get_data (G_OBJECT (check), "plinius-entry");
    choose_file (task_of (check), e->path, e->image);
    sync_panel (self);
    rebuild_models (self);
}

static void
remove_response_cb (AdwAlertDialog *alert, const char *response, CcAiPanel *self)
{
    char **paths = g_object_get_data (G_OBJECT (alert), "plinius-paths");

    if (g_strcmp0 (response, "remove") != 0)
        return;
    for (guint i = 0; paths[i]; i++)
        if (g_unlink (paths[i]) != 0)
            g_warning ("Cannot remove %s: %s", paths[i], g_strerror (errno));
    sync_panel (self);
    rebuild_models (self);
}

/* The part that reads pictures of a model in the models folder, whichever page shows it */
static char *
image_part (const char *path)
{
    g_autofree char *base = g_path_get_basename (path);

    for (guint i = 0; i < G_N_ELEMENTS (image_catalog); i++)
        if (g_str_equal (image_catalog[i].file, base)) {
            g_autofree char *image = in_models_dir (image_catalog[i].image.file);

            return g_file_test (image, G_FILE_TEST_EXISTS) ? g_steal_pointer (&image) : NULL;
        }
    return image_beside (path, FALSE);
}

/* The files of the model that no task uses: both its parts, whichever page it is removed on */
static void
ask_remove (CcAiPanel *self, const char *name, const char *path)
{
    g_autofree char *image = image_part (path);
    const char *files[] = { path, image };
    g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();
    guint64 bytes = 0;
    g_autofree char *size = NULL;
    g_autofree char *body = NULL;
    AdwDialog *alert;

    for (guint i = 0; i < G_N_ELEMENTS (files) && files[i]; i++) {
        g_autofree char *real = real_file (files[i]);

        if (real && !in_use (real)) {
            g_strv_builder_add (builder, files[i]);
            bytes += file_size (files[i]);
        }
    }
    size = g_format_size (bytes);
    /* TRANSLATORS: %1$s is the model's name, %2$s its size, e.g. "3.3 GB" */
    body = g_strdup_printf (P_("%1$s is removed from the phone and frees %2$s. It can be downloaded again."),
                            name, size);
    alert = adw_alert_dialog_new (P_("Remove Language Model?"), body);
    adw_alert_dialog_add_responses (ADW_ALERT_DIALOG (alert), "cancel", P_("_Cancel"), "remove", P_("_Remove"), NULL);
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (alert), "remove", ADW_RESPONSE_DESTRUCTIVE);
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (alert), "cancel");
    g_object_set_data_full (G_OBJECT (alert), "plinius-paths", g_strv_builder_end (builder), (GDestroyNotify) g_strfreev);
    g_signal_connect_object (alert, "response", G_CALLBACK (remove_response_cb), self, 0);
    adw_dialog_present (alert, GTK_WIDGET (self));
}

static void ask_download (CcAiPanel *self, TaskId task, const Model *m);

static void
on_download_clicked (GtkButton *button, CcAiPanel *self)
{
    Entry *e = g_object_get_data (G_OBJECT (button), "plinius-entry");

    ask_download (self, task_of (button), e->model);
}

static GtkWidget *
icon_button (const char *icon, const char *tooltip)
{
    GtkWidget *button = gtk_button_new_from_icon_name (icon);

    gtk_widget_set_valign (button, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (button, "flat");
    gtk_widget_set_tooltip_text (button, tooltip);
    return button;
}

/* What a row says below the name, mostly nothing: the task's default, why a model cannot be
 * downloaded, how much of a stopped download is there */
static char *
entry_subtitle (TaskId task, Entry *e)
{
    g_autoptr(GStrvBuilder) lines = g_strv_builder_new ();
    g_auto(GStrv) parts = NULL;

    if (task == TASK_DICTATION ? e->same : e->model == tasks[task].catalog)
        g_strv_builder_add (lines, P_("Default"));
    if (!e->fits && !e->installed)
        g_strv_builder_add (lines, P_("Needs more memory than this phone has"));
    if (!e->installed && e->part > 0) {
        g_autofree char *have = g_format_size (e->part);
        g_autofree char *all = g_format_size (e->size);
        /* TRANSLATORS: bytes downloaded of all, e.g. "350 MB of 1.2 GB" */
        g_autofree char *text = g_strdup_printf (P_("%s of %s downloaded"), have, all);

        g_strv_builder_add (lines, text);
    }
    parts = g_strv_builder_end (lines);
    return g_strjoinv ("\n", parts);
}

/* ----- What we know of a model: the dialog of its row ----- */

/* A row of the facts: a title and the fact below it */
static void
add_fact (GtkWidget *list, const char *title, const char *fact)
{
    GtkWidget *row = adw_action_row_new ();

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), fact);
    gtk_widget_add_css_class (row, "property");
    gtk_list_box_append (GTK_LIST_BOX (list), row);
}

static void
facts_response_cb (AdwAlertDialog *alert, const char *response, CcAiPanel *self)
{
    const Model *m = g_object_get_data (G_OBJECT (alert), "plinius-model");

    if (g_strcmp0 (response, "remove") == 0)
        ask_remove (self, g_object_get_data (G_OBJECT (alert), "plinius-name"),
                    g_object_get_data (G_OBJECT (alert), "plinius-path"));
    else if (g_strcmp0 (response, "download") == 0 && !busy ())
        ask_download (self, task_of (alert), m);
}

/* The test's results, what was measured on this phone's processor, memory, size and license;
 * then Remove for a model in the folder that is not chosen, Download for one not there */
static void
show_facts (CcAiPanel *self, TaskId task, Entry *e)
{
    const Model *m = e->model;
    /* Measured writing text, not reading pictures */
    const Speed *speed = m && !m->image.file ? speed_of (m->file) : NULL;
    GtkWidget *list = gtk_list_box_new ();
    g_autofree char *subtitle = entry_subtitle (task, e);
    g_autofree char *size = g_format_size (e->size);
    g_autofree char *memory = g_format_size ((guint64) (e->size + tasks[task].extra));
    g_autofree char *kept = NULL;
    AdwDialog *alert;

    gtk_list_box_set_selection_mode (GTK_LIST_BOX (list), GTK_SELECTION_NONE);
    gtk_widget_add_css_class (list, "boxed-list");
    if (m && m->understood) {
        g_autofree char *understood = NULL;
        g_autofree char *languages = NULL;
        g_autofree char *details = NULL;

        /* TRANSLATORS: %1$u of %2$u spoken requests, e.g. "111 of 116 requests in nine languages" */
        understood = g_strdup_printf (P_("%1$u of %2$u requests in nine languages"), m->understood, TESTED_REQUESTS);
        add_fact (list, P_("Understood"), understood);
        /* TRANSLATORS: %1$u of %2$u requests */
        languages = g_strdup_printf (P_("%1$u of %2$u requests"), m->languages, TESTED_REQUESTS);
        add_fact (list, P_("Language Recognized"), languages);
        /* TRANSLATORS: %1$u of %2$u details right, e.g. "69 of 76 names, numbers, times and texts" */
        details = g_strdup_printf (P_("%1$u of %2$u names, numbers, times and texts"), m->details, TESTED_DETAILS);
        add_fact (list, P_("Details Right"), details);
    }
    if (speed) {
        g_autofree char *rate = NULL;

        /* TRANSLATORS: tokens (parts of words) a second, e.g. "Reads 233 and writes 21 tokens a second" */
        rate = g_strdup_printf (P_("Reads %.0f and writes %.0f tokens a second"), speed->read, speed->write);
        if (speed->understand > 0) {
            g_autofree char *both = NULL;

            /* TRANSLATORS: %1$.1f seconds to understand one request, %2$s the reading and writing rate */
            both = g_strdup_printf (P_("%1$.1f s to understand a request\n%2$s"), speed->understand, rate);
            add_fact (list, P_("Speed on This Phone"), both);
        } else {
            add_fact (list, P_("Speed on This Phone"), rate);
        }
    }
    kept = g_strdup_printf (P_(tasks[task].memory), memory);
    add_fact (list, P_("Memory"), kept);
    if (e->installed || !m) {
        add_fact (list, P_("Size"), size);
    } else {
        g_autofree char *left = g_format_size (e->missing);
        /* TRANSLATORS: %s is the download size, e.g. "3.3 GB" */
        g_autofree char *from = g_strdup_printf (P_("%s from Hugging Face"), left);

        add_fact (list, P_("Download"), from);
    }
    if (m)
        add_fact (list, P_("License"), m->license);

    alert = adw_alert_dialog_new (e->name, *subtitle ? subtitle : NULL);
    adw_alert_dialog_set_extra_child (ADW_ALERT_DIALOG (alert), list);
    adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "close", P_("_Close"));
    if (e->removable) {
        adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "remove", P_("_Remove"));
        adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (alert), "remove", ADW_RESPONSE_DESTRUCTIVE);
    } else if (!e->installed) {
        adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "download", P_("_Download"));
        adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (alert), "download", ADW_RESPONSE_SUGGESTED);
        adw_alert_dialog_set_response_enabled (ADW_ALERT_DIALOG (alert), "download", e->fits && !busy ());
    }
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (alert), "close");
    /* Copies: the rows may be made anew while the dialog is open */
    set_task (alert, task);
    g_object_set_data (G_OBJECT (alert), "plinius-model", (gpointer) m);
    g_object_set_data_full (G_OBJECT (alert), "plinius-name", g_strdup (e->name), g_free);
    g_object_set_data_full (G_OBJECT (alert), "plinius-path", g_strdup (e->path), g_free);
    g_signal_connect_object (alert, "response", G_CALLBACK (facts_response_cb), self, 0);
    adw_dialog_present (alert, GTK_WIDGET (self));
}

static void
on_entry_activated (AdwActionRow *row, CcAiPanel *self)
{
    show_facts (self, task_of (row), g_object_get_data (G_OBJECT (row), "plinius-entry"));
}

/* The task's rows anew from the folder: a tap on a row shows what we know of the model; on its right the
 * choice of an installed model, or the download of one not there, in one column */
static void
rebuild_task (CcAiPanel *self, TaskId task)
{
    TaskPage *t = &self->tasks[task];
    GtkCheckButton *group = NULL;

    for (guint i = 0; i < t->model_rows->len; i++)
        adw_preferences_group_remove (t->models_group, t->model_rows->pdata[i]);
    g_ptr_array_set_size (t->model_rows, 0);
    g_clear_pointer (&t->entries, g_ptr_array_unref);
    t->entries = collect_entries (task);

    self->syncing = TRUE;
    for (guint i = 0; i < t->entries->len; i++) {
        Entry *e = t->entries->pdata[i];
        GtkWidget *row = adw_action_row_new ();
        GtkWidget *suffix;
        g_autofree char *subtitle = entry_subtitle (task, e);

        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), e->name);
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
        if (e->installed) {
            suffix = gtk_check_button_new ();
            gtk_check_button_set_group (GTK_CHECK_BUTTON (suffix), group);
            group = group ? group : GTK_CHECK_BUTTON (suffix);
            gtk_check_button_set_active (GTK_CHECK_BUTTON (suffix), e->active);
            gtk_widget_set_tooltip_text (suffix, P_("Use This Model"));
            g_signal_connect (suffix, "toggled", G_CALLBACK (on_model_toggled), self);
        } else {
            suffix = icon_button ("folder-download-symbolic", P_("Download"));
            gtk_widget_set_sensitive (suffix, !busy () && e->fits);
            g_signal_connect (suffix, "clicked", G_CALLBACK (on_download_clicked), self);
        }
        gtk_widget_set_valign (suffix, GTK_ALIGN_CENTER);
        gtk_widget_set_halign (suffix, GTK_ALIGN_CENTER);
        set_task (suffix, task);
        g_object_set_data (G_OBJECT (suffix), "plinius-entry", e);
        gtk_size_group_add_widget (t->suffixes, suffix);
        adw_action_row_add_suffix (ADW_ACTION_ROW (row), suffix);
        if (e->same) {
            /* No model, nothing to tell: a tap chooses it */
            adw_action_row_set_activatable_widget (ADW_ACTION_ROW (row), suffix);
        } else {
            gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
            set_task (row, task);
            g_object_set_data (G_OBJECT (row), "plinius-entry", e);
            g_signal_connect (row, "activated", G_CALLBACK (on_entry_activated), self);
        }
        adw_preferences_group_add (t->models_group, row);
        g_ptr_array_add (t->model_rows, row);
    }
    self->syncing = FALSE;
}

static void
rebuild_models (CcAiPanel *self)
{
    for (guint i = 0; i < N_TASKS; i++)
        if (self->tasks[i].page)
            rebuild_task (self, i);
}

/* ----- The folders of the models ----- */

/* The chosen file is gone (removed by hand): the default model in its place, if it is there, else no
 * model; for dictation its default, the assistant's model */
static void
replace_missing_model (TaskId task)
{
    const Model *m = tasks[task].catalog;
    const char *links[] = { tasks[task].link, tasks[task].image_link };
    g_autofree char *chosen = chosen_file (task);
    g_autofree char *path = in_models_dir (m->file);
    g_autofree char *image = m->image.file ? in_models_dir (m->image.file) : NULL;
    g_autofree char *there = real_file (path);
    g_autofree char *image_there = image ? real_file (image) : NULL;
    gboolean set = FALSE;

    for (guint i = 0; i < G_N_ELEMENTS (links) && links[i]; i++) {
        g_autofree char *link = in_models_dir (links[i]);

        set |= g_file_test (link, G_FILE_TEST_IS_SYMLINK);
    }
    if (chosen || !set)
        return;
    if (task == TASK_DICTATION)
        choose_file (task, NULL, NULL);
    else if (there && (!image || image_there))
        choose_file (task, path, image);
    else if (task == TASK_IMAGE)
        choose_file (task, NULL, NULL);
}

static void watch_folders (CcAiPanel *self);

static gboolean
folders_changed (gpointer data)
{
    CcAiPanel *self = data;

    self->changed_id = 0;
    for (guint i = 0; i < N_TASKS; i++)
        replace_missing_model (i);
    sync_panel (self);
    rebuild_models (self);
    /* A model llama.cpp downloaded brings folders of its own */
    watch_folders (self);
    return G_SOURCE_REMOVE;
}

/* A file or folder that came or went, not one being written; what changes at once is one change */
static void
on_folder_event (GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event, CcAiPanel *self)
{
    g_autofree char *name = g_file_get_basename (file);

    if (g_str_has_suffix (name, ".part"))
        return;
    if (event != G_FILE_MONITOR_EVENT_CREATED && event != G_FILE_MONITOR_EVENT_DELETED &&
        event != G_FILE_MONITOR_EVENT_CHANGES_DONE_HINT)
        return;
    if (self->changed_id == 0)
        self->changed_id = g_timeout_add (300, folders_changed, self);
}

static void
watch (CcAiPanel *self, const char *dir)
{
    g_autoptr(GFile) file = g_file_new_for_path (dir);
    g_autoptr(GFileMonitor) monitor = g_file_monitor_directory (file, G_FILE_MONITOR_NONE, NULL, NULL);

    if (monitor == NULL)
        return;
    g_signal_connect_object (monitor, "changed", G_CALLBACK (on_folder_event), self, 0);
    g_ptr_array_add (self->monitors, g_steal_pointer (&monitor));
}

/* The models folder, and llama.cpp's with every folder down to the files */
static void
watch_folders (CcAiPanel *self)
{
    g_autofree char *dir = models_dir ();
    g_autofree char *hub = hub_dir ();
    g_autoptr(GPtrArray) repos = children (hub);
    g_autoptr(GPtrArray) revisions = hub_revisions ();

    g_ptr_array_set_size (self->monitors, 0);
    watch (self, dir);
    watch (self, hub);
    for (guint i = 0; i < repos->len; i++) {
        g_autofree char *snapshots = g_build_filename (repos->pdata[i], "snapshots", NULL);

        watch (self, snapshots);
    }
    for (guint i = 0; i < revisions->len; i++)
        watch (self, revisions->pdata[i]);
}

/* ----- Downloading a model ----- */

static char *
part_path (const char *file)
{
    g_autofree char *part = g_strconcat (file, ".part", NULL);

    return in_models_dir (part);
}

/* The model's next file that is not there, from the i-th on; 2: all are */
static guint
next_missing (const Model *m, guint i)
{
    for (; i < 2 && file_of (m, i).file; i++) {
        g_autofree char *path = in_models_dir (file_of (m, i).file);
        g_autofree char *real = real_file (path);

        if (real == NULL)
            return i;
    }
    return 2;
}

static gboolean poll_download (gpointer data);

/* The progress row as the download is: shown and kept up to date while there is one */
static void
show_download (CcAiPanel *self)
{
    for (guint i = 0; i < N_TASKS; i++)
        if (self->tasks[i].page) {
            gtk_widget_set_visible (GTK_WIDGET (self->tasks[i].progress_row), busy ());
            gtk_widget_set_sensitive (self->tasks[i].add_button, !busy ());
        }
    if (!busy ()) {
        g_clear_handle_id (&self->poll_id, g_source_remove);
        return;
    }
    if (self->poll_id == 0)
        self->poll_id = g_timeout_add (500, poll_download, self);
    poll_download (self);
}

/* The download ends: with an error to show, or none (done or stopped). The panel showing it, if
 * one is open, shows the models anew; the error is in the log either way. */
static void
download_finished (const char *heading, const char *message)
{
    CcAiPanel *self = download.panel;

    download.model = NULL;
    download.checking = FALSE;
    g_clear_object (&download.curl);
    g_clear_pointer (&download.copy_name, g_free);
    g_clear_pointer (&download.copies, g_ptr_array_unref);
    g_clear_pointer (&download.add_path, g_free);
    g_clear_pointer (&download.add_image, g_free);
    if (self == NULL)
        return;
    show_download (self);
    sync_panel (self);
    rebuild_models (self);
    if (heading) {
        AdwDialog *alert = adw_alert_dialog_new (heading, message);

        adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "close", P_("_Close"));
        adw_dialog_present (alert, GTK_WIDGET (self));
    }
}

/* The progress row of every page: they show the same download */
static void
show_progress (CcAiPanel *self, const char *title, double fraction, const char *text)
{
    for (guint i = 0; i < N_TASKS; i++) {
        TaskPage *t = &self->tasks[i];

        if (t->page == NULL)
            continue;
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (t->progress_row), title);
        gtk_progress_bar_set_fraction (t->bar, fraction);
        adw_action_row_set_subtitle (t->progress_row, text);
    }
}

/* The bar and the amount of this step; rate and time left only while bytes come, never at the end */
static gboolean
poll_download (gpointer data)
{
    CcAiPanel *self = data;
    const Model *m = download.model;
    Part file;
    gint64 now = g_get_monotonic_time ();
    guint64 done;
    g_autofree char *have = NULL;
    g_autofree char *all = NULL;
    g_autofree char *amount = NULL;
    g_autofree char *title = NULL;

    /* Ended where another panel showed it */
    if (!busy ()) {
        self->poll_id = 0;
        for (guint i = 0; i < N_TASKS; i++)
            if (self->tasks[i].page)
                gtk_widget_set_visible (GTK_WIDGET (self->tasks[i].progress_row), FALSE);
        return G_SOURCE_REMOVE;
    }
    /* A file of one's own being copied: one step */
    if (m == NULL) {
        all = g_format_size (download.copy_size);
        have = g_format_size (download.copied);
        /* TRANSLATORS: %s is the model's name */
        title = g_strdup_printf (P_("Adding %s"), download.copy_name);
        amount = g_strdup_printf (P_("%s of %s"), have, all);
        show_progress (self, title, download.copy_size ? (double) download.copied / download.copy_size : 0, amount);
        return G_SOURCE_CONTINUE;
    }
    file = file_of (m, download.file);
    all = g_format_size (file.size);
    if (download.checking) {
        done = MIN ((guint64) g_atomic_int_get (&download.checked_kib) * 1024, file.size);
        /* TRANSLATORS: %1$u and %2$u are numbers, %3$s is the model's name */
        title = g_strdup_printf (P_("Step %1$u of %2$u: Checking %3$s"), download.step, download.steps, m->name);
    } else {
        g_autofree char *part = part_path (file.file);

        done = MIN (file_size (part), file.size);
        /* TRANSLATORS: %1$u and %2$u are numbers, %3$s is the model's name */
        title = g_strdup_printf (P_("Step %1$u of %2$u: Downloading %3$s"), download.step, download.steps, m->name);
    }
    have = g_format_size (done);
    amount = g_strdup_printf (P_("%s of %s"), have, all);
    if (!download.checking && done < file.size && now - download.rate_since >= RATE_AFTER_US
        && done > download.rate_start) {
        double rate = (done - download.rate_start) / ((now - download.rate_since) / (double) G_USEC_PER_SEC);
        guint left = (guint) ((file.size - done) / rate);
        g_autofree char *speed = g_format_size ((guint64) rate);
        g_autofree char *eta = NULL;
        g_autofree char *text = NULL;

        if (left < 60)
            eta = g_strdup (P_("less than a minute left"));
        else
            eta = g_strdup_printf (NP_("about %u minute left", "about %u minutes left", (left + 30) / 60),
                                   (left + 30) / 60);
        text = g_strdup_printf (P_("%s · %s/s · %s"), amount, speed, eta);
        show_progress (self, title, (double) done / file.size, text);
    } else {
        show_progress (self, title, (double) done / file.size, amount);
    }
    return G_SOURCE_CONTINUE;
}

typedef struct {
    char *path;
    char *sha256;
} Check;

static void
check_free (gpointer data)
{
    Check *c = data;

    g_free (c->path);
    g_free (c->sha256);
    g_free (c);
}

/* In a thread: whether the downloaded file has its SHA-256 */
static void
check_thread (GTask *task, gpointer source, gpointer data, GCancellable *cancellable)
{
    Check *c = data;
    g_autoptr(GChecksum) sum = g_checksum_new (G_CHECKSUM_SHA256);
    g_autoptr(GFile) file = g_file_new_for_path (c->path);
    g_autoptr(GFileInputStream) in = g_file_read (file, cancellable, NULL);
    guint64 read = 0;
    guchar buf[65536];
    gssize n;

    while (in && (n = g_input_stream_read (G_INPUT_STREAM (in), buf, sizeof buf, cancellable, NULL)) > 0) {
        g_checksum_update (sum, buf, n);
        read += n;
        g_atomic_int_set (&download.checked_kib, (gint) (read / 1024));
    }
    if (g_task_return_error_if_cancelled (task))
        return;
    g_task_return_boolean (task, in && g_str_equal (g_checksum_get_string (sum), c->sha256));
}

static void fetch_file (void);

static void
check_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    gboolean ok = g_task_propagate_boolean (G_TASK (result), &error);
    const Model *m = download.model;
    Part file;
    g_autofree char *part = NULL;
    g_autofree char *path = NULL;
    g_autofree char *image = NULL;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    file = file_of (m, download.file);
    part = part_path (file.file);
    if (!ok) {
        g_warning ("%s is not the file it should be", file.url);
        g_unlink (part);
        download_finished (P_("Language Model Not Installed"),
                           P_("The downloaded file is not the one expected. Try again later."));
        return;
    }
    path = in_models_dir (file.file);
    if (g_rename (part, path) != 0) {
        g_warning ("Cannot put %s in place: %s", path, g_strerror (errno));
        download_finished (P_("Language Model Not Installed"), P_("The model could not be stored on the phone."));
        return;
    }
    download.file = next_missing (m, download.file + 1);
    if (download.file < 2) {
        fetch_file ();
        return;
    }
    /* Chosen, and the assistant, if on, starts with it */
    g_free (path);
    path = in_models_dir (m->file);
    image = m->image.file ? in_models_dir (m->image.file) : NULL;
    choose_file (download.task, path, image);
    download_finished (NULL, NULL);
}

static void
start_check (void)
{
    Check *c = g_new0 (Check, 1);
    g_autoptr(GTask) task = g_task_new (NULL, download.cancellable, check_done_cb, NULL);

    download.checking = TRUE;
    download.step++;
    g_atomic_int_set (&download.checked_kib, 0);
    c->path = part_path (file_of (download.model, download.file).file);
    c->sha256 = g_strdup (file_of (download.model, download.file).sha256);
    g_task_set_task_data (task, c, check_free);
    g_task_run_in_thread (task, check_thread);
    if (download.panel)
        poll_download (download.panel);
}

static void
curl_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error)) {
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            return;
        g_warning ("Download failed: %s", error->message);
        download_finished (P_("Download Failed"),
                           P_("Check the internet connection and try again. The download goes on where it stopped."));
        return;
    }
    g_clear_object (&download.curl);
    start_check ();
}

/* In curl before it runs: it ends with GNOME Settings, so a download never goes on unseen, beside
 * the next one */
static void
die_with_parent (gpointer data)
{
    prctl (PR_SET_PDEATHSIG, SIGTERM);
}

/* The model's file now: curl, https only (also after a redirect), on from what is there in
 * <file>.part; all there already is a check that was stopped */
static void
fetch_file (void)
{
    g_autoptr(GSubprocessLauncher) launcher = NULL;
    g_autoptr(GError) error = NULL;
    Part file = file_of (download.model, download.file);
    g_autofree char *part = part_path (file.file);

    download.checking = FALSE;
    download.step++;
    download.rate_since = g_get_monotonic_time ();
    download.rate_start = file_size (part);
    if (download.rate_start >= file.size) {
        start_check ();
        return;
    }
    launcher = g_subprocess_launcher_new (G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE);
    g_subprocess_launcher_set_child_setup (launcher, die_with_parent, NULL, NULL);
    download.curl = g_subprocess_launcher_spawn (launcher, &error, "curl", "-fsSL", "--proto", "=https",
                                                 "--proto-redir", "=https", "--retry", "2", "--connect-timeout",
                                                 "20", "-C", "-", "-o", part, file.url, NULL);
    if (download.curl == NULL) {
        g_warning ("Cannot run curl: %s", error->message);
        download_finished (P_("Download Failed"), P_("The download could not be started."));
        return;
    }
    g_subprocess_wait_check_async (download.curl, download.cancellable, curl_done_cb, NULL);
}

/* The files of the model that are not there, one after the other */
static void
start_download (CcAiPanel *self, TaskId task, const Model *m)
{
    if (download.cancellable == NULL)
        download.cancellable = g_cancellable_new ();
    download.model = m;
    download.task = task;
    download.file = next_missing (m, 0);
    download.step = 0;
    download.steps = download.file == 0 && next_missing (m, 1) == 1 ? 4 : 2;
    fetch_file ();
    rebuild_models (self);
    show_download (self);
}

/* Stops the download; what came stays in <file>.part for the next time */
static void
on_stop_clicked (CcAiPanel *self)
{
    g_cancellable_cancel (download.cancellable);
    g_clear_object (&download.cancellable);
    if (download.curl)
        g_subprocess_force_exit (download.curl);
    download_finished (NULL, NULL);
}

static void
download_response_cb (AdwAlertDialog *alert, const char *response, CcAiPanel *self)
{
    const Model *m = g_object_get_data (G_OBJECT (alert), "plinius-model");

    if (g_strcmp0 (response, "download") == 0 && !busy ())
        start_download (self, task_of (alert), m);
}

/* Free bytes where the models go; unknown counts as enough */
static guint64
free_space (const char *dir)
{
    g_autoptr(GFile) file = g_file_new_for_path (dir);
    g_autoptr(GFileInfo) info = g_file_query_filesystem_info (file, G_FILE_ATTRIBUTE_FILESYSTEM_FREE, NULL, NULL);

    return info ? g_file_info_get_attribute_uint64 (info, G_FILE_ATTRIBUTE_FILESYSTEM_FREE) : G_MAXUINT64;
}

/* A dialog with only Close */
static void
tell (CcAiPanel *self, const char *heading, const char *body)
{
    AdwDialog *alert = adw_alert_dialog_new (heading, body);

    adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "close", P_("_Close"));
    adw_dialog_present (alert, GTK_WIDGET (self));
}

/* Whether need bytes are free in the models folder; if not, says so */
static gboolean
enough_storage (CcAiPanel *self, const char *name, guint64 need)
{
    g_autofree char *dir = models_dir ();
    guint64 free;
    g_autofree char *needed = NULL;
    g_autofree char *left = NULL;
    g_autofree char *body = NULL;

    g_mkdir_with_parents (dir, 0755);
    free = free_space (dir);
    if (free >= need)
        return TRUE;
    needed = g_format_size (need);
    left = g_format_size (free);
    /* TRANSLATORS: %1$s is the model's name, %2$s the storage it needs, %3$s the free storage */
    body = g_strdup_printf (P_("%1$s needs %2$s of free storage, %3$s are free. Remove files or apps first."),
                            name, needed, left);
    tell (self, P_("Not Enough Storage"), body);
    return FALSE;
}

/* The size and where it comes from, then the download; or why it does not fit */
static void
ask_download (CcAiPanel *self, TaskId task, const Model *m)
{
    guint64 bytes = 0, need = 0;
    g_autofree char *size = NULL;
    g_autofree char *body = NULL;
    AdwDialog *alert;

    for (guint i = next_missing (m, 0); i < 2; i = next_missing (m, i + 1)) {
        Part file = file_of (m, i);
        g_autofree char *part = part_path (file.file);

        bytes += file.size;
        need += file.size - MIN (file_size (part), file.size);
    }
    size = g_format_size (bytes);
    if (!enough_storage (self, m->name, need))
        return;
    /* TRANSLATORS: %1$s is the model's name, %2$s the download size, e.g. "3.3 GB" */
    body = g_strdup_printf (P_("%1$s is downloaded now from Hugging Face (%2$s). Hugging Face sees the phone's "
                               "internet address, no account is needed. The model then works on the phone "
                               "only, without the internet."),
                            m->name, size);
    alert = adw_alert_dialog_new (P_("Download Language Model?"), body);
    adw_alert_dialog_add_responses (ADW_ALERT_DIALOG (alert), "cancel", P_("_Cancel"), "download", P_("_Download"),
                                    NULL);
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (alert), "download", ADW_RESPONSE_SUGGESTED);
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (alert), "cancel");
    set_task (alert, task);
    g_object_set_data (G_OBJECT (alert), "plinius-model", (gpointer) m);
    g_signal_connect_object (alert, "response", G_CALLBACK (download_response_cb), self, 0);
    adw_dialog_present (alert, GTK_WIDGET (self));
}

/* ----- Adding a model file of one's own ----- */

/* Whether the file starts as a GGUF file does: the format llama.cpp loads */
static gboolean
is_gguf (const char *path)
{
    g_autoptr(GFile) file = g_file_new_for_path (path);
    g_autoptr(GFileInputStream) in = g_file_read (file, NULL, NULL);
    char magic[4];
    gsize n = 0;

    return in && g_input_stream_read_all (G_INPUT_STREAM (in), magic, sizeof magic, &n, NULL, NULL) &&
           n == sizeof magic && memcmp (magic, "GGUF", sizeof magic) == 0;
}

/* The file is in the models folder: chosen for the task */
static void
added (TaskId task, const char *path, const char *image)
{
    CcAiPanel *self = download.panel;

    choose_file (task, path, image);
    if (self) {
        sync_panel (self);
        rebuild_models (self);
    }
}

static void
copy_progress_cb (goffset current, goffset total, gpointer data)
{
    download.copied = download.copied_before + current;
}

static void
copy_free (gpointer data)
{
    Copy *c = data;

    g_free (c->from);
    g_free (c->to);
    g_free (c);
}

static void copy_next (void);

static void
copy_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autofree char *part = user_data;
    g_autofree char *path = g_strndup (part, strlen (part) - strlen (".part"));
    g_autofree char *model = NULL;
    g_autofree char *image = NULL;
    g_autoptr(GError) error = NULL;

    if (!g_file_copy_finish (G_FILE (source), result, &error)) {
        /* Stopped: the copy is already over for the panel, only its piece goes */
        g_unlink (part);
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            return;
        g_warning ("Cannot copy %s: %s", g_file_peek_path (G_FILE (source)), error->message);
        download_finished (P_("Model Not Added"), P_("The model could not be stored on the phone."));
        return;
    }
    if (g_rename (part, path) != 0) {
        g_warning ("Cannot put %s in place: %s", path, g_strerror (errno));
        g_unlink (part);
        download_finished (P_("Model Not Added"), P_("The model could not be stored on the phone."));
        return;
    }
    download.copied_before += file_size (path);
    g_ptr_array_remove_index (download.copies, 0);
    if (download.copies->len > 0) {
        copy_next ();
        return;
    }
    model = g_steal_pointer (&download.add_path);
    image = g_steal_pointer (&download.add_image);
    download_finished (NULL, NULL);
    added (download.task, model, image);
}

/* The first of the files to copy, as <file>.part first */
static void
copy_next (void)
{
    Copy *c = download.copies->pdata[0];
    g_autofree char *part = g_strconcat (c->to, ".part", NULL);
    g_autoptr(GFile) from = g_file_new_for_path (c->from);
    g_autoptr(GFile) to = g_file_new_for_path (part);

    g_file_copy_async (from, to, G_FILE_COPY_OVERWRITE, G_PRIORITY_DEFAULT, download.cancellable,
                       copy_progress_cb, NULL, copy_done_cb, g_strdup (part));
}

/* The names in the models folder that are a task's: its link, and what is kept in place of one */
static gboolean
is_own_name (const char *name)
{
    for (guint i = 0; i < N_TASKS; i++)
        if (g_str_equal (name, tasks[i].keep) || g_strcmp0 (name, tasks[i].image_keep) == 0)
            return TRUE;
    return is_link (name);
}

/* Whether to is free for the file, or the file itself already */
static gboolean
can_take (const char *from, const char *to)
{
    g_autofree char *base = g_path_get_basename (to);
    GStatBuf a, b;

    if (g_stat (to, &a) == 0)
        return g_stat (from, &b) == 0 && a.st_dev == b.st_dev && a.st_ino == b.st_ino;
    return !is_own_name (base) && !in_catalog (base);
}

/* Into the models folder: as a second name of the same file where it can (the same file system,
 * at once and without more storage), copied otherwise; for pictures with the part that reads them,
 * which lies beside it */
static void
add_file (CcAiPanel *self, TaskId task, const char *path)
{
    g_autofree char *dir = models_dir ();
    g_autofree char *base = g_path_get_basename (path);
    g_autofree char *image = NULL;
    g_autofree char *dest = NULL;
    g_autofree char *image_dest = NULL;
    g_autoptr(GPtrArray) copies = g_ptr_array_new_with_free_func (copy_free);
    guint64 need = 0;

    if (!is_gguf (path) || file_kind (path) != FILE_TEXT) {
        tell (self, P_("Model Not Added"), P_("The file is no language model in the GGUF format."));
        return;
    }
    if (tasks[task].image_link && !(image = image_beside (path, TRUE))) {
        tell (self, P_("Model Not Added"),
              P_("The part of the model that reads pictures (mmproj) is not in the same folder."));
        return;
    }
    if (!g_str_has_suffix (base, ".gguf")) {
        g_autofree char *named = g_strconcat (base, ".gguf", NULL);

        g_free (base);
        base = g_steal_pointer (&named);
    }
    g_mkdir_with_parents (dir, 0755);
    dest = g_build_filename (dir, base, NULL);
    if (image) {
        g_autofree char *named = g_strconcat ("mmproj-", base, NULL);

        image_dest = g_build_filename (dir, named, NULL);
    }
    if (!can_take (path, dest) || (image && !can_take (image, image_dest))) {
        tell (self, P_("Model Not Added"), P_("A model file of this name is there already."));
        return;
    }
    for (guint i = 0; i < (image ? 2 : 1); i++) {
        const char *from = i == 0 ? path : image;
        const char *to = i == 0 ? dest : image_dest;
        Copy *c;

        if (g_file_test (to, G_FILE_TEST_EXISTS) || link (from, to) == 0)
            continue;
        c = g_new0 (Copy, 1);
        c->from = g_strdup (from);
        c->to = g_strdup (to);
        g_ptr_array_add (copies, c);
        need += file_size (from);
    }
    if (copies->len == 0) {
        added (task, dest, image_dest);
        return;
    }
    if (!enough_storage (self, base, need))
        return;

    if (download.cancellable == NULL)
        download.cancellable = g_cancellable_new ();
    download.task = task;
    download.copy_name = model_name (dest);
    download.copies = g_steal_pointer (&copies);
    download.add_path = g_steal_pointer (&dest);
    download.add_image = g_steal_pointer (&image_dest);
    download.copy_size = need;
    download.copied = download.copied_before = 0;
    copy_next ();
    sync_panel (self);
    rebuild_models (self);
    show_download (self);
}

static void
on_add_chosen (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(CcAiPanel) self = user_data;
    g_autoptr(GFile) file = gtk_file_dialog_open_finish (GTK_FILE_DIALOG (source), result, NULL);
    g_autofree char *path = file ? g_file_get_path (file) : NULL;

    /* Cancelled, or no local file */
    if (path && !busy ())
        add_file (self, task_of (source), path);
}

/* A file dialog for .gguf files, starting in the home folder */
static void
on_add_clicked (GtkButton *button, CcAiPanel *self)
{
    g_autoptr(GtkFileDialog) dialog = gtk_file_dialog_new ();
    g_autoptr(GtkFileFilter) filter = gtk_file_filter_new ();
    g_autoptr(GListStore) filters = g_list_store_new (GTK_TYPE_FILE_FILTER);
    g_autoptr(GFile) home = g_file_new_for_path (g_get_home_dir ());
    GtkRoot *root = gtk_widget_get_root (GTK_WIDGET (self));

    gtk_file_filter_set_name (filter, P_("Language Models"));
    gtk_file_filter_add_pattern (filter, "*.gguf");
    g_list_store_append (filters, filter);
    gtk_file_dialog_set_filters (dialog, G_LIST_MODEL (filters));
    gtk_file_dialog_set_title (dialog, P_("Add Language Model"));
    gtk_file_dialog_set_initial_folder (dialog, home);
    set_task (dialog, task_of (button));
    gtk_file_dialog_open (dialog, GTK_IS_WINDOW (root) ? GTK_WINDOW (root) : NULL, NULL, on_add_chosen,
                          g_object_ref (self));
}

/* ----- Conversation, data and sources ----- */

static void
on_address_selected (CcAiPanel *self)
{
    guint i = adw_combo_row_get_selected (self->address_row);

    if (!self->syncing && i < G_N_ELEMENTS (address_nicks))
        g_settings_set_string (self->settings, "address", address_nicks[i]);
}

static void
on_language_selected (CcAiPanel *self)
{
    guint i = adw_combo_row_get_selected (self->language_row);

    if (!self->syncing && i < G_N_ELEMENTS (language_nicks))
        g_settings_set_string (self->settings, "language", language_nicks[i]);
}

/* The areas switched on, in the order of the rows */
static void
on_area_changed (CcAiPanel *self)
{
    g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();
    g_auto(GStrv) access = NULL;

    if (self->syncing)
        return;

    for (guint i = 0; i < G_N_ELEMENTS (areas); i++)
        if (adw_switch_row_get_active (self->area_rows[i]))
            g_strv_builder_add (builder, areas[i].nick);
    access = g_strv_builder_end (builder);
    g_settings_set_strv (self->settings, "data-access", (const char *const *) access);
}

/* The online sources switched on, in the order of the rows */
static void
on_source_changed (CcAiPanel *self)
{
    g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();
    g_auto(GStrv) online = NULL;

    if (self->syncing)
        return;

    for (guint i = 0; i < G_N_ELEMENTS (sources); i++)
        if (adw_switch_row_get_active (self->source_rows[i]))
            g_strv_builder_add (builder, sources[i].nick);
    online = g_strv_builder_end (builder);
    g_settings_set_strv (self->settings, "online-sources", (const char *const *) online);
}

static void
on_read_selected (CcAiPanel *self)
{
    guint i = adw_combo_row_get_selected (self->read_row);

    if (!self->syncing && i < G_N_ELEMENTS (read_nicks))
        g_settings_set_string (self->settings, "read-messages", read_nicks[i]);
}

/* ----- Building the pages ----- */

static AdwComboRow *
combo_row (const char *title, const char *const *labels)
{
    AdwComboRow *row = ADW_COMBO_ROW (adw_combo_row_new ());
    g_autoptr(GtkStringList) model = gtk_string_list_new (labels);

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_combo_row_set_model (row, G_LIST_MODEL (model));
    return row;
}

static AdwSwitchRow *
switch_row (const char *title, const char *subtitle)
{
    AdwSwitchRow *row = ADW_SWITCH_ROW (adw_switch_row_new ());

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    return row;
}

/* A row that opens a page of the panel */
static AdwActionRow *
page_row (const char *title)
{
    AdwActionRow *row = ADW_ACTION_ROW (adw_action_row_new ());

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_add_suffix (row, gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    return row;
}

/* A page of the panel; end, if not NULL, at the end of its header bar */
static AdwNavigationPage *
subpage (CcAiPanel *self, const char *title, const char *tag, GtkWidget *content, GtkWidget *end)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *header = adw_header_bar_new ();
    AdwNavigationPage *page;

    if (end)
        adw_header_bar_pack_end (ADW_HEADER_BAR (header), end);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), header);
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), content);
    page = adw_navigation_page_new (toolbar, title);
    adw_navigation_page_set_tag (page, tag);
    cc_panel_add_subpage (CC_PANEL (self), tag, page);
    return page;
}

static void
on_task_row_activated (AdwActionRow *row, CcAiPanel *self)
{
    TaskId task = task_of (row);

    rebuild_task (self, task);
    cc_panel_push_subpage (CC_PANEL (self), self->tasks[task].page);
}

/* The task's row in the panel, and its page: on_row, the task on and off (NULL without), the download's progress,
 * then the models */
static void
build_task (CcAiPanel *self, TaskId task, AdwPreferencesGroup *group, AdwSwitchRow *on_row)
{
    TaskPage *t = &self->tasks[task];
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *progress = adw_preferences_group_new ();
    GtkWidget *bar = gtk_progress_bar_new ();
    GtkWidget *stop = gtk_button_new_with_mnemonic (P_("_Cancel"));

    t->row = page_row (P_(tasks[task].title));
    adw_action_row_add_prefix (t->row, gtk_image_new_from_icon_name (tasks[task].icon));
    set_task (t->row, task);
    g_signal_connect (t->row, "activated", G_CALLBACK (on_task_row_activated), self);
    adw_preferences_group_add (group, GTK_WIDGET (t->row));

    if (on_row) {
        GtkWidget *on_group = adw_preferences_group_new ();

        t->on_row = on_row;
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (on_group), GTK_WIDGET (on_row));
        adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (on_group));
    }

    t->progress_row = ADW_ACTION_ROW (adw_action_row_new ());
    t->bar = GTK_PROGRESS_BAR (bar);
    gtk_widget_set_valign (bar, GTK_ALIGN_CENTER);
    gtk_widget_set_size_request (bar, 96, -1);
    adw_action_row_add_suffix (t->progress_row, bar);
    gtk_widget_set_valign (stop, GTK_ALIGN_CENTER);
    g_signal_connect_swapped (stop, "clicked", G_CALLBACK (on_stop_clicked), self);
    adw_action_row_add_suffix (t->progress_row, stop);
    gtk_widget_set_visible (GTK_WIDGET (t->progress_row), FALSE);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (progress), GTK_WIDGET (t->progress_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (progress));

    t->models_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_description (t->models_group, P_(tasks[task].description));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), t->models_group);
    t->model_rows = g_ptr_array_new ();
    t->suffixes = gtk_size_group_new (GTK_SIZE_GROUP_HORIZONTAL);

    /* A model file of one's own, from anywhere on the phone */
    t->add_button = gtk_button_new_from_icon_name ("list-add-symbolic");
    gtk_widget_set_tooltip_text (t->add_button, P_("Add Language Model"));
    set_task (t->add_button, task);
    g_signal_connect (t->add_button, "clicked", G_CALLBACK (on_add_clicked), self);

    t->page = subpage (self, P_(tasks[task].title), tasks[task].tag, page, t->add_button);
}

/* Spoken corrections, the part of dictation that asks a language model, are there */
static gboolean
has_dictation (void)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, DICTATE_SCHEMA, TRUE) : NULL;

    return schema && g_settings_schema_has_key (schema, "apply-corrections");
}

static void
on_data_row_activated (CcAiPanel *self)
{
    cc_panel_push_subpage (CC_PANEL (self), self->data_page);
}

/* What the assistant may read and use: one switch per area, read by it at every press */
static void
build_data_page (CcAiPanel *self)
{
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *group = adw_preferences_group_new ();

    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (group),
                                           P_("The assistant reads and uses only what is switched on here."));
    for (guint i = 0; i < G_N_ELEMENTS (areas); i++) {
        self->area_rows[i] = switch_row (P_(areas[i].title), P_(areas[i].subtitle));
        adw_action_row_add_prefix (ADW_ACTION_ROW (self->area_rows[i]), gtk_image_new_from_icon_name (areas[i].icon));
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (self->area_rows[i]));
    }
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (group));
    self->data_page = subpage (self, P_("Access to Your Data"), "ai-data-access", page, NULL);
}

static void
cc_ai_panel_dispose (GObject *object)
{
    CcAiPanel *self = CC_AI_PANEL (object);

    /* The download goes on: a panel opened again shows it */
    if (download.panel == self)
        g_clear_weak_pointer (&download.panel);
    g_clear_handle_id (&self->poll_id, g_source_remove);
    g_clear_handle_id (&self->changed_id, g_source_remove);
    g_clear_pointer (&self->monitors, g_ptr_array_unref);
    for (guint i = 0; i < N_TASKS; i++) {
        g_clear_pointer (&self->tasks[i].model_rows, g_ptr_array_unref);
        g_clear_pointer (&self->tasks[i].entries, g_ptr_array_unref);
        g_clear_object (&self->tasks[i].suffixes);
    }
    g_clear_object (&self->settings);
    g_clear_object (&self->dictate);

    G_OBJECT_CLASS (cc_ai_panel_parent_class)->dispose (object);
}

static void
cc_ai_panel_class_init (CcAiPanelClass *klass)
{
    G_OBJECT_CLASS (klass)->dispose = cc_ai_panel_dispose;
}

static void
cc_ai_panel_init (CcAiPanel *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *assistant_group = adw_preferences_group_new ();
    GtkWidget *talk_group = adw_preferences_group_new ();
    GtkWidget *online_group = adw_preferences_group_new ();
    const char *address_labels[] = { P_("Automatic"), P_("Formal"), P_("Informal"), NULL };
    /* Each language in its own words, as language choosers show them */
    const char *language_labels[] = { P_("Automatic"), "Deutsch", "English", "Français", "Español", NULL };
    const char *read_labels[] = { P_("Off"), P_("Only with a Headset"), P_("Always"), NULL };
    AdwSwitchRow *on_row;

    adw_navigation_page_set_title (ADW_NAVIGATION_PAGE (self), P_("Assistant"));
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), page);
    adw_navigation_page_set_child (ADW_NAVIGATION_PAGE (self), toolbar);

    self->settings = g_settings_new (AI_SCHEMA);
    self->has_button = cc_plinius_device_has_assistant_button ();

    /* The assistant button first, as a page of this panel (cc-plinius-hubs.c) */
    cc_plinius_hub_add_rows (CC_PANEL (self), ADW_PREFERENCES_PAGE (page), "ai");

    /* The tasks, each with its model; the assistant is switched on and off on its page */
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (assistant_group), P_("AI Models"));
    on_row = switch_row (P_("Voice Assistant"), NULL);
    g_signal_connect_swapped (on_row, "notify::active", G_CALLBACK (on_assistant_changed), self);
    build_task (self, TASK_ASSISTANT, ADW_PREFERENCES_GROUP (assistant_group), on_row);
    if (has_dictation ()) {
        self->dictate = g_settings_new (DICTATE_SCHEMA);
        on_row = switch_row (P_("Apply Spoken Corrections"), NULL);
        g_signal_connect_swapped (on_row, "notify::active", G_CALLBACK (on_corrections_changed), self);
        build_task (self, TASK_DICTATION, ADW_PREFERENCES_GROUP (assistant_group), on_row);
        g_signal_connect_object (self->dictate, "changed", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    }
    if (g_file_test (IMAGE_UNIT_FILE, G_FILE_TEST_EXISTS))
        build_task (self, TASK_IMAGE, ADW_PREFERENCES_GROUP (assistant_group), NULL);
    /* Last in the same list: what the assistant may know, on a page of its own */
    self->data_row = page_row (P_("Access to Your Data"));
    adw_action_row_add_prefix (self->data_row, gtk_image_new_from_icon_name ("preferences-system-privacy-symbolic"));
    g_signal_connect_swapped (self->data_row, "activated", G_CALLBACK (on_data_row_activated), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (assistant_group), GTK_WIDGET (self->data_row));
    build_data_page (self);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (assistant_group));
    for (guint i = 0; i < N_TASKS; i++)
        replace_missing_model (i);
    rebuild_models (self);
    self->monitors = g_ptr_array_new_with_free_func (g_object_unref);
    watch_folders (self);
    /* A download started in a panel before goes on here */
    g_set_weak_pointer (&download.panel, self);
    show_download (self);

    /* How it talks: read by the assistant at every press */
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (talk_group), P_("Conversation"));
    self->follow_row = switch_row (P_("Wait for Follow-up Questions"),
                                   P_("After a list of appointments the microphone stays open for a few seconds, for questions like “Where is the second one?”"));
    g_settings_bind (self->settings, "follow-up-listening", self->follow_row, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->follow_row));

    self->address_row = combo_row (P_("Form of Address"), address_labels);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->address_row), P_("Automatic answers the way you speak"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->address_row));

    self->language_row = combo_row (P_("Language"), language_labels);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->language_row), P_("Automatic answers in the language you speak"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->language_row));

    self->read_row = combo_row (P_("Read Out New Messages"), read_labels);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->read_row));

    self->lock_row = switch_row (P_("On the Lock Screen"),
                                 P_("Time, timer, torch and music also while the phone is locked; contacts, calls and appointments only after unlocking"));
    g_settings_bind (self->settings, "lock-screen", self->lock_row, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (talk_group), GTK_WIDGET (self->lock_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (talk_group));

    /* What may leave the phone: nothing unless switched on here */
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (online_group), P_("Online Sources"));
    for (guint i = 0; i < G_N_ELEMENTS (sources); i++) {
        self->source_rows[i] = switch_row (P_(sources[i].title), P_(sources[i].subtitle));
        adw_action_row_add_prefix (ADW_ACTION_ROW (self->source_rows[i]), gtk_image_new_from_icon_name (sources[i].icon));
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (online_group), GTK_WIDGET (self->source_rows[i]));
    }
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (online_group));

    sync_panel (self);
    g_signal_connect_swapped (self->address_row, "notify::selected", G_CALLBACK (on_address_selected), self);
    g_signal_connect_swapped (self->language_row, "notify::selected", G_CALLBACK (on_language_selected), self);
    g_signal_connect_swapped (self->read_row, "notify::selected", G_CALLBACK (on_read_selected), self);
    g_signal_connect_object (self->settings, "changed::address", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    g_signal_connect_object (self->settings, "changed::language", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    for (guint i = 0; i < G_N_ELEMENTS (areas); i++)
        g_signal_connect_swapped (self->area_rows[i], "notify::active", G_CALLBACK (on_area_changed), self);
    g_signal_connect_object (self->settings, "changed::data-access", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    g_signal_connect_object (self->settings, "changed::read-messages", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
    for (guint i = 0; i < G_N_ELEMENTS (sources); i++)
        g_signal_connect_swapped (self->source_rows[i], "notify::active", G_CALLBACK (on_source_changed), self);
    g_signal_connect_object (self->settings, "changed::online-sources", G_CALLBACK (sync_panel), self, G_CONNECT_SWAPPED);
}

/* Only with plinius-ai (its schema) */
void
cc_ai_panel_static_init_func (void)
{
    CcApplication *application = CC_APPLICATION (g_application_get_default ());
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, AI_SCHEMA, TRUE) : NULL;

    cc_shell_model_set_panel_visibility (cc_application_get_model (application), "ai",
                                         schema ? CC_PANEL_VISIBLE : CC_PANEL_HIDDEN);
}
