/*
 * Harness for pocketarch-phosh 0198: where the buttons in the four corners of the unfolded panel
 * sit, and its clock. set_margin () comes from the prepared src/top-panel.c (SET_MARGIN_SOURCE),
 * the clock row, the row at the bottom and the style rules from src/ui/top-panel.ui and
 * src/stylesheet/common.css.
 *
 *   argv: UI-FILE CSS-FILE CORNER_SHIFT CLOCK_BOX_SHIFT CLOCK_POS(center|left|right)
 *
 * stdout: "NAME SIDE EDGE HEIGHT" per button: its distance to the near side and to the top or
 * bottom edge, and its height; "clock TOP HEIGHT" and "row HEIGHT" of the clock row.
 */
#include <gtk/gtk.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define WIDTH 400

typedef enum {
  PHOSH_LAYOUT_CLOCK_POS_CENTER,
  PHOSH_LAYOUT_CLOCK_POS_LEFT,
  PHOSH_LAYOUT_CLOCK_POS_RIGHT,
} PhoshLayoutClockPosition;

typedef struct {
  guint                    corner_shift;
  guint                    clock_box_shift;
  PhoshLayoutClockPosition clock_pos;
} PhoshLayoutManager;

typedef struct {
  GtkWidget      *box_clock_shift;
  GtkWidget      *btn_lock;
  GtkWidget      *btn_power;
  GtkWidget      *launch_settings_revealer;
  GtkWidget      *launch_mobile_settings_revealer;
  GtkCssProvider *cutout_css_provider;
} PhoshTopPanel;

static void
phosh_layout_manager_get_box_shifts (PhoshLayoutManager *self, guint *network, guint *indicators,
                                     guint *settings)
{
  *network = *indicators = *settings = self->corner_shift;
}

static guint
phosh_layout_manager_get_clock_box_shift (PhoshLayoutManager *self)
{
  return self->clock_box_shift;
}

static guint
phosh_layout_manager_get_side_box_shift (PhoshLayoutManager *self)
{
  return 0;
}

static PhoshLayoutClockPosition
phosh_layout_manager_get_clock_pos (PhoshLayoutManager *self)
{
  return self->clock_pos;
}

#include SET_MARGIN_SOURCE

/* What one sees of a button: GTK 3 counts the CSS margin into a widget's allocation */
static void
report (const char *name, GtkWidget *button, GtkWidget *row, gboolean right, gboolean bottom)
{
  GtkStyleContext *context = gtk_widget_get_style_context (button);
  int x, y, left_edge, right_edge, top_edge, bottom_edge;
  GtkBorder margin;

  gtk_style_context_get_margin (context, gtk_style_context_get_state (context), &margin);
  if (!gtk_widget_translate_coordinates (button, row, 0, 0, &x, &y))
    g_error ("%s is not on screen", name);

  left_edge = x + margin.left;
  right_edge = x + gtk_widget_get_allocated_width (button) - margin.right;
  top_edge = y + margin.top;
  bottom_edge = y + gtk_widget_get_allocated_height (button) - margin.bottom;
  printf ("%s %d %d %d\n", name,
          right ? gtk_widget_get_allocated_width (row) - right_edge : left_edge,
          bottom ? gtk_widget_get_allocated_height (row) - bottom_edge : top_edge,
          bottom_edge - top_edge);
}

static void
reveal (GtkWidget *revealer)
{
  gtk_revealer_set_transition_type (GTK_REVEALER (revealer), GTK_REVEALER_TRANSITION_TYPE_NONE);
  gtk_revealer_set_reveal_child (GTK_REVEALER (revealer), TRUE);
}

int
main (int argc, char **argv)
{
  PhoshLayoutManager layout_manager = {
    .corner_shift = atoi (argv[3]),
    .clock_box_shift = atoi (argv[4]),
    .clock_pos = strcmp (argv[5], "left") == 0 ? PHOSH_LAYOUT_CLOCK_POS_LEFT :
                 strcmp (argv[5], "right") == 0 ? PHOSH_LAYOUT_CLOCK_POS_RIGHT :
                 PHOSH_LAYOUT_CLOCK_POS_CENTER,
  };
  PhoshTopPanel self = { 0 };
  g_autoptr (GtkBuilder) builder = NULL;
  g_autoptr (GtkCssProvider) css = NULL;
  g_autoptr (GError) err = NULL;
  GtkWidget *window, *box, *row, *clock_row, *labels;
  int x, y;

  gtk_init (NULL, NULL);
  css = gtk_css_provider_new ();
  if (!gtk_css_provider_load_from_path (css, argv[2], &err))
    g_error ("%s", err->message);
  gtk_style_context_add_provider_for_screen (gdk_screen_get_default (), GTK_STYLE_PROVIDER (css),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);

  builder = gtk_builder_new_from_file (argv[1]);
#define GET(name) GTK_WIDGET (gtk_builder_get_object (builder, name))
  row = GET ("row");
  clock_row = GET ("box_clock");
  labels = GET ("box_clock_labels");
  self.box_clock_shift = GET ("box_clock_shift");
  self.btn_lock = GET ("btn_lock");
  self.btn_power = GET ("btn_power");
  self.launch_settings_revealer = GET ("launch_settings_revealer");
  self.launch_mobile_settings_revealer = GET ("launch_mobile_settings_revealer");
  set_margin (&self, &layout_manager);
  /* As when the panel is fully open */
  reveal (self.launch_settings_revealer);
  reveal (self.launch_mobile_settings_revealer);

  window = gtk_window_new (GTK_WINDOW_POPUP);
  gtk_window_set_default_size (GTK_WINDOW (window), WIDTH, 1);
  box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_container_add (GTK_CONTAINER (box), clock_row);
  gtk_container_add (GTK_CONTAINER (box), row);
  gtk_container_add (GTK_CONTAINER (window), box);
  gtk_widget_show_all (window);
  while (gtk_events_pending ())
    gtk_main_iteration ();

  report ("lock", self.btn_lock, clock_row, FALSE, FALSE);
  report ("power", self.btn_power, clock_row, TRUE, FALSE);
  report ("gear", GET ("btn_settings"), row, TRUE, TRUE);
  report ("dots", GET ("btn_mobile_settings"), row, FALSE, TRUE);
  if (!gtk_widget_translate_coordinates (labels, clock_row, 0, 0, &x, &y))
    g_error ("The clock is not on screen");
  printf ("clock %d %d\n", y, gtk_widget_get_allocated_height (labels));
  printf ("row %d\n", gtk_widget_get_allocated_height (clock_row));
  gtk_widget_destroy (window);
  g_clear_object (&self.cutout_css_provider);
  return 0;
}
