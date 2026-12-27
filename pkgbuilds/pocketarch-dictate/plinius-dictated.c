/*
 * plinius-dictated: speech to text for the on-screen keyboard.
 *
 * A session D-Bus service (org.plinius.Dictate1). The keyboard calls Start() when the user
 * taps the microphone key and Stop() when they tap it again. In between the service records
 * the microphone through PipeWire (pw-record), cuts the audio into utterances with a voice
 * activity detector (Silero VAD) and recognizes each utterance with an offline model
 * (NeMo Parakeet TDT, through sherpa-onnx). Every recognized utterance goes to the caller
 * as a Text signal; the keyboard commits it to the focused text field.
 *
 * A caller that knows the language (the voice assistant, set to one in GNOME Settings > AI) starts
 * with StartWith({"language": "de"}). Parakeet picks the language itself for every utterance and
 * now and then takes a short German one for English or Italian ("Ja." as "Yeah."). An utterance
 * whose words are plainly another language is then recognized again with NeMo Canary, which is
 * told the language (de, en, es or fr), if that model is installed (plinius-dictate-canary).
 * Such a text is announced with the signal Unsure: Canary writes a sentence even where nothing
 * was said clearly enough (measured with wind-like noise as loud as the voice).
 *
 * The voice assistant also passes the words it expects, StartWith({"hotwords": [...]}): the names
 * of the user's contacts, stations and apps, its command words. The service splits each into the
 * model's tokens (the BPE merges of Parakeet's tokenizer, merges.txt of plinius-dictate-models)
 * and Parakeet's beam search prefers them a little ("Jürgen", not "irgendein"). Measured on the
 * phone with 20 spoken requests: 11 right instead of 4, sentences without such a word unchanged.
 *
 * The voice assistant, while a Bluetooth headset or car kit is the input, starts with
 * StartWith({"microphone": "headset"}): the service records from the headset's microphone
 * (audio-hal-bridge's source hal_headset_input), which puts the headset into hands-free. That
 * source carries silence until the voice link stands (a second or two): meanwhile Activity says
 * "connecting", nothing is recognized and no silence counts; the first sound of the link makes
 * it "listening". When no link comes within HEADSET_WAIT_S, the phone's microphone takes over.
 *
 * Spoken corrections (the setting apply-corrections, for the keyboard's Start(); StartWith() asks with
 * {"corrections": true}): "Bring mir zwei Gurken, nein, zwei Paprikas." becomes "Bring mir zwei
 * Paprikas.". Parakeet already leaves out fillers ("äh") and stutters; what one takes back needs a
 * language model, the voice assistant's (plinius-ai-llm, llama-server on a socket in the runtime
 * directory). Only an utterance with a word of correction ("nein", "ich meine", "sorry", …) goes to
 * it, every other one is sent at once. Its answer is taken only if it consists of the utterance's
 * own words, some left out (not more than half of them, or three), else the utterance stays as it
 * was heard; so does it when the model is not running or takes longer than LLM_TIMEOUT_S. Measured
 * on the phone with Gemma 4 E2B: about a second per such utterance.
 *
 * Dictation can have a language model of its own (GNOME Settings > Assistant > Dictation): the link
 * dictation.gguf beside the assistant's. A second server answers with it, plinius-ai-dictation.service,
 * which needs no assistant: this service starts it with Start(), while the user speaks, and stops it
 * when it exits, so its memory is in use only while one dictates. The first correction waits for it
 * to have read the model, LLM_TIMEOUT_S at most.
 *
 * Feedback for the microphone key: Activity tells what the service does (loading the model,
 * listening, hearing speech, recognizing), Level the loudness of the microphone about
 * 15 times a second while it is open.
 *
 * Privacy: the microphone is only open between Start() and Stop() (or until the caller
 * leaves the bus, or after a long silence). Audio is never written anywhere. Signals are
 * sent to the caller only, not broadcast on the bus.
 *
 * Who may dictate: the service itself has the microphone (plinius-appaccessd's mic_own), so what is
 * said goes only to the two programs that use it, the keyboard and the voice assistant. They are
 * known by their AppArmor label (caller_labels, pocketarch-apparmor), which the bus read from the
 * kernel when they connected, and only while the profile is enforced: the caller's program file, its
 * cgroup and its unit are whatever a program of the account wants them to be (LD_PRELOAD, systemd-run
 * --user, a write to cgroup.procs). In a user namespace of its own a program can mount its file over
 * the keyboard's and gets its label, so a caller in one is refused. A kernel without AppArmor tells
 * no labels: the caller's unit has to do there.
 *
 * Who speaks for this service: any program may take its bus name while it does not run, so the voice
 * assistant knows it by its own AppArmor label, plinius.dictated. Whoever starts this program gets a
 * process with that label; what it hears must not depend on the starter: it makes its own environment
 * first (plinius-own-environment.h) and starts pw-record by its path. The samples come through a
 * socket: any program of the account can open a pipe by /proc/PID/fd and write into it, a socket not.
 *
 * Memory: the recognizer needs about 1 GB. It is loaded on the first Start(), while the user
 * already speaks (audio is buffered meanwhile), Canary (about 0.5 GB) the first time an utterance
 * is recognized again, and the whole process exits after
 * `keep-model` seconds without dictation, which frees it again. D-Bus activation starts the
 * service on the next call.
 *
 * SPDX-License-Identifier: MIT
 */

#include <errno.h>
#include <gio/gio.h>
#include <gio/gunixfdlist.h>
#include <gio/gunixinputstream.h>
#include <gio/gunixsocketaddress.h>
#include <glib-unix.h>
#include <json-glib/json-glib.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <sherpa-onnx/c-api/c-api.h>
#include "plinius-own-environment.h"

#define BUS_NAME "org.plinius.Dictate1"
#define OBJECT_PATH "/org/plinius/Dictate1"
#define IFACE "org.plinius.Dictate1"
#define SETTINGS_SCHEMA "org.plinius.dictate"

#define DATA_DIR "/usr/share/plinius-dictate"
#define MODEL_DIR DATA_DIR "/parakeet-tdt-0.6b-v3-int8"
#define VAD_MODEL DATA_DIR "/silero_vad_v5.onnx"
#define CANARY_DIR DATA_DIR "/canary-180m-flash-int8"
/* Parakeet's BPE merges ("▁ s"), by rank; without them hotwords are ignored */
#define MERGES MODEL_DIR "/merges.txt"
#define TOKENS MODEL_DIR "/tokens.txt"
/* The callers' processes, and the kernel's active security modules */
#define PROC_DIR "/proc"
#define LSM_FILE "/sys/kernel/security/lsm"
#define PW_RECORD "/usr/bin/pw-record"
#ifndef SYS_pidfd_send_signal
#define SYS_pidfd_send_signal 424
#endif
/* The bonus of every token of a hotword. Measured on the phone: 2 gets names right; from 3 on
 * listed words appear where none were said ("Spiel 1LIVE" as "Spiel Einstellungen") */
#define HOTWORDS_SCORE 2.0f
/* At most this many phrases: 154 cost no measurable time, a contact list may hold thousands */
#define MAX_HOTWORDS 600

#define SAMPLE_RATE 16000
/* The phone's microphone: the source audio-hal-bridge makes of the HAL's input */
#define MICROPHONE "hal_input"
/* A Bluetooth headset's microphone, through the bridge (PipeWire's own records silence here) */
#define HEADSET_MICROPHONE "hal_headset_input"
/* The headset's voice link stands within this, else the phone's microphone takes over */
#ifndef HEADSET_WAIT_S
#define HEADSET_WAIT_S 4
#endif
/* Silero VAD works on windows of 512 samples (32 ms) at 16 kHz */
#define VAD_WINDOW 512
/* Stop listening by itself after this much silence (seconds) */
#define SILENCE_STOP_S 10
/* Exit after this many seconds without dictation if the setting is missing */
#define DEFAULT_KEEP_MODEL_S 60
/* Level signals while the microphone is open: about 15 per second */
#define LEVEL_INTERVAL_US (G_USEC_PER_SEC / 15)
/* Loudness from this (silence, dBFS) up to LEVEL_TOP_DB maps to a level of 0 to 1 */
#define LEVEL_FLOOR_DB -60.0
#define LEVEL_TOP_DB -12.0
/* The voice assistant's language model, in the user's runtime directory */
#define LLM_SOCKET "plinius-ai-llm/llm.sock"
/* Dictation's own, where one is chosen: its unit and socket, and the links to the chosen files, in
 * the home directory as the units name them */
#define OWN_LLM_UNIT "plinius-ai-dictation.service"
#define OWN_LLM_SOCKET "plinius-ai-dictation/llm.sock"
#define OWN_LLM_MODEL ".local/share/plinius-ai/models/dictation.gguf"
#define ASSISTANT_MODEL ".local/share/plinius-ai/models/assistant.gguf"
/* Waiting longer for it than this keeps the utterance as heard (it may be answering the assistant) */
#ifndef LLM_TIMEOUT_S
#define LLM_TIMEOUT_S 6
#endif
/* The most of its answer read */
#define LLM_MAX_REPLY 65536

