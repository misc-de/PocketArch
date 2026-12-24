/*
 * Harness for the block "Plinius session pick:" of util.c of pocketarch-phosh 0178 (included from
 * the prepared source, see test_desktop_phosh_session_pick.py): which session the shell takes as
 * its own. logind is played here: the sd-login functions the block calls answer from the
 * arguments.
 *
 *   harness [pid ID] [display ID] [SESSION...]
 *
 *   pid ID       the shell's process belongs to session ID (sd_pid_get_session)
 *   display ID   logind's display session of the user (sd_uid_get_display)
 *   SESSION      one of the user's sessions as ID:REMOTE:SEAT:STATE:TYPE:ACTIVE, e.g.
 *                7:1:-:active:tty:1 for a login over SSH ("-": no seat, "!" for REMOTE or SEAT:
 *                the call fails)
 *
 * Prints "session ID" or "none", and each g_message as "message TEXT".
 */
#include <errno.h>
#include <unistd.h>
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <systemd/sd-login.h>

typedef struct {
  char *id;
  char *remote;
  char *seat;
  char *state;
  char *type;
  char *active;
} FakeSession;

static const char *pid_session;
static const char *display_session;
static GPtrArray *sessions;

static FakeSession *
find (const char *id)
{
  for (guint i = 0; sessions && i < sessions->len; i++) {
    FakeSession *s = g_ptr_array_index (sessions, i);

    if (g_strcmp0 (s->id, id) == 0)
      return s;
  }
  return NULL;
}

/* sd-login gives malloc()ed strings, the block frees them with g_free */
static int
answer (const char *value, char **out)
{
  if (value == NULL)
    return -ENODATA;
  *out = strdup (value);
  return 0;
}

int
sd_pid_get_session (pid_t pid, char **session)
{
  return answer (pid_session, session);
}

int
sd_uid_get_display (uid_t uid, char **session)
{
  return answer (display_session, session);
}

int
sd_uid_get_sessions (uid_t uid, int require_active, char ***out)
{
  char **list = calloc (sessions->len + 1, sizeof (char *));

  for (guint i = 0; i < sessions->len; i++)
    list[i] = strdup (((FakeSession *) g_ptr_array_index (sessions, i))->id);
  *out = list;
  return (int) sessions->len;
}

int
sd_session_is_remote (const char *session)
{
  FakeSession *s = find (session);

  if (s == NULL || g_strcmp0 (s->remote, "!") == 0)
    return -ENXIO;
  return atoi (s->remote);
}

int
sd_session_is_active (const char *session)
{
  FakeSession *s = find (session);

  return s ? atoi (s->active) : -ENXIO;
}

int
sd_session_get_seat (const char *session, char **seat)
{
  FakeSession *s = find (session);

  if (s == NULL || g_strcmp0 (s->seat, "!") == 0)
    return -ENXIO;
  /* logind's session without a seat: no data */
  return answer (g_strcmp0 (s->seat, "-") == 0 ? NULL : s->seat, seat);
}

int
sd_session_get_state (const char *session, char **state)
{
  FakeSession *s = find (session);

  return s ? answer (s->state, state) : -ENXIO;
}

int
sd_session_get_type (const char *session, char **type)
{
  FakeSession *s = find (session);

  return s ? answer (s->type, type) : -ENXIO;
}

#include SESSION_PICK_SOURCE

static void
on_log (const char *domain, GLogLevelFlags level, const char *message, gpointer data)
{
  printf ("message %s\n", message);
}

int
main (int argc, char **argv)
{
  g_autofree char *session_id = NULL;

  sessions = g_ptr_array_new ();
  for (int i = 1; i < argc; i++) {
    if (g_strcmp0 (argv[i], "pid") == 0 && i + 1 < argc) {
      pid_session = argv[++i];
    } else if (g_strcmp0 (argv[i], "display") == 0 && i + 1 < argc) {
      display_session = argv[++i];
    } else {
      g_auto (GStrv) f = g_strsplit (argv[i], ":", -1);
      FakeSession *s;

      if (g_strv_length (f) != 6) {
        fprintf (stderr, "bad session: %s\n", argv[i]);
        return 2;
      }
      s = g_new0 (FakeSession, 1);
      s->id = g_strdup (f[0]);
      s->remote = g_strdup (f[1]);
      s->seat = g_strdup (f[2]);
      s->state = g_strdup (f[3]);
      s->type = g_strdup (f[4]);
      s->active = g_strdup (f[5]);
      g_ptr_array_add (sessions, s);
    }
  }
  g_log_set_default_handler (on_log, NULL);

  if (phosh_find_systemd_session (&session_id))
    printf ("session %s\n", session_id);
  else
    puts ("none");
  return 0;
}
