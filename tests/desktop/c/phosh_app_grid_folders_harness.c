/*
 * Harness for the folders made by dragging in app-grid.c of pocketarch-phosh 0150: the blocks
 * "Plinius folder name", "Plinius autoscroll" and "Plinius drop" are taken from the patch,
 * folder-info.c (with the gtk-list-models it uses) from the prepared tree; see
 * test_desktop_phosh_app_grid_drag.py. The settings live in GSettings' memory backend, the apps
 * are .desktop files in XDG_DATA_DIRS, the translations come from LOCALEDIR (domain "phosh").
 *
 *   stdin "name A B"          the name of a folder made of the apps with the ids A and B
 *   stdin "speed Y H"         plinius_autoscroll_speed (Y, H)
 *   stdin "drop-app A B"      app A dropped onto app B: plinius_drop () with B's app info
 *   stdin "drop-folder A I"   app A dropped onto the folder at index I of folder-children
 *   stdin "folders"           "folder PATH NAME|APP-ID APP-ID ..." for each of folder-children
 *   stdin "quit"              ends it
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include <gio/gio.h>
#include <gio/gdesktopappinfo.h>
#include <glib/gi18n.h>
#include <locale.h>
#include <stdio.h>
#include <string.h>

#include "folder-info.h"
#include "util.h"

#include APP_GRID_FOLDER_NAME_SOURCE
#include APP_GRID_AUTOSCROLL_SOURCE
#include APP_GRID_DROP_SOURCE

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

static GAppInfo *
app (const char *id)
{
  g_autofree char *file = g_strconcat (id, ".desktop", NULL);
  GDesktopAppInfo *info = g_desktop_app_info_new (file);

  if (info == NULL) {
    say ("no app %s", id);
    exit (1);
  }
  return G_APP_INFO (info);
}

/* plinius_drop () as the grid's idle runs it */
static void
drop (GAppInfo *dragged, GObject *target)
{
  PliniusDrop *d = g_new0 (PliniusDrop, 1);

  d->app = dragged;
  d->target = target;
  if (plinius_drop (d) != G_SOURCE_REMOVE)
    say ("drop wants to run again");
  plinius_drop_free (d);
}

static void
list_folders (void)
{
  g_autoptr (GSettings) settings = g_settings_new (PHOSH_FOLDERS_SCHEMA_ID);
  g_auto (GStrv) paths = g_settings_get_strv (settings, "folder-children");

  for (int i = 0; paths[i]; i++) {
    g_autoptr (PhoshFolderInfo) folder = phosh_folder_info_new_from_folder_path (paths[i]);
    GListModel *apps = phosh_folder_info_get_app_infos (folder);
    g_autoptr (GString) line = g_string_new (NULL);

    g_string_printf (line, "folder %s %s|", paths[i], phosh_folder_info_get_name (folder));
    for (guint j = 0; j < g_list_model_get_n_items (apps); j++) {
      g_autoptr (GAppInfo) info = g_list_model_get_item (apps, j);

      g_string_append_printf (line, "%s%s", j ? " " : "", g_app_info_get_id (info));
    }
    say ("%s", line->str);
  }
}

int
main (void)
{
  char line[512];

  setlocale (LC_ALL, "");
  bindtextdomain ("phosh", g_getenv ("LOCALEDIR"));
  bind_textdomain_codeset ("phosh", "UTF-8");
  textdomain ("phosh");

  say ("ready");
  while (fgets (line, sizeof line, stdin)) {
    char a[200], b[200];
    double y, h;
    int index;

    if (sscanf (line, "name %199s %199s", a, b) == 2) {
      g_autoptr (GAppInfo) first = app (a);
      g_autoptr (GAppInfo) second = app (b);

      say ("name %s", plinius_folder_name (first, second));
    } else if (sscanf (line, "speed %lf %lf", &y, &h) == 2) {
      say ("speed %.1f", plinius_autoscroll_speed (y, h));
    } else if (sscanf (line, "drop-app %199s %199s", a, b) == 2) {
      drop (app (a), G_OBJECT (app (b)));
    } else if (sscanf (line, "drop-folder %199s %d", a, &index) == 2) {
      g_autoptr (GSettings) settings = g_settings_new (PHOSH_FOLDERS_SCHEMA_ID);
      g_auto (GStrv) paths = g_settings_get_strv (settings, "folder-children");

      if (index < 0 || index >= (int) g_strv_length (paths)) {
        say ("no folder %d", index);
        return 1;
      }
      drop (app (a), G_OBJECT (phosh_folder_info_new_from_folder_path (paths[index])));
    } else if (strncmp (line, "folders", 7) == 0) {
      list_folders ();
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