static const char introspection_xml[] =
  "<node>"
  "  <interface name='" IFACE "'>"
  "    <method name='Start'/>"
  /* options: language (s), the language the caller expects to hear;
   * microphone (s), "headset" for a Bluetooth headset's (else the phone's);
   * hotwords (as), words and names to prefer ("Anna Müller", "1LIVE");
   * corrections (b), spoken corrections applied (Start() follows the setting apply-corrections) */
  "    <method name='StartWith'><arg name='options' type='a{sv}' direction='in'/></method>"
  "    <method name='Stop'/>"
  "    <property name='State' type='s' access='read'/>"
  "    <signal name='Text'><arg name='text' type='s'/></signal>"
  /* Right before a Text that is the second try in the caller's language: the words were plainly
   * another language at first, so what was said may be something else altogether */
  "    <signal name='Unsure'/>"
  "    <signal name='StateChanged'><arg name='state' type='s'/></signal>"
  /* idle, connecting (a headset's voice link), loading, listening, speech or recognizing */
  "    <signal name='Activity'><arg name='activity' type='s'/></signal>"
  /* Loudness of the microphone from 0 to 1 */
  "    <signal name='Level'><arg name='level' type='d'/></signal>"
  "  </interface>"
  "</node>";

typedef struct {
  GMainLoop *loop;
  GDBusConnection *bus;
  GDBusNodeInfo *introspection;
  GSettings *settings;              /* NULL if the schema is not installed */

  /* Session of the current caller; NULL when idle */
  char *client;                     /* unique bus name of the caller */
  char *language;                   /* the language it expects (StartWith), NULL if none */
  char *hotwords;                   /* its hotwords as tokens ("▁An na ▁M ül ler/▁Dan ke"), or NULL */
  char *llm;                        /* the language model's socket for spoken corrections, or NULL */
  gboolean llm_own;                 /* it is dictation's own server's */
  gboolean llm_started;             /* this service started that server and stops it */
  int llm_late;                     /* it was waited for in vain (atomic): not again until Start() */
  guint client_watch;
  gboolean connecting;              /* recording from the headset, its voice link not there yet */
  guint headset_wait;               /* HEADSET_WAIT_S for the link */
  GSubprocess *recorder;            /* pw-record writing raw float samples to stdout */
  GInputStream *recorded;           /* what it writes, our end of the socket */
  GCancellable *read_cancel;
  guint8 readbuf[16384];
  float window[VAD_WINDOW];         /* samples not yet given to the VAD */
  guint8 partial[sizeof (float)];   /* bytes of a sample split between two reads */
  gsize n_window, n_partial;
  gint64 last_voice;                /* monotonic time of the last detected speech */
  guint silence_check;

  const SherpaOnnxVoiceActivityDetector *vad;

  /* Parakeet's tokenizer, read with the first hotwords (main thread) */
  GHashTable *merges;               /* "a b" -> rank + 1 */
  GHashTable *vocab;                /* the model's tokens */
  gboolean bpe_read;

  /* Recognition runs in one worker thread; only that thread touches the recognizer */
  GThreadPool *worker;
  const SherpaOnnxOfflineRecognizer *recognizer;
  const SherpaOnnxOfflineRecognizer *canary;   /* loaded when first needed, for canary_language */
  char *canary_language;
  guint pending;                    /* jobs queued or running (main thread) */
  guint utterances;                 /* of these, utterances to recognize */
  gboolean loaded;                  /* the worker tried to load the model (main thread) */
  gboolean speech;                  /* the VAD hears speech right now */
  double level_sum;                 /* squared samples since the last Level signal */
  gsize level_n;
  gint64 level_time;                /* monotonic time of the last Level signal */
  const char *activity;
  guint session;                    /* increases with every Start(); stale results are dropped */

  guint exit_timeout;
  const char *state;
} Dictate;

typedef struct {
  Dictate *d;
  guint session;
  float *samples;                   /* NULL: only load the model */
  gint32 n;
  char *language;                   /* the caller's language, NULL if none */
  char *hotwords;                   /* the caller's hotwords as tokens, NULL if none */
  char *llm;                        /* the language model's socket, NULL: no spoken corrections */
  gboolean llm_own;                 /* a server just started: it may still be reading its model */
} Job;

typedef struct {
  Dictate *d;
  guint session;
  gboolean utterance;               /* FALSE: the job only loaded the model */
  char *text;                       /* NULL on failure */
  gboolean unsure;                  /* Canary's second try */
} JobResult;

static void stop_session (Dictate *d);

/* Send a signal to the current caller only */
static void
emit_to_client (Dictate *d, const char *signal, GVariant *params)
{
  g_autoptr (GError) err = NULL;

  if (d->client == NULL) {
    g_variant_unref (g_variant_ref_sink (params));
    return;
  }
  if (!g_dbus_connection_emit_signal (d->bus, d->client, OBJECT_PATH, IFACE, signal, params, &err))
    g_warning ("Emitting %s failed: %s", signal, err->message);
}

static void
set_state (Dictate *d, const char *state)
{
  if (g_strcmp0 (d->state, state) == 0)
    return;
  d->state = state;
  g_debug ("State: %s", state);
  emit_to_client (d, "StateChanged", g_variant_new ("(s)", state));
}

/*
 * What the microphone key shows. Recognition runs while the microphone stays open, so
 * hearing speech comes first, then a model still loading or utterances being recognized.
 * Sent before the client is released, so the keyboard sees idle at the end.
 */
static void
update_activity (Dictate *d)
{
  const char *activity;

  if (d->recorder == NULL && d->utterances == 0)
    activity = "idle";
  else if (d->recorder != NULL && d->connecting)
    activity = "connecting";
  else if (d->recorder != NULL && d->speech)
    activity = "speech";
  else if (!d->loaded)
    activity = "loading";
  else if (d->utterances > 0)
    activity = "recognizing";
  else
    activity = "listening";

  if (g_strcmp0 (d->activity, activity) == 0)
    return;
  d->activity = activity;
  g_debug ("Activity: %s", activity);
  emit_to_client (d, "Activity", g_variant_new ("(s)", activity));
}

static guint
keep_model_seconds (Dictate *d)
{
  return d->settings ? g_settings_get_uint (d->settings, "keep-model") : DEFAULT_KEEP_MODEL_S;
}

static gboolean
on_exit_timeout (gpointer data)
{
  Dictate *d = data;

  d->exit_timeout = 0;
  g_message ("No dictation for %u s, exiting to free the model", keep_model_seconds (d));
  g_main_loop_quit (d->loop);
  return G_SOURCE_REMOVE;
}

/* Exit (and free the model) once idle for a while; nothing to do while a session runs */
static void
schedule_exit (Dictate *d)
{
  g_clear_handle_id (&d->exit_timeout, g_source_remove);
  if (d->client != NULL || d->pending > 0)
    return;
  d->exit_timeout = g_timeout_add_seconds (keep_model_seconds (d), on_exit_timeout, d);
}

/* ---- the language of an utterance ------------------------------------------------------ */

/* Frequent short words of the languages Parakeet hears most here, each list without the words
 * of the others it shares (they are looked up in this order): enough to tell "Ruf Mama an."
 * from "Yeah." or "We is dying." */
static const struct {
  const char *language;
  const char *words;
} common_words[] = {
  { "de", " der die das und ist ich du er sie es wir ihr nicht ein eine einen einem dem den des mit"
          " von zu zum zur auf für im in an am wie was wer wo warum wann bitte ja nein danke mal noch"
          " schon auch aus bei nach über um oder aber wenn dass mir mich dir dich mein meine dein"
          " haben hat habe bin bist sind war gibt kann soll mach stell ruf schreib spiel zeig heute"
          " morgen uhr " },
  { "en", " the a and is are am was were be to of on at for with what who where when why how you"
          " your my me i we they it this that do does did can could would will please yes no not hi"
          " hello hey yeah okay thanks thank from it's what's i'm don't " },
  { "fr", " le la les un une des et est je tu il elle nous vous ils c'est pas que qui quoi quel"
          " quelle où pourquoi comment avec pour dans sur au aux du de oui non merci s'il plaît"
          " bonjour suis sont fait " },
  { "es", " el los las unos y son yo tú él ella qué quién dónde cuándo cómo por para con en del al sí"
          " gracias hola está estoy hay muy pero " },
  { "it", " lo gli e è sono io lui lei noi che chi dove quando come perché per di da della grazie"
          " ciao questo " },
  { "nl", " het een zijn ik jij je hij zij niet wat wie waar wanneer hoe met voor van op dat dit ja"
          " nee dank alsjeblieft hallo " },
  { "pt", " o os as um uma eu você ele ela nós quem onde quando como em do da no na sim não obrigado"
          " olá " },
  { "pl", " w z na nie to jest się że co jak gdzie kiedy dlaczego tak dziękuję proszę czy jestem " },
};

