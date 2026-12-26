/*
 * Harness for the second SIM card's signal icon of pocketarch-phosh 0179 (see
 * test_desktop_phosh_second_sim.py). The blocks come from the prepared source: the modem choice
 * and the top bar setting of src/wwan/phosh-wwan-mm.c and PhoshWWanInfo:shown of src/wwan-info.c.
 * ModemManager is played here: two trackers (p, the shell's, and s, the second SIM card's), each
 * with a manager of its own and so with objects of its own for the same modems, as on the phone.
 *
 *   harness modems [order sp] [wait p|s] [STEP...]
 *     add PATH STATE     a modem appears (STATE: connected, registered, nosim)
 *     state PATH STATE   its state changes
 *     remove PATH        it goes away
 *     ready p|s          the tracker's manager is there now (after "wait")
 *     solo               there is no second tracker (as before 0179, or without ModemManager)
 *   Prints each change of a tracker ("track p PATH", "drop s") and at the end "p=PATH s=PATH"
 *   ("none" without a modem).
 *
 *   harness shown [nokey] ICCID [HIDDEN...]
 *     The tracker's SIM card is ICCID ("-" for none), HIDDEN the ICCIDs left out of the top bar
 *     (org.plinius.sim top-bar-hidden; nokey: an older schema without that key). Prints
 *     "shown 1" or "shown 0", and "notify shown" when that changed from the start (TRUE).
 *
 *   harness info PRESENT MM SHOWN
 *     PhoshWWanInfo:shown for a modem that is PRESENT (0/1), tracked by PhoshWWanMM (MM 0/1,
 *     else another backend) whose SIM card is SHOWN (0/1). Prints "info 1" or "info 0".
 */
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ModemManager, as far as the blocks need it */
typedef enum {
  MM_MODEM_STATE_FAILED = -1,
  MM_MODEM_STATE_REGISTERED = 8,
  MM_MODEM_STATE_CONNECTED = 11,
} MMModemState;

typedef enum {
  MM_MODEM_STATE_FAILED_REASON_NONE = 0,
  MM_MODEM_STATE_FAILED_REASON_SIM_MISSING = 2,
} MMModemStateFailedReason;

typedef struct {
  MMModemState             state;
  MMModemStateFailedReason reason;
  const char              *sim;
} MMModem;

typedef struct _FakeObject {
  char    *path;
  MMModem  modem;
} FakeObject;

typedef FakeObject MMObject;
typedef FakeObject GDBusObject;

typedef struct {
  GPtrArray *objects;
} MMManager;

static void fake_unref (GDBusObject *object) { (void) object; }
G_DEFINE_AUTOPTR_CLEANUP_FUNC (GDBusObject, fake_unref)

#define MM_OBJECT(o) ((MMObject *) (o))
#define G_DBUS_OBJECT(o) ((GDBusObject *) (o))
#define G_DBUS_OBJECT_MANAGER(m) ((MMManager *) (m))
#define G_OBJECT(o) ((gpointer) (o))

static MMModem *mm_object_peek_modem (MMObject *object) { return &object->modem; }
static MMModemState mm_modem_get_state (MMModem *modem) { return modem->state; }
static MMModemStateFailedReason mm_modem_get_state_failed_reason (MMModem *modem)
{
  return modem->reason;
}
static const char *mm_modem_get_sim_path (MMModem *modem) { return modem->sim; }
static const char *g_dbus_object_get_object_path (GDBusObject *object) { return object->path; }

static GList *
g_dbus_object_manager_get_objects (MMManager *manager)
{
  GList *list = NULL;

  for (guint i = 0; i < manager->objects->len; i++)
    list = g_list_append (list, g_ptr_array_index (manager->objects, i));
  return list;
}

/* The two trackers */
typedef struct _PhoshWWanMM PhoshWWanMM;
struct _PhoshWWanMM {
  const char  *name;
  MMObject    *object;
  MMManager   *manager;
  MMManager    own;
  gboolean     is_secondary;
  PhoshWWanMM *primary;
  PhoshWWanMM *secondary;
  char        *sim_id;
  gboolean     has_top_bar_key;
  gpointer     sim_settings;
  gboolean     shown;
};

