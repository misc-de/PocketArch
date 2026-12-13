/*
 * Harness for the drag of app-grid-button.c of phosh-plinius 0150 (the block between
 * "Plinius drag:" and "Plinius drag end", taken from the patch, see
 * test_desktop_phosh_app_grid_drag.py): a long press on an app of the main grid shows its menu
 * without making it modal; lifted, the menu becomes modal; moved on, the menu closes and the
 * button reports the finger. A PhoshAppGridButton here is a plain struct with the fields that
 * block uses; the GTK calls it makes print what they would do.
 *
 *   stdin "draggable 0|1"   phosh_app_grid_button_plinius_set_draggable ()
 *   stdin "long"            the long press: plinius_drag_held ()
 *   stdin "move DX DY"      the move gesture's ::drag-update, the touch began at 10,20
 *   stdin "end"             the move gesture's ::drag-end
 *   stdin "cancel"          the move gesture's ::cancel
 *   stdin "closed"          the menu's ::closed
 *   stdin "quit"            ends it
 *
 * stdout: "claim" (the long press claims the touch), "modal 0|1", "popdown", "begin X Y",
 * "motion X Y", "end 0|1" (dropped), "done" after each command, "exit".
 */
#include <glib.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct _Fake { int unused; } Fake;
typedef Fake GtkGesture;
typedef Fake GtkGestureDrag;
typedef Fake GtkWidget;
typedef Fake GtkPopover;
typedef Fake GdkEventSequence;

typedef enum {
  GTK_EVENT_SEQUENCE_NONE,
  GTK_EVENT_SEQUENCE_CLAIMED,
  GTK_EVENT_SEQUENCE_DENIED,
} GtkEventSequenceState;

typedef struct {
  GtkWidget *popover;
  gboolean   plinius_draggable;
  gboolean   plinius_held;
  gboolean   plinius_dragging;
} PhoshAppGridButtonPrivate;

typedef struct {
  PhoshAppGridButtonPrivate priv;
} PhoshAppGridButton;

#define phosh_app_grid_button_get_instance_private(self) (&(self)->priv)
#define GTK_POPOVER(p) ((GtkPopover *) (p))
#define GTK_WIDGET(w) ((GtkWidget *) (w))
#define GTK_GESTURE_DRAG(g) ((GtkGestureDrag *) (g))

/* GTK's default gtk-dnd-drag-threshold */
#define DRAG_THRESHOLD 8
#define START_X 10.0
#define START_Y 20.0

static void
say (const char *format, ...)
{
  va_list args;

  va_start (args, format);
  vprintf (format, args);
  va_end (args);
  printf ("\n");
  fflush (stdout);
}

static gboolean
gtk_gesture_set_state (GtkGesture *gesture, GtkEventSequenceState state)
{
  if (state == GTK_EVENT_SEQUENCE_CLAIMED)
    say ("claim");
  return TRUE;
}

static void
gtk_popover_set_modal (GtkPopover *popover, gboolean modal)
{
  say ("modal %d", modal ? 1 : 0);
}

static void
gtk_popover_popdown (GtkPopover *popover)
{
  say ("popdown");
}

static gboolean
gtk_gesture_drag_get_start_point (GtkGestureDrag *gesture, double *x, double *y)
{
  *x = START_X;
  *y = START_Y;
  return TRUE;
}

/* As gtkdnd.c has it */
static gboolean
gtk_drag_check_threshold (GtkWidget *widget, int start_x, int start_y, int current_x, int current_y)
{
  return ABS (current_x - start_x) > DRAG_THRESHOLD || ABS (current_y - start_y) > DRAG_THRESHOLD;
}

enum {
  APP_LAUNCHED,
  PLINIUS_DRAG_BEGIN,
  PLINIUS_DRAG_MOTION,
  PLINIUS_DRAG_END,
  N_SIGNALS
};
static guint signals[N_SIGNALS] = { APP_LAUNCHED, PLINIUS_DRAG_BEGIN, PLINIUS_DRAG_MOTION,
                                    PLINIUS_DRAG_END };

static void
emit (guint id, ...)
{
  va_list args;

  va_start (args, id);
  if (id == PLINIUS_DRAG_BEGIN || id == PLINIUS_DRAG_MOTION) {
    double x = va_arg (args, double);
    double y = va_arg (args, double);

    say ("%s %g %g", id == PLINIUS_DRAG_BEGIN ? "begin" : "motion", x, y);
  } else if (id == PLINIUS_DRAG_END) {
    say ("end %d", va_arg (args, int) ? 1 : 0);
  }
  va_end (args);
}
#define g_signal_emit(self, id, detail, ...) emit (id, __VA_ARGS__)

#include APP_GRID_DRAG_SOURCE

int
main (void)
{
  static Fake popover, gesture;
  PhoshAppGridButton button = { { &popover, FALSE, FALSE, FALSE } };
  char line[256];

  say ("ready");
  while (fgets (line, sizeof line, stdin)) {
    double dx, dy;
    int flag;

    if (sscanf (line, "draggable %d", &flag) == 1) {
      button.priv.plinius_draggable = flag;
    } else if (strncmp (line, "long", 4) == 0) {
      plinius_drag_held (&button, &gesture);
    } else if (sscanf (line, "move %lf %lf", &dx, &dy) == 2) {
      plinius_drag_update (&button, dx, dy, &gesture);
    } else if (strncmp (line, "end", 3) == 0) {
      plinius_drag_end (&button, 0, 0, &gesture);
    } else if (strncmp (line, "cancel", 6) == 0) {
      plinius_drag_cancel (&button, NULL, &gesture);
    } else if (strncmp (line, "closed", 6) == 0) {
      plinius_popover_closed (&button);
    } else if (strncmp (line, "quit", 4) == 0) {
      break;
    } else {
      say ("unknown %s", line);
      return 1;
    }
    say ("done");
  }
  say ("exit");
  return 0;
}