/* The languages Canary can be told to hear */
static gboolean
canary_language (const char *language)
{
  return language != NULL && (g_str_equal (language, "de") || g_str_equal (language, "en") ||
                              g_str_equal (language, "es") || g_str_equal (language, "fr"));
}

/*
 * Whether a recognized text is plainly not in `language`: written in another script, or more of
 * its words are frequent words of other languages than of this one. Words of no list do not
 * count, so names, numbers and rare words never make a text foreign.
 */
static gboolean
text_is_foreign (const char *text, const char *language)
{
  const char *own = NULL;
  g_autoptr (GString) clean = g_string_new (" ");
  g_auto (GStrv) words = NULL;
  int mine = 0, other = 0;

  for (gsize i = 0; i < G_N_ELEMENTS (common_words); i++)
    if (g_strcmp0 (common_words[i].language, language) == 0)
      own = common_words[i].words;
  if (own == NULL)
    return FALSE;

  for (const char *p = text; *p; p = g_utf8_next_char (p)) {
    gunichar c = g_unichar_tolower (g_utf8_get_char (p));

    if (g_unichar_isalpha (c) && g_unichar_get_script (c) != G_UNICODE_SCRIPT_LATIN)
      return TRUE;
    if (g_unichar_isalnum (c))
      g_string_append_unichar (clean, c);
    else if (c == '\'' || c == 0x2019)
      g_string_append_c (clean, '\'');
    else
      g_string_append_c (clean, ' ');
  }

  words = g_strsplit (clean->str, " ", -1);
  for (char **w = words; *w; w++) {
    g_autofree char *key = NULL;

    if (**w == '\0')
      continue;
    key = g_strdup_printf (" %s ", *w);
    if (strstr (own, key) != NULL) {
      mine++;
      continue;
    }
    for (gsize i = 0; i < G_N_ELEMENTS (common_words); i++)
      if (common_words[i].words != own && strstr (common_words[i].words, key) != NULL) {
        other++;
        break;
      }
  }
  return other > mine;
}

/* Canary writes punctuation as words of their own ("morgen ? ?", "an . . ."): each mark goes to
 * the word before it, and of several in a row only the first stays */
static char *
tidy_text (const char *text)
{
  static const char marks[] = ".,!?;:";
  g_auto (GStrv) tokens = g_strsplit (text, " ", -1);
  GString *out = g_string_new (NULL);

  for (char **t = tokens; *t; t++) {
    if (**t == '\0')
      continue;
    if (strspn (*t, marks) == strlen (*t)) {
      if (out->len > 0 && strchr (marks, out->str[out->len - 1]) == NULL)
        g_string_append_c (out, (*t)[0]);
      continue;
    }
    if (out->len > 0)
      g_string_append_c (out, ' ');
    g_string_append (out, *t);
  }
  return g_string_free (out, FALSE);
}

/* ---- spoken corrections (worker thread) ------------------------------------------------ */

/* Words with which one takes back what one just said, by language (casefolded, phrases in single
 * spaces). Only an utterance with one of them goes to the language model. Words that are mostly
 * meant otherwise ("nie" in Polish, plain "besser") are left out: such an utterance stays as heard. */
static const char *const correction_cues[] = {
  /* de */ "nein", "ich meine", "besser gesagt", "oder besser", "quatsch", "äh", "ähm", "öh",
  /* en */ "no", "i mean", "sorry", "or rather", "uh", "er",
  /* es */ "quiero decir", "perdón", "mejor dicho",
  /* fr */ "non", "je veux dire", "pardon", "plutôt", "euh",
  /* it */ "cioè", "anzi", "volevo dire", "scusa", "ehm",
  /* nl */ "nee", "ik bedoel", "eh",
  /* pl */ "to znaczy", "przepraszam", "właściwie",
  /* pt */ "não", "quer dizer", "desculpa", "aliás",
  /* ru */ "нет", "то есть", "точнее", "вернее", "извини",
};

/* The words of a text, casefolded, without punctuation ("Geht's?" -> "geht's") */
static GPtrArray *
words_of (const char *text)
{
  GPtrArray *words = g_ptr_array_new_with_free_func (g_free);
  GString *w = g_string_new (NULL);

  for (const char *p = text;; p = g_utf8_next_char (p)) {
    gunichar c = g_utf8_get_char (p);

    if (c != 0 && (g_unichar_isalnum (c) || ((c == '\'' || c == 0x2019) && w->len > 0))) {
      g_string_append_unichar (w, c == 0x2019 ? '\'' : c);
      continue;
    }
    /* An apostrophe at the end belongs to no word */
    while (w->len > 0 && w->str[w->len - 1] == '\'')
      g_string_truncate (w, w->len - 1);
    if (w->len > 0) {
      g_ptr_array_add (words, g_utf8_casefold (w->str, -1));
      g_string_truncate (w, 0);
    }
    if (c == 0)
      break;
  }
  g_string_free (w, TRUE);
  return words;
}

/* Whether the speaker may take something back in this utterance */
static gboolean
has_correction (const char *text)
{
  g_autoptr (GPtrArray) words = words_of (text);
  g_autoptr (GString) joined = g_string_new (" ");

  for (guint i = 0; i < words->len; i++)
    g_string_append_printf (joined, "%s ", (char *) words->pdata[i]);
  for (gsize i = 0; i < G_N_ELEMENTS (correction_cues); i++) {
    g_autofree char *key = g_strdup_printf (" %s ", correction_cues[i]);

    if (strstr (joined->str, key) != NULL)
      return TRUE;
  }
  return FALSE;
}

/* Whether out is heard with words left out: each of its words is one of heard's (as often at most),
 * at least one is gone, and not more than half of them or three */
static gboolean
only_left_out (const char *heard, const char *out)
{
  g_autoptr (GPtrArray) in = words_of (heard);
  g_autoptr (GPtrArray) kept = words_of (out);
  g_autoptr (GHashTable) count = g_hash_table_new (g_str_hash, g_str_equal);
  guint gone;

  if (kept->len == 0 || kept->len >= in->len)
    return FALSE;
  for (guint i = 0; i < in->len; i++)
    g_hash_table_insert (count, in->pdata[i],
                         GUINT_TO_POINTER (GPOINTER_TO_UINT (g_hash_table_lookup (count, in->pdata[i])) + 1));
  for (guint i = 0; i < kept->len; i++) {
    guint n = GPOINTER_TO_UINT (g_hash_table_lookup (count, kept->pdata[i]));

    if (n == 0)
      return FALSE;
    g_hash_table_insert (count, kept->pdata[i], GUINT_TO_POINTER (n - 1));
  }
  gone = in->len - kept->len;
  return gone <= 3 || gone * 2 <= in->len;
}

/* The task, with examples in the form Parakeet writes (measured: without them Gemma 4 E2B took
 * back none of six corrections, with them every spoken one) */
static const char llm_system[] =
  "You clean up dictated text. When the speaker corrects themselves, drop the words they take back "
  "and keep only the correction. Remove filler words (äh, ähm, uh, euh). A 'no' or 'nein' that is "
  "part of the message stays. Never add, translate or rephrase words. Answer with the cleaned text "
  "only.\n\nExamples:\n"
  "Hol bitte drei Äpfel, nein, vier Äpfel. -> Hol bitte vier Äpfel.\n"
  "Wir fahren am Samstag, ich meine am Sonntag. -> Wir fahren am Sonntag.\n"
  "Das kostet zwanzig, äh, dreißig Euro. -> Das kostet dreißig Euro.\n"
  "Nein, das passt mir nicht. -> Nein, das passt mir nicht.\n"
  "Call me at seven, sorry, eight. -> Call me at eight.\n"
  "On se voit lundi, non, mardi. -> On se voit mardi.";