typedef struct {
  gboolean  present;
  gboolean  shown;
  gpointer  wwan;
} PhoshWWanInfo;

enum { PROP_0, PROP_SHOWN, PROP_MODEM_PATH, PROP_LAST_PROP };
static const char *props[PROP_LAST_PROP] = { NULL, "shown", "modem-path" };

#define SIM_TOP_BAR_HIDDEN_KEY "top-bar-hidden"

static PhoshWWanMM primary = { .name = "p", .shown = TRUE };
static PhoshWWanMM secondary = { .name = "s", .shown = TRUE, .is_secondary = TRUE };
static PhoshWWanMM *order[2] = { &primary, &secondary };
static gboolean solo;
static GStrv hidden;

static void phosh_wwan_mm_select_modem (PhoshWWanMM *self, GDBusObject *removed);

/* The secondary follows the primary's modem-path (phosh_wwan_mm_get_secondary) */
static void
fake_notify (gpointer object, const char *prop)
{
  if (object == &primary && g_str_equal (prop, "modem-path") && primary.secondary)
    phosh_wwan_mm_select_modem (primary.secondary, NULL);
  else if (object != &primary && object != &secondary)
    printf ("notify %s\n", prop);
  else if (g_str_equal (prop, "shown"))
    printf ("notify shown\n");
}
#define g_object_notify_by_pspec(o, p) fake_notify ((o), (p))

static void
phosh_wwan_mm_destroy_modem (PhoshWWanMM *self)
{
  if (self->object)
    printf ("drop %s\n", self->name);
  self->object = NULL;
  fake_notify (self, "modem-path");
}

static void
phosh_wwan_mm_track_modem (PhoshWWanMM *self, MMObject *object)
{
  printf ("track %s %s\n", self->name, object->path);
  self->object = object;
  fake_notify (self, "modem-path");
}

static GStrv
g_settings_get_strv (gpointer settings, const char *key)
{
  g_assert (settings == &hidden);
  g_assert (g_str_equal (key, SIM_TOP_BAR_HIDDEN_KEY));
  return g_strdupv (hidden);
}

#define PHOSH_IS_WWAN_MM(w) ((w) == &primary)
#define PHOSH_WWAN_MM(w) ((PhoshWWanMM *) (w))

static gboolean
phosh_wwan_mm_get_shown (PhoshWWanMM *self)
{
  return self->shown;
}

#include WWAN_MM_LABEL_KEY
#include WWAN_MM_SHOWN
#include WWAN_MM_SELECT
#include WWAN_INFO_SHOWN

static void
set_state (FakeObject *object, const char *state)
{
  object->modem.reason = MM_MODEM_STATE_FAILED_REASON_NONE;
  object->modem.sim = "/org/freedesktop/ModemManager1/SIM/0";
  if (g_str_equal (state, "connected")) {
    object->modem.state = MM_MODEM_STATE_CONNECTED;
  } else if (g_str_equal (state, "registered")) {
    object->modem.state = MM_MODEM_STATE_REGISTERED;
  } else if (g_str_equal (state, "nosim")) {
    object->modem.state = MM_MODEM_STATE_FAILED;
    object->modem.reason = MM_MODEM_STATE_FAILED_REASON_SIM_MISSING;
    object->modem.sim = "/";
  } else {
    g_error ("Unknown state %s", state);
  }
}

static FakeObject *
find (PhoshWWanMM *self, const char *path)
{
  for (guint i = 0; i < self->own.objects->len; i++) {
    FakeObject *object = g_ptr_array_index (self->own.objects, i);

    if (g_str_equal (object->path, path))
      return object;
  }
  g_error ("No modem at %s", path);
}

static PhoshWWanMM *
tracker (const char *name)
{
  return g_str_equal (name, "p") ? &primary : &secondary;
}

static gboolean
active (PhoshWWanMM *self)
{
  return self == &primary || !solo;
}