/* The language model's answer to the text, or NULL (not running, too slow, no answer) */
static char *
ask_llm (const char *socket_path, const char *text)
{
  g_autoptr (JsonBuilder) b = json_builder_new ();
  g_autoptr (JsonNode) root = NULL;
  g_autoptr (JsonParser) parser = json_parser_new ();
  g_autoptr (GSocketClient) client = g_socket_client_new ();
  g_autoptr (GSocketAddress) address = NULL;
  g_autoptr (GSocketConnection) conn = NULL;
  g_autoptr (GByteArray) reply = g_byte_array_new ();
  g_autoptr (GError) err = NULL;
  g_autofree char *body = NULL;
  g_autofree char *request = NULL;
  GInputStream *input;
  const char *start, *end;
  JsonObject *obj;
  JsonArray *choices;
  JsonObject *message;
  guint8 buf[4096];
  gssize n;

  json_builder_begin_object (b);
  json_builder_set_member_name (b, "model");
  json_builder_add_string_value (b, "x");
  json_builder_set_member_name (b, "temperature");
  json_builder_add_double_value (b, 0.0);
  /* The answer is never longer than the text: a token or so a word, and room for punctuation */
  json_builder_set_member_name (b, "max_tokens");
  json_builder_add_int_value (b, 16 + 3 * g_utf8_strlen (text, -1) / 4);
  json_builder_set_member_name (b, "chat_template_kwargs");
  json_builder_begin_object (b);
  json_builder_set_member_name (b, "enable_thinking");
  json_builder_add_boolean_value (b, FALSE);
  json_builder_end_object (b);
  json_builder_set_member_name (b, "messages");
  json_builder_begin_array (b);
  json_builder_begin_object (b);
  json_builder_set_member_name (b, "role");
  json_builder_add_string_value (b, "system");
  json_builder_set_member_name (b, "content");
  json_builder_add_string_value (b, llm_system);
  json_builder_end_object (b);
  json_builder_begin_object (b);
  json_builder_set_member_name (b, "role");
  json_builder_add_string_value (b, "user");
  json_builder_set_member_name (b, "content");
  json_builder_add_string_value (b, text);
  json_builder_end_object (b);
  json_builder_end_array (b);
  json_builder_end_object (b);
  root = json_builder_get_root (b);
  body = json_to_string (root, FALSE);
  request = g_strdup_printf ("POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                             "Content-Type: application/json\r\nContent-Length: %zu\r\n"
                             "Connection: close\r\n\r\n%s", strlen (body), body);

  g_socket_client_set_timeout (client, LLM_TIMEOUT_S);
  address = g_unix_socket_address_new (socket_path);
  conn = g_socket_client_connect (client, G_SOCKET_CONNECTABLE (address), NULL, &err);
  if (conn == NULL) {
    g_debug ("No language model for corrections: %s", err->message);
    return NULL;
  }
  if (!g_output_stream_write_all (g_io_stream_get_output_stream (G_IO_STREAM (conn)), request,
                                  strlen (request), NULL, NULL, &err)) {
    g_message ("Asking the language model failed: %s", err->message);
    return NULL;
  }
  input = g_io_stream_get_input_stream (G_IO_STREAM (conn));
  while ((n = g_input_stream_read (input, buf, sizeof buf, NULL, &err)) > 0) {
    g_byte_array_append (reply, buf, n);
    if (reply->len > LLM_MAX_REPLY) {
      g_message ("The language model's answer is too long");
      return NULL;
    }
  }
  if (n < 0) {
    g_message ("No answer of the language model: %s", err->message);
    return NULL;
  }
  g_byte_array_append (reply, (const guint8 *) "", 1);

  /* "HTTP/1.1 200 OK", headers, a blank line, the JSON (Connection: close, read to the end) */
  start = (const char *) reply->data;
  if (!g_str_has_prefix (start, "HTTP/1.1 200 ") || (end = strstr (start, "\r\n\r\n")) == NULL) {
    g_message ("The language model refused: %.40s", start);
    return NULL;
  }
  if (!json_parser_load_from_data (parser, end + 4, -1, NULL) ||
      !JSON_NODE_HOLDS_OBJECT (json_parser_get_root (parser)))
    return NULL;
  obj = json_node_get_object (json_parser_get_root (parser));
  choices = json_object_has_member (obj, "choices") ? json_object_get_array_member (obj, "choices") : NULL;
  if (choices == NULL || json_array_get_length (choices) == 0 ||
      !JSON_NODE_HOLDS_OBJECT (json_array_get_element (choices, 0)))
    return NULL;
  message = json_object_get_object_member (json_array_get_object_element (choices, 0), "message");
  if (message == NULL || !json_object_has_member (message, "content") ||
      !JSON_NODE_HOLDS_VALUE (json_object_get_member (message, "content")) ||
      json_node_get_value_type (json_object_get_member (message, "content")) != G_TYPE_STRING)
    return NULL;
  return g_strstrip (g_strdup (json_object_get_string_member (message, "content")));
}

/* Whether llama-server answers: it is there and has read its model */
static gboolean
llm_ready (const char *socket_path)
{
  static const char request[] = "GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n";
  g_autoptr (GSocketClient) client = g_socket_client_new ();
  g_autoptr (GSocketAddress) address = g_unix_socket_address_new (socket_path);
  g_autoptr (GSocketConnection) conn = NULL;
  char status[13] = "";
  gsize n;

  g_socket_client_set_timeout (client, 1);
  conn = g_socket_client_connect (client, G_SOCKET_CONNECTABLE (address), NULL, NULL);
  return conn != NULL &&
         g_output_stream_write_all (g_io_stream_get_output_stream (G_IO_STREAM (conn)), request,
                                    strlen (request), NULL, NULL, NULL) &&
         g_input_stream_read_all (g_io_stream_get_input_stream (G_IO_STREAM (conn)), status,
                                  sizeof status - 1, &n, NULL, NULL) &&
         g_str_equal (status, "HTTP/1.1 200");
}

/* Dictation's own server, started with Start(), until it has read its model: LLM_TIMEOUT_S at most,
 * and once it was too slow or did not come, no other utterance waits for it */
static void
await_llm (Dictate *d, const char *socket_path)
{
  g_autoptr (GTimer) timer = g_timer_new ();

  if (g_atomic_int_get (&d->llm_late))
    return;
  while (!llm_ready (socket_path)) {
    if (g_timer_elapsed (timer, NULL) >= LLM_TIMEOUT_S) {
      g_message ("The language model for corrections is not ready");
      g_atomic_int_set (&d->llm_late, TRUE);
      return;
    }
    g_usleep (G_USEC_PER_SEC / 10);
  }
}

/* The utterance with what the speaker took back left out, or NULL to keep it as heard */
static char *
apply_corrections (const char *socket_path, const char *heard)
{
  g_autofree char *out = NULL;
  gint64 start;

  if (!has_correction (heard))
    return NULL;
  start = g_get_monotonic_time ();
  out = ask_llm (socket_path, heard);
  if (out == NULL)
    return NULL;
  if (!only_left_out (heard, out)) {
    g_debug ("Kept as heard, the language model's answer is not the utterance shortened");
    return NULL;
  }
  g_debug ("Correction applied in %.2f s", (g_get_monotonic_time () - start) / 1e6);
  return g_steal_pointer (&out);
}

static gboolean
canary_present (void)
{
  return g_file_test (CANARY_DIR "/encoder.int8.onnx", G_FILE_TEST_EXISTS);
}

/* ---- hotwords: words split into Parakeet's tokens (main thread) ------------------------ */

/* merges.txt and tokens.txt into the tables; FALSE if either is missing */
static gboolean
read_bpe (Dictate *d)
{
  g_autofree char *merges = NULL, *tokens = NULL;
  g_auto (GStrv) lines = NULL;
  int rank = 0;

  if (d->bpe_read)
    return d->merges != NULL;
  d->bpe_read = TRUE;
  if (!g_file_get_contents (MERGES, &merges, NULL, NULL) ||
      !g_file_get_contents (TOKENS, &tokens, NULL, NULL)) {
    g_message ("No tokenizer (" MERGES "): hotwords are not used");
    return FALSE;
  }
  d->merges = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
  d->vocab = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
  lines = g_strsplit (merges, "\n", -1);
  for (char **l = lines; *l; l++)
    if (**l != '\0')
      g_hash_table_insert (d->merges, g_strdup (*l), GINT_TO_POINTER (++rank));
  g_strfreev (lines);
  /* "token id" per line */
  lines = g_strsplit (tokens, "\n", -1);
  for (char **l = lines; *l; l++) {
    char *space = strrchr (*l, ' ');

    if (space != NULL && space != *l)
      g_hash_table_add (d->vocab, g_strndup (*l, space - *l));
  }
  return TRUE;
}

/* One word as Parakeet's tokenizer splits it: "▁" and its letters, then the merge of the lowest
 * rank again and again ("Danke": ▁ D a n k e -> ... -> ▁Dan ke) */
static GPtrArray *
bpe_word (Dictate *d, const char *word)
{
  GPtrArray *parts = g_ptr_array_new_with_free_func (g_free);

  g_ptr_array_add (parts, g_strdup ("\u2581"));
  for (const char *p = word; *p; p = g_utf8_next_char (p))
    g_ptr_array_add (parts, g_strndup (p, g_utf8_next_char (p) - p));

  for (;;) {
    gint best = G_MAXINT;
    guint at = 0;

    for (guint i = 0; i + 1 < parts->len; i++) {
      g_autofree char *pair = g_strconcat (parts->pdata[i], " ", parts->pdata[i + 1], NULL);
      gint rank = GPOINTER_TO_INT (g_hash_table_lookup (d->merges, pair));

      if (rank > 0 && rank < best) {
        best = rank;
        at = i;
      }
    }
    if (best == G_MAXINT)
      return parts;
    {
      char *merged = g_strconcat (parts->pdata[at], parts->pdata[at + 1], NULL);

      g_free (parts->pdata[at]);
      parts->pdata[at] = merged;
      g_ptr_array_remove_index (parts, at + 1);
    }
  }
}

/*
 * The caller's phrases as sherpa-onnx takes them already split: tokens separated by spaces,
 * phrases by "/". A phrase with a token the model lacks (a letter of another script) is left
 * out; so are "/" and ":", which would end a phrase or start a score. NULL if nothing is left.
 */
static char *
tokenize_hotwords (Dictate *d, const char *const *phrases)
{
  g_autoptr (GString) out = g_string_new (NULL);
  guint n = 0;

  if (phrases == NULL || phrases[0] == NULL || !read_bpe (d))
    return NULL;
  for (const char *const *ph = phrases; *ph && n < MAX_HOTWORDS; ph++) {
    g_autofree char *norm = g_utf8_normalize (*ph, -1, G_NORMALIZE_NFKC);
    g_auto (GStrv) words = NULL;
    g_autoptr (GString) one = g_string_new (NULL);
    gboolean ok = TRUE;

    if (norm == NULL)
      continue;
    g_strdelimit (norm, "/:\t\n\r", ' ');
    words = g_strsplit (norm, " ", -1);
    for (char **w = words; *w && ok; w++) {
      g_autoptr (GPtrArray) pieces = NULL;

      if (**w == '\0')
        continue;
      pieces = bpe_word (d, *w);
      for (guint i = 0; i < pieces->len && ok; i++) {
        ok = g_hash_table_contains (d->vocab, pieces->pdata[i]);
        if (one->len > 0)
          g_string_append_c (one, ' ');
        g_string_append (one, pieces->pdata[i]);
      }
    }
    if (!ok || one->len == 0)
      continue;
    if (out->len > 0)
      g_string_append_c (out, '/');
    g_string_append (out, one->str);
    n++;
  }
  g_debug ("%u hotwords", n);
  return n > 0 ? g_strdup (out->str) : NULL;
}

/* ---- recognition (worker thread) ---------------------------------------------------- */

static const SherpaOnnxOfflineRecognizer *
load_recognizer (void)
{
  SherpaOnnxOfflineRecognizerConfig config;
  const SherpaOnnxOfflineRecognizer *rec;
  gint64 start = g_get_monotonic_time ();

  memset (&config, 0, sizeof config);
  config.feat_config.sample_rate = SAMPLE_RATE;
  config.feat_config.feature_dim = 80;
  config.model_config.transducer.encoder = MODEL_DIR "/encoder.int8.onnx";
  config.model_config.transducer.decoder = MODEL_DIR "/decoder.int8.onnx";
  config.model_config.transducer.joiner = MODEL_DIR "/joiner.int8.onnx";
  config.model_config.tokens = MODEL_DIR "/tokens.txt";
  config.model_config.model_type = "nemo_transducer";
  /* Four threads: measured on the four big cores, 0.3 s per sentence */
  config.model_config.num_threads = 4;
  config.model_config.provider = "cpu";
  /* Beam search, for hotwords; also without them, one model in memory for every caller.
   * Measured on the phone: 0.25 to 0.45 s for a request instead of 0.15 to 0.2 s */
  config.decoding_method = "modified_beam_search";
  config.max_active_paths = 4;
  config.hotwords_score = HOTWORDS_SCORE;

  rec = SherpaOnnxCreateOfflineRecognizer (&config);
  if (rec == NULL)
    g_warning ("Loading the recognizer from " MODEL_DIR " failed");
  else
    g_message ("Recognizer loaded in %.1f s", (g_get_monotonic_time () - start) / 1e6);
  return rec;
}

/* Canary, told the language to hear (it also translates: told de, it writes English as German) */
static const SherpaOnnxOfflineRecognizer *
load_canary (const char *language)
{
  SherpaOnnxOfflineRecognizerConfig config;
  const SherpaOnnxOfflineRecognizer *rec;
  gint64 start = g_get_monotonic_time ();

  memset (&config, 0, sizeof config);
  config.feat_config.sample_rate = SAMPLE_RATE;
  config.feat_config.feature_dim = 80;
  config.model_config.canary.encoder = CANARY_DIR "/encoder.int8.onnx";
  config.model_config.canary.decoder = CANARY_DIR "/decoder.int8.onnx";
  config.model_config.canary.src_lang = language;
  config.model_config.canary.tgt_lang = language;
  config.model_config.canary.use_pnc = 1;
  config.model_config.tokens = CANARY_DIR "/tokens.txt";
  config.model_config.num_threads = 4;
  config.model_config.provider = "cpu";
  config.decoding_method = "greedy_search";

  rec = SherpaOnnxCreateOfflineRecognizer (&config);
  if (rec == NULL)
    g_warning ("Loading Canary from " CANARY_DIR " failed");
  else
    g_message ("Canary (%s) loaded in %.1f s", language, (g_get_monotonic_time () - start) / 1e6);
  return rec;
}

/* hotwords: as tokenize_hotwords() makes them, NULL for none (and for Canary, which takes none) */
static char *
decode (const SherpaOnnxOfflineRecognizer *rec, const float *samples, gint32 n, const char *hotwords)
{
  const SherpaOnnxOfflineStream *stream = hotwords ? SherpaOnnxCreateOfflineStreamWithHotwords (rec, hotwords)
                                                   : SherpaOnnxCreateOfflineStream (rec);
  const SherpaOnnxOfflineRecognizerResult *res;
  char *text = NULL;

  SherpaOnnxAcceptWaveformOffline (stream, SAMPLE_RATE, samples, n);
  SherpaOnnxDecodeOfflineStream (rec, stream);
  res = SherpaOnnxGetOfflineStreamResult (stream);
  if (res != NULL && res->text != NULL) {
    text = g_strstrip (g_strdup (res->text));
    if (*text == '\0')
      g_clear_pointer (&text, g_free);
  }
  SherpaOnnxDestroyOfflineRecognizerResult (res);
  SherpaOnnxDestroyOfflineStream (stream);
  return text;
}

/* The utterance once more with Canary in the caller's language; NULL if that fails */
static char *
recognize_again (Dictate *d, const char *language, const float *samples, gint32 n)
{
  g_autofree char *text = NULL;
  gint64 start;

  if (d->canary != NULL && g_strcmp0 (d->canary_language, language) != 0) {
    SherpaOnnxDestroyOfflineRecognizer (d->canary);
    d->canary = NULL;
    g_clear_pointer (&d->canary_language, g_free);
  }
  if (d->canary == NULL) {
    d->canary = load_canary (language);
    if (d->canary == NULL)
      return NULL;
    d->canary_language = g_strdup (language);
  }

  start = g_get_monotonic_time ();
  text = decode (d->canary, samples, n, NULL);
  g_message ("Heard as another language than %s, recognized again in %.2f s", language,
             (g_get_monotonic_time () - start) / 1e6);
  return text ? tidy_text (text) : NULL;
}

static gboolean
on_job_done (gpointer data)
{
  JobResult *r = data;
  Dictate *d = r->d;

  d->pending--;
  /* The worker loads the model with its first job, whatever that job was */
  d->loaded = TRUE;
  if (r->utterance)
    d->utterances--;
  /* Results of an older session (the user stopped and started again) are dropped */
  if (r->text != NULL && r->session == d->session && d->client != NULL) {
    if (r->unsure)
      emit_to_client (d, "Unsure", g_variant_new ("()"));
    emit_to_client (d, "Text", g_variant_new ("(s)", r->text));
  }
  update_activity (d);
  /* Session stopped and its last utterance delivered: release the client */
  if (d->recorder == NULL && d->pending == 0) {
    g_clear_handle_id (&d->client_watch, g_bus_unwatch_name);
    g_clear_pointer (&d->client, g_free);
    schedule_exit (d);
  }

  g_free (r->text);
  g_free (r);
  return G_SOURCE_REMOVE;
}

static void
run_job (gpointer data, gpointer user_data)
{
  Job *job = data;
  Dictate *d = job->d;
  JobResult *r = g_new0 (JobResult, 1);

  r->d = d;
  r->session = job->session;
  r->utterance = job->samples != NULL;

  if (d->recognizer == NULL)
    d->recognizer = load_recognizer ();

  if (d->recognizer != NULL && job->samples != NULL) {
    gint64 start = g_get_monotonic_time ();

    r->text = decode (d->recognizer, job->samples, job->n, job->hotwords);
    g_debug ("Utterance of %.1f s recognized in %.2f s", (double) job->n / SAMPLE_RATE,
             (g_get_monotonic_time () - start) / 1e6);
    /* Taken for another language than the caller expects: Canary, told the language */
    if (r->text != NULL && canary_language (job->language) &&
        text_is_foreign (r->text, job->language) && canary_present ()) {
      char *again = recognize_again (d, job->language, job->samples, job->n);

      if (again != NULL) {
        g_free (r->text);
        r->text = again;
        r->unsure = TRUE;
      }
    }
    if (r->text != NULL && job->llm != NULL) {
      char *corrected;

      if (job->llm_own && has_correction (r->text))
        await_llm (d, job->llm);
      corrected = apply_corrections (job->llm, r->text);
      if (corrected != NULL) {
        g_free (r->text);
        r->text = corrected;
      }
    }
  }

  g_free (job->samples);
  g_free (job->language);
  g_free (job->hotwords);
  g_free (job->llm);
  g_free (job);
  g_idle_add (on_job_done, r);
}