static int
modems (int argc, char **argv)
{
  for (guint t = 0; t < 2; t++) {
    order[t]->own.objects = g_ptr_array_new ();
    order[t]->manager = &order[t]->own;
  }

  for (int i = 0; i < argc; i++) {
    const char *step = argv[i];

    if (g_str_equal (step, "solo")) {
      solo = TRUE;
      primary.secondary = NULL;
    } else if (g_str_equal (step, "order")) {
      gboolean sp = g_str_equal (argv[++i], "sp");

      order[0] = sp ? &secondary : &primary;
      order[1] = sp ? &primary : &secondary;
    } else if (g_str_equal (step, "wait")) {
      tracker (argv[++i])->manager = NULL;
    } else if (g_str_equal (step, "ready")) {
      PhoshWWanMM *self = tracker (argv[++i]);

      self->manager = &self->own;
      phosh_wwan_mm_select_modem (self, NULL);
    } else if (g_str_equal (step, "add")) {
      const char *path = argv[++i], *state = argv[++i];

      /* Each manager has an object of its own for the modem */
      for (guint t = 0; t < 2; t++) {
        FakeObject *object = g_new0 (FakeObject, 1);

        object->path = g_strdup (path);
        set_state (object, state);
        g_ptr_array_add (order[t]->own.objects, object);
      }
      for (guint t = 0; t < 2; t++) {
        if (active (order[t]))
          phosh_wwan_mm_select_modem (order[t], NULL);
      }
    } else if (g_str_equal (step, "state")) {
      const char *path = argv[++i], *state = argv[++i];

      for (guint t = 0; t < 2; t++)
        set_state (find (order[t], path), state);
      for (guint t = 0; t < 2; t++) {
        if (active (order[t]))
          phosh_wwan_mm_select_modem (order[t], NULL);
      }
    } else if (g_str_equal (step, "remove")) {
      const char *path = argv[++i];

      /* Each manager drops the object from its list, then emits object-removed (as GLib's
       * GDBusObjectManagerClient does); the other manager still lists it until its turn */
      for (guint t = 0; t < 2; t++) {
        FakeObject *object = find (order[t], path);

        g_ptr_array_remove (order[t]->own.objects, object);
        if (!active (order[t]))
          continue;
        if (order[t]->object == object)
          phosh_wwan_mm_destroy_modem (order[t]);
        phosh_wwan_mm_select_modem (order[t], object);
      }
    } else {
      g_error ("Unknown step %s", step);
    }
  }

  printf ("p=%s s=%s\n", primary.object ? primary.object->path : "none",
          secondary.object ? secondary.object->path : "none");
  return 0;
}

static int
shown (int argc, char **argv)
{
  int i = 0;

  primary.has_top_bar_key = TRUE;
  if (i < argc && g_str_equal (argv[i], "nokey")) {
    primary.has_top_bar_key = FALSE;
    i++;
  }
  g_assert (i < argc);
  primary.sim_id = g_str_equal (argv[i], "-") ? NULL : g_strdup (argv[i]);
  hidden = g_new0 (char *, argc - i);
  for (int j = i + 1; j < argc; j++)
    hidden[j - i - 1] = g_strdup (argv[j]);
  primary.sim_settings = &hidden;

  phosh_wwan_mm_update_shown (&primary);
  printf ("shown %d\n", primary.shown);
  return 0;
}

static int
info (int argc, char **argv)
{
  PhoshWWanInfo self = { 0 };
  static int other_backend;

  g_assert (argc == 3);
  self.present = atoi (argv[0]);
  self.wwan = atoi (argv[1]) ? (gpointer) &primary : (gpointer) &other_backend;
  primary.shown = atoi (argv[2]);

  update_shown (&self);
  printf ("info %d\n", self.shown);
  return 0;
}

int
main (int argc, char **argv)
{
  primary.secondary = &secondary;
  secondary.primary = &primary;

  g_assert (argc >= 2);
  if (g_str_equal (argv[1], "modems"))
    return modems (argc - 2, argv + 2);
  if (g_str_equal (argv[1], "shown"))
    return shown (argc - 2, argv + 2);
  if (g_str_equal (argv[1], "info"))
    return info (argc - 2, argv + 2);
  g_error ("Unknown mode %s", argv[1]);
}