static void
queue_job (Dictate *d, const float *samples, gint32 n)
{
  Job *job = g_new0 (Job, 1);

  job->d = d;
  job->session = d->session;
  if (samples != NULL) {
    job->samples = g_memdup2 (samples, n * sizeof (float));
    job->n = n;
    job->language = g_strdup (d->language);
    job->hotwords = g_strdup (d->hotwords);
    job->llm = g_strdup (d->llm);
    job->llm_own = d->llm_own;
    d->utterances++;
  }
  d->pending++;
  g_thread_pool_push (d->worker, job, NULL);
}

/* ---- voice activity detection (main thread) ----------------------------------------- */

/* Hand every finished utterance to the worker */
static void
drain_vad (Dictate *d)
{
  while (!SherpaOnnxVoiceActivityDetectorEmpty (d->vad)) {
    const SherpaOnnxSpeechSegment *seg = SherpaOnnxVoiceActivityDetectorFront (d->vad);

    if (seg != NULL) {
      queue_job (d, seg->samples, seg->n);
      SherpaOnnxDestroySpeechSegment (seg);
    }
    SherpaOnnxVoiceActivityDetectorPop (d->vad);
  }
}

/* Loudness of the microphone for the key, as RMS in dBFS mapped onto 0 to 1 */
static void
update_level (Dictate *d, const float *samples, gsize n)
{
  gint64 now = g_get_monotonic_time ();
  double db, level;

  for (gsize i = 0; i < n; i++)
    d->level_sum += (double) samples[i] * samples[i];
  d->level_n += n;
  if (d->level_n == 0 || now - d->level_time < LEVEL_INTERVAL_US)
    return;

  db = 10.0 * log10 (d->level_sum / d->level_n + 1e-12);
  level = CLAMP ((db - LEVEL_FLOOR_DB) / (LEVEL_TOP_DB - LEVEL_FLOOR_DB), 0.0, 1.0);
  d->level_sum = 0.0;
  d->level_n = 0;
  d->level_time = now;
  emit_to_client (d, "Level", g_variant_new ("(d)", level));
}

static void
feed_samples (Dictate *d, const float *samples, gsize n)
{
  update_level (d, samples, n);

  while (n > 0) {
    gsize take = MIN (n, VAD_WINDOW - d->n_window);

    memcpy (d->window + d->n_window, samples, take * sizeof (float));
    d->n_window += take;
    samples += take;
    n -= take;
    if (d->n_window == VAD_WINDOW) {
      SherpaOnnxVoiceActivityDetectorAcceptWaveform (d->vad, d->window, VAD_WINDOW);
      d->n_window = 0;
      d->speech = SherpaOnnxVoiceActivityDetectorDetected (d->vad);
      if (d->speech)
        d->last_voice = g_get_monotonic_time ();
    }
  }
  drain_vad (d);
  update_activity (d);
}

/* ---- recording ------------------------------------------------------------------------ */

static void read_more (Dictate *d);

/*
 * Recording from a headset whose voice link is not there yet: its source delivers digital
 * silence (exact zeros) until then. Returns how many samples at the start are that silence;
 * at the first other sample the link stands and listening begins.
 */
static gsize
link_silence (Dictate *d, const float *samples, gsize n)
{
  gsize i = 0;

  while (i < n && samples[i] == 0.0f)
    i++;
  if (i == n)
    return n;
  g_message ("The headset's voice link stands");
  d->connecting = FALSE;
  g_clear_handle_id (&d->headset_wait, g_source_remove);
  d->last_voice = g_get_monotonic_time ();
  update_activity (d);
  return i;
}

static void
on_read (GObject *source, GAsyncResult *res, gpointer data)
{
  Dictate *d = data;
  g_autoptr (GError) err = NULL;
  gssize len;
  guint8 *bytes;
  gsize total;
  g_autofree float *samples = NULL;
  gsize n;

  len = g_input_stream_read_finish (G_INPUT_STREAM (source), res, &err);
  if (len < 0) {
    if (!g_error_matches (err, G_IO_ERROR, G_IO_ERROR_CANCELLED))
      g_warning ("Reading the microphone failed: %s", err->message);
    return;
  }
  if (len == 0) {
    /* pw-record ended without Stop(): microphone gone or PipeWire restarted */
    if (d->client != NULL) {
      g_warning ("Recording ended unexpectedly");
      set_state (d, "error");
      stop_session (d);
    }
    return;
  }

  /* Raw float32 samples; a sample may be split between two reads */
  total = d->n_partial + (gsize) len;
  bytes = g_malloc (total);
  memcpy (bytes, d->partial, d->n_partial);
  memcpy (bytes + d->n_partial, d->readbuf, len);
  n = total / sizeof (float);
  d->n_partial = total % sizeof (float);
  memcpy (d->partial, bytes + n * sizeof (float), d->n_partial);
  samples = g_new (float, MAX (n, 1));
  memcpy (samples, bytes, n * sizeof (float));
  g_free (bytes);

  if (d->connecting) {
    gsize skip = link_silence (d, samples, n);

    feed_samples (d, samples + skip, n - skip);
  } else {
    feed_samples (d, samples, n);
  }
  read_more (d);
}

static void
read_more (Dictate *d)
{
  if (d->recorder == NULL)
    return;
  g_input_stream_read_async (d->recorded, d->readbuf, sizeof d->readbuf, G_PRIORITY_HIGH,
                             d->read_cancel, on_read, d);
}

static gboolean
on_silence_check (gpointer data)
{
  Dictate *d = data;

  /* Long silence: the user probably forgot to switch the microphone off (a headset's link that
   * is not there yet is no silence of the user's: HEADSET_WAIT_S looks after that) */
  if (!d->connecting && g_get_monotonic_time () - d->last_voice > SILENCE_STOP_S * G_USEC_PER_SEC &&
      !SherpaOnnxVoiceActivityDetectorDetected (d->vad)) {
    g_message ("No speech for %d s, stopping", SILENCE_STOP_S);
    d->silence_check = 0;
    stop_session (d);
    return G_SOURCE_REMOVE;
  }
  return G_SOURCE_CONTINUE;
}

static gboolean on_headset_wait (gpointer data);

static gboolean
start_recording (Dictate *d, gboolean headset, GError **error)
{
  g_autoptr (GSubprocessLauncher) launcher = g_subprocess_launcher_new (G_SUBPROCESS_FLAGS_NONE);
  int ends[2];

  /* A socket, not GSubprocess's pipe: a program that opened pw-record's /proc/PID/fd/1 could put
   * words of its own among the user's, a "yes" for the voice assistant. A socket has no such way in */
  if (socketpair (AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, ends) < 0) {
    int code = errno;

    g_set_error (error, G_IO_ERROR, g_io_error_from_errno (code), "socketpair: %s", g_strerror (code));
    return FALSE;
  }
  g_subprocess_launcher_take_stdout_fd (launcher, ends[1]);
  d->recorded = g_unix_input_stream_new (ends[0], TRUE);

  /*
   * Raw 16 kHz mono float32 to stdout; the role marks it as voice input for the session.
   * The phone's own microphone (the HAL's input, also a wired headset's) unless the caller asks
   * for the headset: the default source of a Bluetooth headset or car kit would switch it from
   * music to hands-free for every dictation, and its microphone only opens about a second
   * later, while the user already speaks into the phone that shows the keyboard.
   */
  d->recorder = g_subprocess_launcher_spawn (launcher, error,
                                             PW_RECORD, "--raw", "--rate", "16000", "--channels", "1",
                                             "--format", "f32", "--media-role", "Communication", "--latency", "64ms",
                                             "--target", headset ? HEADSET_MICROPHONE : MICROPHONE,
                                             "-P", "{ application.name = \"Dictation\" node.description = \"Dictation\" }",
                                             "-", NULL);
  if (d->recorder == NULL) {
    g_clear_object (&d->recorded);
    return FALSE;
  }
  d->connecting = headset;
  if (headset)
    d->headset_wait = g_timeout_add_seconds (HEADSET_WAIT_S, on_headset_wait, d);
  d->read_cancel = g_cancellable_new ();
  d->n_window = d->n_partial = 0;
  d->speech = FALSE;
  d->level_sum = 0.0;
  d->level_n = 0;
  d->level_time = 0;
  d->last_voice = g_get_monotonic_time ();
  read_more (d);
  d->silence_check = g_timeout_add_seconds (1, on_silence_check, d);
  return TRUE;
}

/* The microphone closes; what was read stays */
static void
stop_recorder (Dictate *d)
{
  g_clear_handle_id (&d->silence_check, g_source_remove);
  g_clear_handle_id (&d->headset_wait, g_source_remove);
  d->connecting = FALSE;
  if (d->read_cancel)
    g_cancellable_cancel (d->read_cancel);
  g_clear_object (&d->read_cancel);
  if (d->recorder) {
    g_subprocess_send_signal (d->recorder, SIGTERM);
    g_clear_object (&d->recorder);
    g_clear_object (&d->recorded);
  }
}

/* No voice link from the headset in HEADSET_WAIT_S (it went away, or its microphone does not
 * open): the phone's microphone, rather than nothing */
static gboolean
on_headset_wait (gpointer data)
{
  Dictate *d = data;
  g_autoptr (GError) err = NULL;

  d->headset_wait = 0;
  g_message ("No voice link from the headset in %d s, taking the phone's microphone", HEADSET_WAIT_S);
  stop_recorder (d);
  if (!start_recording (d, FALSE, &err)) {
    g_warning ("Recording failed: %s", err->message);
    set_state (d, "error");
    stop_session (d);
    return G_SOURCE_REMOVE;
  }
  update_activity (d);
  return G_SOURCE_REMOVE;
}

/* ---- sessions ------------------------------------------------------------------------- */

static void
stop_session (Dictate *d)
{
  if (d->client == NULL)
    return;

  stop_recorder (d);

  /* The last utterance may still be open: finish it, it is recognized like the others */
  if (d->n_window > 0)
    SherpaOnnxVoiceActivityDetectorAcceptWaveform (d->vad, d->window, d->n_window);
  d->n_window = 0;
  SherpaOnnxVoiceActivityDetectorFlush (d->vad);
  drain_vad (d);
  SherpaOnnxVoiceActivityDetectorReset (d->vad);

  d->speech = FALSE;
  if (g_strcmp0 (d->state, "error") != 0)
    set_state (d, "idle");
  /* Recognizing what is still queued, or idle */
  update_activity (d);
  /* Keep the client name until the queued utterances are delivered: they belong to it.
   * The watch on the name stays, so a vanished client still ends everything. */
  if (d->pending == 0) {
    g_clear_handle_id (&d->client_watch, g_bus_unwatch_name);
    g_clear_pointer (&d->client, g_free);
    schedule_exit (d);
  }
}

static void
on_client_vanished (GDBusConnection *bus, const char *name, gpointer data)
{
  Dictate *d = data;

  g_message ("Client %s left, stopping", name);
  stop_session (d);
  /* Nobody to deliver results to */
  d->session++;
  g_clear_handle_id (&d->client_watch, g_bus_unwatch_name);
  g_clear_pointer (&d->client, g_free);
  schedule_exit (d);
}

static gboolean
models_present (void)
{
  return g_file_test (MODEL_DIR "/encoder.int8.onnx", G_FILE_TEST_EXISTS) &&
         g_file_test (VAD_MODEL, G_FILE_TEST_EXISTS);
}

/* ---- callers ---------------------------------------------------------------------------- */

/* The labels of the callers, with the mode they count in, and (without AppArmor) their units */
static const char *const caller_labels[] = { "plinius.stevia (enforce)", "plinius.ai (enforce)", NULL };
static const char *const caller_units[] = { "mobi.phosh.OSK.service", "plinius-ai-assistant.service", NULL };

/* The first line of a file of process @pid, NULL without */
static char *
proc_line (guint32 pid, const char *name)
{
  g_autofree char *path = g_strdup_printf (PROC_DIR "/%u/%s", pid, name);
  g_autofree char *text = NULL;

  if (!g_file_get_contents (path, &text, NULL, NULL))
    return NULL;
  return g_strndup (text, strcspn (text, "\n"));
}

/* Whether @pid runs in the system's user namespace: only that one maps all ids (an account may map
 * no more than its own and its range of /etc/subuid into one it makes) */
static gboolean
in_system_userns (guint32 pid)
{
  g_autofree char *line = proc_line (pid, "uid_map");
  guint32 inside, outside, count;

  return line && sscanf (line, "%u %u %u", &inside, &outside, &count) == 3 &&
         inside == 0 && outside == 0 && count == G_MAXUINT32;
}

static gboolean
apparmor_active (void)
{
  g_autofree char *text = NULL;
  g_auto (GStrv) names = NULL;

  if (!g_file_get_contents (LSM_FILE, &text, NULL, NULL))
    return FALSE;
  names = g_strsplit (g_strstrip (text), ",", -1);
  return g_strv_contains ((const char *const *) names, "apparmor");
}

/* The AppArmor label in the bus's @creds ("plinius.ai (enforce)"), NULL without one */
static char *
label_of (GVariant *creds)
{
  g_autoptr (GVariant) bytes = g_variant_lookup_value (creds, "LinuxSecurityLabel", G_VARIANT_TYPE_BYTESTRING);
  gsize len = 0;
  const char *text = bytes ? g_variant_get_fixed_array (bytes, &len, 1) : NULL;

  return text ? g_strndup (text, len) : NULL;
}

/* Whether the process behind bus name @sender may dictate; @who describes it for the journal */
static gboolean
caller_allowed (Dictate *d, const char *sender, char **who)
{
  g_autoptr (GError) err = NULL;
  g_autoptr (GUnixFDList) fds = NULL;
  g_autoptr (GVariant) reply = NULL, creds = NULL;
  g_autofree char *label = NULL;
  guint32 pid = 0;
  gint32 index = -1;
  gboolean allowed;

  *who = NULL;
  reply = g_dbus_connection_call_with_unix_fd_list_sync (d->bus, "org.freedesktop.DBus",
                                                         "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                                         "GetConnectionCredentials",
                                                         g_variant_new ("(s)", sender),
                                                         G_VARIANT_TYPE ("(a{sv})"), G_DBUS_CALL_FLAGS_NONE,
                                                         2000, NULL, &fds, NULL, &err);
  if (reply == NULL) {
    g_warning ("Cannot tell who %s is: %s", sender, err->message);
    return FALSE;
  }
  creds = g_variant_get_child_value (reply, 0);
  label = label_of (creds);
  *who = g_strdup (label);
  if (!g_variant_lookup (creds, "ProcessID", "u", &pid) || pid == 0)
    return FALSE;
  if (label != NULL || apparmor_active ()) {
    allowed = label && g_strv_contains (caller_labels, label);
  } else {
    g_autofree char *cgroup = proc_line (pid, "cgroup");
    const char *unit = cgroup ? strrchr (cgroup, '/') : NULL;

    *who = g_strdup (cgroup);
    allowed = unit && g_strv_contains (caller_units, unit + 1);
  }
  allowed = allowed && in_system_userns (pid);
  if (allowed && g_variant_lookup (creds, "ProcessFD", "h", &index)) {
    /* The process the bus saw still runs, so what was read of the pid was its own and not a later one's */
    int pidfd = fds ? g_unix_fd_list_get (fds, index, NULL) : -1;

    allowed = pidfd >= 0 && syscall (SYS_pidfd_send_signal, pidfd, 0, NULL, 0) == 0;
    if (pidfd >= 0)
      close (pidfd);
  }
  return allowed;
}

/* ---- the language model for spoken corrections (main thread) ---------------------------- */

static void
on_llm_started (GObject *bus, GAsyncResult *res, gpointer data)
{
  Dictate *d = data;
  g_autoptr (GError) err = NULL;
  g_autoptr (GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (bus), res, &err);

  if (reply == NULL) {
    g_message ("Cannot start " OWN_LLM_UNIT ": %s", err->message);
    g_atomic_int_set (&d->llm_late, TRUE);
  }
}

/* The server to ask: dictation's own where a model is chosen for it, started here; else the voice
 * assistant's. The assistant's too when it runs with that same model: one copy in memory is enough. */
static void
choose_llm (Dictate *d)
{
  g_autofree char *own = g_build_filename (g_get_home_dir (), OWN_LLM_MODEL, NULL);
  g_autofree char *assistant = g_build_filename (g_get_home_dir (), ASSISTANT_MODEL, NULL);
  g_autofree char *socket_path = g_build_filename (g_get_user_runtime_dir (), LLM_SOCKET, NULL);
  GStatBuf a, b;

  g_free (d->llm);
  d->llm_own = g_stat (own, &a) == 0 &&
               !(g_stat (assistant, &b) == 0 && a.st_dev == b.st_dev && a.st_ino == b.st_ino &&
                 g_file_test (socket_path, G_FILE_TEST_EXISTS));
  if (!d->llm_own) {
    d->llm = g_steal_pointer (&socket_path);
    return;
  }
  d->llm = g_build_filename (g_get_user_runtime_dir (), OWN_LLM_SOCKET, NULL);
  d->llm_started = TRUE;
  g_atomic_int_set (&d->llm_late, FALSE);
  g_dbus_connection_call (d->bus, "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                          "org.freedesktop.systemd1.Manager", "StartUnit",
                          g_variant_new ("(ss)", OWN_LLM_UNIT, "replace"), G_VARIANT_TYPE ("(o)"),
                          G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_llm_started, d);
}

/* On the way out: the server this service started frees its memory too */
static void
stop_llm (Dictate *d)
{
  g_autoptr (GError) err = NULL;
  g_autoptr (GVariant) reply = NULL;

  if (!d->llm_started)
    return;
  reply = g_dbus_connection_call_sync (d->bus, "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                                       "org.freedesktop.systemd1.Manager", "StopUnit",
                                       g_variant_new ("(ss)", OWN_LLM_UNIT, "replace"), G_VARIANT_TYPE ("(o)"),
                                       G_DBUS_CALL_FLAGS_NONE, 5000, NULL, &err);
  if (reply == NULL)
    g_message ("Cannot stop " OWN_LLM_UNIT ": %s", err->message);
}

/* Start(), or StartWith() with the language the caller expects (NULL: none), the microphone, the
 * words to prefer (NULL: none) and spoken corrections (-1: as the setting says) */
static void
handle_start (Dictate *d, GDBusMethodInvocation *inv, const char *language, gboolean headset,
              const char *const *hotwords, int corrections)
{
  const char *sender = g_dbus_method_invocation_get_sender (inv);
  g_autoptr (GError) err = NULL;

  if (d->settings && !g_settings_get_boolean (d->settings, "enabled")) {
    g_dbus_method_invocation_return_dbus_error (inv, IFACE ".Error.Disabled",
                                                "Dictation is switched off in the settings");
    return;
  }
  if (!models_present ()) {
    g_dbus_method_invocation_return_dbus_error (inv, IFACE ".Error.NoModel",
                                                "The speech model is not installed");
    return;
  }

  {
    g_autofree char *who = NULL;

    if (!caller_allowed (d, sender, &who)) {
      g_message ("Refused %s (%s): neither the keyboard nor the voice assistant", sender,
                 who ? who : "unknown process");
      g_dbus_method_invocation_return_dbus_error (inv, IFACE ".Error.NotAllowed",
                                                  "Only the keyboard and the voice assistant may dictate");
      return;
    }
  }

  /* A second caller takes over */
  if (d->client != NULL) {
    stop_session (d);
    g_clear_handle_id (&d->client_watch, g_bus_unwatch_name);
    g_clear_pointer (&d->client, g_free);
  }
  g_clear_handle_id (&d->exit_timeout, g_source_remove);

  d->session++;
  d->client = g_strdup (sender);
  g_free (d->language);
  d->language = canary_language (language) ? g_strdup (language) : NULL;
  g_free (d->hotwords);
  d->hotwords = tokenize_hotwords (d, hotwords);
  if (corrections < 0)
    corrections = d->settings && g_settings_get_boolean (d->settings, "apply-corrections");
  if (corrections)
    choose_llm (d);
  else
    g_clear_pointer (&d->llm, g_free);
  d->client_watch = g_bus_watch_name_on_connection (d->bus, sender, G_BUS_NAME_WATCHER_FLAGS_NONE,
                                                    NULL, on_client_vanished, d, NULL);
  if (!start_recording (d, headset, &err)) {
    g_dbus_method_invocation_return_dbus_error (inv, IFACE ".Error.Microphone", err->message);
    g_clear_handle_id (&d->client_watch, g_bus_unwatch_name);
    g_clear_pointer (&d->client, g_free);
    schedule_exit (d);
    return;
  }
  /* Load the model now, while the user already speaks */
  if (d->recognizer == NULL)
    queue_job (d, NULL, 0);

  d->state = NULL;
  set_state (d, "listening");
  /* A new caller learns the activity from scratch */
  d->activity = NULL;
  update_activity (d);
  g_dbus_method_invocation_return_value (inv, NULL);
}

static void
handle_method (GDBusConnection *bus, const char *sender, const char *path, const char *iface,
               const char *method, GVariant *params, GDBusMethodInvocation *inv, gpointer data)
{
  Dictate *d = data;

  if (g_strcmp0 (method, "Start") == 0) {
    handle_start (d, inv, NULL, FALSE, NULL, -1);
  } else if (g_strcmp0 (method, "StartWith") == 0) {
    g_autoptr (GVariant) options = g_variant_get_child_value (params, 0);
    g_autoptr (GVariant) words = g_variant_lookup_value (options, "hotwords", G_VARIANT_TYPE_STRING_ARRAY);
    g_autofree const char **hotwords = words ? g_variant_get_strv (words, NULL) : NULL;
    const char *language = NULL, *microphone = NULL;
    gboolean corrections = FALSE;

    g_variant_lookup (options, "language", "&s", &language);
    g_variant_lookup (options, "microphone", "&s", &microphone);
    g_variant_lookup (options, "corrections", "b", &corrections);
    handle_start (d, inv, language, g_strcmp0 (microphone, "headset") == 0, hotwords, corrections);
  } else if (g_strcmp0 (method, "Stop") == 0) {
    /* Only the caller of Start() may stop its session */
    if (d->client != NULL && g_strcmp0 (sender, d->client) == 0)
      stop_session (d);
    g_dbus_method_invocation_return_value (inv, NULL);
  } else {
    g_dbus_method_invocation_return_error (inv, G_DBUS_ERROR, G_DBUS_ERROR_UNKNOWN_METHOD,
                                           "Unknown method %s", method);
  }
}

static GVariant *
handle_get_property (GDBusConnection *bus, const char *sender, const char *path,
                     const char *iface, const char *prop, GError **error, gpointer data)
{
  Dictate *d = data;

  if (g_strcmp0 (prop, "State") == 0)
    return g_variant_new_string (d->state ? d->state : "idle");
  return NULL;
}

static const GDBusInterfaceVTable vtable = {
  .method_call = handle_method,
  .get_property = handle_get_property,
};

static void
on_bus_acquired (GDBusConnection *bus, const char *name, gpointer data)
{
  Dictate *d = data;
  g_autoptr (GError) err = NULL;

  d->bus = g_object_ref (bus);
  if (!g_dbus_connection_register_object (bus, OBJECT_PATH, d->introspection->interfaces[0],
                                          &vtable, d, NULL, &err)) {
    g_warning ("Registering the object failed: %s", err->message);
    g_main_loop_quit (d->loop);
  }
}

static void
on_name_lost (GDBusConnection *bus, const char *name, gpointer data)
{
  Dictate *d = data;

  g_warning ("Lost or could not get the bus name %s", name);
  g_main_loop_quit (d->loop);
}

static gboolean
on_term (gpointer data)
{
  Dictate *d = data;

  g_main_loop_quit (d->loop);
  return G_SOURCE_REMOVE;
}

static const SherpaOnnxVoiceActivityDetector *
create_vad (void)
{
  SherpaOnnxVadModelConfig config;

  memset (&config, 0, sizeof config);
  config.silero_vad.model = VAD_MODEL;
  config.silero_vad.threshold = 0.5f;
  /* A pause of 0.5 s ends an utterance: short enough that text appears while one
   * speaks on, long enough not to split sentences at commas */
  config.silero_vad.min_silence_duration = 0.5f;
  /* 0.1 s, not 0.25: measured on the phone, a short answer ("Ja", "Stopp") was dropped entirely
   * with 0.25; with 0.1 every one of 20 requests came through and no noise in between */
  config.silero_vad.min_speech_duration = 0.1f;
  config.silero_vad.window_size = VAD_WINDOW;
  /* The model is trained on utterances of up to about 20 s */
  config.silero_vad.max_speech_duration = 20.0f;
  config.sample_rate = SAMPLE_RATE;
  config.num_threads = 1;
  config.provider = "cpu";
  return SherpaOnnxCreateVoiceActivityDetector (&config, 60.0f);
}

int
main (int argc, char **argv)
{
  Dictate d = { 0 };
  GSettingsSchemaSource *src;
  g_autoptr (GSettingsSchema) schema = NULL;
  guint owner;

  own_environment (argv);
  src = g_settings_schema_source_get_default ();
  if (src)
    schema = g_settings_schema_source_lookup (src, SETTINGS_SCHEMA, TRUE);
  if (schema)
    d.settings = g_settings_new (SETTINGS_SCHEMA);
  else
    g_warning ("Settings schema %s missing, using defaults", SETTINGS_SCHEMA);

  d.vad = create_vad ();
  if (d.vad == NULL) {
    g_critical ("Creating the voice activity detector from " VAD_MODEL " failed");
    return 1;
  }

  /* One worker: recognition is already multi-threaded inside, and the recognizer is not
   * meant to be used from two threads at once */
  d.worker = g_thread_pool_new (run_job, NULL, 1, TRUE, NULL);
  d.introspection = g_dbus_node_info_new_for_xml (introspection_xml, NULL);
  d.loop = g_main_loop_new (NULL, FALSE);

  owner = g_bus_own_name (G_BUS_TYPE_SESSION, BUS_NAME, G_BUS_NAME_OWNER_FLAGS_NONE,
                          on_bus_acquired, NULL, on_name_lost, &d, NULL);
  g_unix_signal_add (SIGTERM, on_term, &d);
  g_unix_signal_add (SIGINT, on_term, &d);
  /* Activated but never called: do not stay around */
  schedule_exit (&d);

  g_main_loop_run (d.loop);

  stop_llm (&d);
  g_bus_unown_name (owner);
  if (d.recorder) {
    /* send_signal() only queues the kill() for GLib's worker thread: without the wait the
     * process can end before it is sent, and pw-record keeps the microphone open */
    g_subprocess_send_signal (d.recorder, SIGTERM);
    g_subprocess_wait (d.recorder, NULL, NULL);
  }
  /* Exit without tearing down ONNX Runtime and its threads: the process ends anyway */
  return 0;
}
