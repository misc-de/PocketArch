/*
 * cc-plinius-legal.c
 *
 * Plinius: "Legal Notices" at the end of About. The page names the license of PocketArch and
 * where its source code is, and leads to every installed package: its version, its license, its
 * project page, for our packages the folder with PKGBUILD and patches on GitHub, and every
 * license text the phone has for it.
 *
 * The packages come from pacman's local database (PACMAN_LOCAL/<name>-<version>/desc), read in
 * a thread when the list opens; ours are those of our repo (pacman -Sl pocketarch, and its
 * former name plinius). The license texts of a package are the files it installs under
 * /usr/share/licenses (its file list, read when its page opens) and, for each license
 * identifier it names, the standard text of the licenses package (SPDX_DIR/<id>.txt, an
 * exception after WITH in SPDX_DIR/exceptions/), when there is one.
 *
 * The list is a GtkListView: a phone has more than a thousand packages, and only the rows on
 * screen are made.
 *
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-legal"

#include <glib/gi18n.h>
#include <string.h>

#include "cc-plinius-legal.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define PACMAN_LOCAL "/var/lib/pacman/local"
#define LICENSES_DIR "/usr/share/licenses"
#define SPDX_DIR     "/usr/share/licenses/spdx"
#define OWN_LICENSE  "/usr/share/licenses/pocketarch-base/LICENSE"
/* Where a package's files under LICENSES_DIR are in its file list (paths without the "/") */
#define LICENSES_PREFIX "usr/share/licenses/"
#define SOURCE_URL   "https://github.com/misc-de/PocketArch"
#define SOURCE_NAME  "github.com/misc-de/PocketArch"
#define PACKAGES_URL "https://github.com/misc-de/PocketArch/tree/main/pkgbuilds/"
/* More of a license text is not shown (the longest standard texts are about 60 KiB) */
#define MAX_TEXT (1024 * 1024)

#define PAGE_TAG     "plinius-legal"
#define LIST_TAG     "plinius-legal-packages"

/* Our repo and its former name, as pacman.conf has them (cc-plinius-software.c) */
static const char *const own_repos[] = { "pocketarch", "plinius", NULL };

typedef struct {
    char *name;
    char *version;
    char *base;      /* the package it was built with, the folder in pkgbuilds/ */
    char *desc;
    char *url;
    char **licenses; /* the lines of %LICENSE%: SPDX expressions, or older names */
    char *dir;       /* its folder in PACMAN_LOCAL */
    char *summary;   /* "version · licenses", the list's subtitle */
    char *search;    /* name and licenses, case-folded */
    gboolean ours;
} Package;

static void
package_free (Package *p)
{
    g_free (p->name);
    g_free (p->version);
    g_free (p->base);
    g_free (p->desc);
    g_free (p->url);
    g_strfreev (p->licenses);
    g_free (p->dir);
    g_free (p->summary);
    g_free (p->search);
    g_free (p);
}

/* The licenses as one line; NULL if the package names none */
static char *
licenses_text (Package *p)
{
    if (p->licenses == NULL || p->licenses[0] == NULL)
        return NULL;
    return g_strjoinv (", ", p->licenses);
}

/* A package from the text of its desc file; NULL without name or version */
static Package *
package_from_desc (const char *dir, const char *text)
{
    g_auto(GStrv) lines = g_strsplit (text, "\n", -1);
    g_autoptr(GPtrArray) licenses = g_ptr_array_new_with_free_func (g_free);
    g_autofree char *joined = NULL;
    g_autofree char *search = NULL;
    Package *p = g_new0 (Package, 1);
    const char *section = NULL;

    for (char **l = lines; *l != NULL; l++) {
        char **field = NULL;

        if (**l == '\0') {
            section = NULL;
            continue;
        }
        if (section == NULL) {
            if (**l == '%')
                section = *l;
            continue;
        }
        if (g_str_equal (section, "%LICENSE%")) {
            g_ptr_array_add (licenses, g_strdup (*l));
            continue;
        }
        if (g_str_equal (section, "%NAME%"))
            field = &p->name;
        else if (g_str_equal (section, "%VERSION%"))
            field = &p->version;
        else if (g_str_equal (section, "%BASE%"))
            field = &p->base;
        else if (g_str_equal (section, "%DESC%"))
            field = &p->desc;
        else if (g_str_equal (section, "%URL%"))
            field = &p->url;
        if (field != NULL && *field == NULL)
            *field = g_strdup (*l);
    }

    if (p->name == NULL || p->version == NULL) {
        package_free (p);
        return NULL;
    }
    if (p->base == NULL)
        p->base = g_strdup (p->name);
    g_ptr_array_add (licenses, NULL);
    p->licenses = (char **) g_ptr_array_steal (licenses, NULL);
    p->dir = g_strdup (dir);

    joined = licenses_text (p);
    p->summary = joined != NULL ? g_strdup_printf ("%s · %s", p->version, joined) : g_strdup (p->version);
    search = g_strconcat (p->name, " ", joined != NULL ? joined : "", NULL);
    p->search = g_utf8_casefold (search, -1);
    return p;
}

/* The names of the packages in our repo (a repo pacman.conf does not have gives none) */
static GHashTable *
own_packages (void)
{
    GHashTable *names = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);

    for (guint i = 0; own_repos[i] != NULL; i++) {
        const char *argv[] = { "pacman", "-Sl", own_repos[i], NULL };
        g_autofree char *out = NULL;
        g_auto(GStrv) lines = NULL;

        if (!g_spawn_sync (NULL, (char **) argv, NULL, G_SPAWN_SEARCH_PATH | G_SPAWN_STDERR_TO_DEV_NULL,
                           NULL, NULL, &out, NULL, NULL, NULL) || out == NULL)
            continue;
        lines = g_strsplit (out, "\n", -1);
        for (char **l = lines; *l != NULL; l++) {
            /* "REPO NAME VERSION [installed]" */
            g_auto(GStrv) parts = g_strsplit (*l, " ", 3);

            if (g_strv_length (parts) >= 3 && g_str_equal (parts[0], own_repos[i]))
                g_hash_table_add (names, g_strdup (parts[1]));
        }
    }
    return names;
}

static int
compare_names (gconstpointer a, gconstpointer b)
{
    const Package *pa = *(Package **) a;
    const Package *pb = *(Package **) b;

    return strcmp (pa->name, pb->name);
}

/* Runs in a thread: every installed package, sorted by name */
static void
load_thread (GTask *task, gpointer source, gpointer data, GCancellable *cancellable)
{
    g_autoptr(GPtrArray) packages = g_ptr_array_new_with_free_func ((GDestroyNotify) package_free);
    g_autoptr(GHashTable) ours = NULL;
    g_autoptr(GError) error = NULL;
    g_autoptr(GDir) dir = g_dir_open (PACMAN_LOCAL, 0, &error);
    const char *entry;

    if (dir == NULL) {
        g_task_return_error (task, g_steal_pointer (&error));
        return;
    }
    ours = own_packages ();
    while ((entry = g_dir_read_name (dir)) != NULL) {
        g_autofree char *path = g_build_filename (PACMAN_LOCAL, entry, "desc", NULL);
        g_autofree char *text = NULL;
        Package *p;

        if (g_task_return_error_if_cancelled (task))
            return;
        /* Not a package's folder (ALPM_DB_VERSION) or unreadable: left out */
        if (!g_file_get_contents (path, &text, NULL, NULL))
            continue;
        p = package_from_desc (entry, text);
        if (p == NULL)
            continue;
        p->ours = g_hash_table_contains (ours, p->name);
        g_ptr_array_add (packages, p);
    }
    g_ptr_array_sort (packages, compare_names);
    g_task_return_pointer (task, g_steal_pointer (&packages), (GDestroyNotify) g_ptr_array_unref);
}


/* --- Rows and pages --- */

static void
launch_uri (GtkWidget *widget, const char *uri)
{
    g_autoptr(GtkUriLauncher) launcher = gtk_uri_launcher_new (uri);

    gtk_uri_launcher_launch (launcher, GTK_WINDOW (gtk_widget_get_root (widget)), NULL, NULL, NULL);
}

static void
push_page (GtkWidget *from, GtkWidget *page)
{
    GtkWidget *view = gtk_widget_get_ancestor (from, ADW_TYPE_NAVIGATION_VIEW);

    g_object_ref_sink (page);
    if (view != NULL)
        adw_navigation_view_push (ADW_NAVIGATION_VIEW (view), ADW_NAVIGATION_PAGE (page));
    g_object_unref (page);
}

static GtkWidget *
row_new (const char *title, const char *subtitle)
{
    GtkWidget *row = adw_action_row_new ();

    /* Names, addresses and descriptions of packages are no markup */
    adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    if (subtitle != NULL)
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    return row;
}

static GtkWidget *
property_row_new (const char *title, const char *subtitle)
{
    GtkWidget *row = row_new (title, subtitle);

    adw_action_row_set_subtitle_selectable (ADW_ACTION_ROW (row), TRUE);
    gtk_widget_add_css_class (row, "property");
    return row;
}

static void
link_row_activated_cb (AdwActionRow *row)
{
    launch_uri (GTK_WIDGET (row), g_object_get_data (G_OBJECT (row), "uri"));
}

/* A row that opens @uri in the browser */
static GtkWidget *
link_row_new (const char *title, const char *subtitle, const char *uri)
{
    GtkWidget *row = row_new (title, subtitle);

    adw_action_row_add_suffix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("adw-external-link-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    g_object_set_data_full (G_OBJECT (row), "uri", g_strdup (uri), g_free);
    g_signal_connect (row, "activated", G_CALLBACK (link_row_activated_cb), NULL);
    return row;
}

/* A row with an arrow that opens a page */
static GtkWidget *
page_row_new (const char *title, const char *subtitle, GCallback activated, gpointer data)
{
    GtkWidget *row = row_new (title, subtitle);

    adw_action_row_add_suffix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    g_signal_connect (row, "activated", activated, data);
    return row;
}

static GtkWidget *
navigation_page_new (GtkWidget *content, const char *title, const char *tag)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), content);
    if (tag != NULL)
        return GTK_WIDGET (adw_navigation_page_new_with_tag (toolbar, title, tag));
    return GTK_WIDGET (adw_navigation_page_new (toolbar, title));
}

/* A license text as a page of its own, titled @title */
static GtkWidget *
text_page_new (const char *title, const char *path)
{
    g_autofree char *text = NULL;
    g_autofree char *valid = NULL;
    g_autoptr(GError) error = NULL;
    gsize length = 0;
    GtkWidget *view = gtk_text_view_new ();
    GtkWidget *scrolled = gtk_scrolled_window_new ();

    if (g_file_get_contents (path, &text, &length, &error))
        valid = g_utf8_make_valid (text, MIN (length, MAX_TEXT));
    else
        valid = g_strdup (P_("This text could not be read."));

    gtk_text_view_set_editable (GTK_TEXT_VIEW (view), FALSE);
    gtk_text_view_set_cursor_visible (GTK_TEXT_VIEW (view), FALSE);
    gtk_text_view_set_wrap_mode (GTK_TEXT_VIEW (view), GTK_WRAP_WORD_CHAR);
    gtk_text_view_set_monospace (GTK_TEXT_VIEW (view), TRUE);
    gtk_text_view_set_left_margin (GTK_TEXT_VIEW (view), 18);
    gtk_text_view_set_right_margin (GTK_TEXT_VIEW (view), 18);
    gtk_text_view_set_top_margin (GTK_TEXT_VIEW (view), 12);
    gtk_text_view_set_bottom_margin (GTK_TEXT_VIEW (view), 18);
    gtk_text_buffer_set_text (gtk_text_view_get_buffer (GTK_TEXT_VIEW (view)), valid, -1);
    gtk_scrolled_window_set_policy (GTK_SCROLLED_WINDOW (scrolled), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scrolled), view);
    gtk_widget_set_vexpand (scrolled, TRUE);
    return navigation_page_new (scrolled, title, NULL);
}

static void
text_row_activated_cb (AdwActionRow *row)
{
    push_page (GTK_WIDGET (row),
               text_page_new (g_object_get_data (G_OBJECT (row), "title"), g_object_get_data (G_OBJECT (row), "path")));
}

static GtkWidget *
text_row_new (const char *title, const char *subtitle, const char *path)
{
    GtkWidget *row = page_row_new (title, subtitle, G_CALLBACK (text_row_activated_cb), NULL);

    g_object_set_data_full (G_OBJECT (row), "title", g_strdup (title), g_free);
    g_object_set_data_full (G_OBJECT (row), "path", g_strdup (path), g_free);
    return row;
}


/* --- A package's page --- */

/* The files the package installs under LICENSES_DIR, relative to it ("bash/COPYING") */
static GPtrArray *
license_files (Package *p)
{
    GPtrArray *files = g_ptr_array_new_with_free_func (g_free);
    g_autofree char *path = g_build_filename (PACMAN_LOCAL, p->dir, "files", NULL);
    g_autofree char *text = NULL;
    g_auto(GStrv) lines = NULL;
    gboolean in_files = FALSE;

    if (!g_file_get_contents (path, &text, NULL, NULL))
        return files;
    lines = g_strsplit (text, "\n", -1);
    for (char **l = lines; *l != NULL; l++) {
        if (**l == '%') {
            in_files = g_str_equal (*l, "%FILES%");
            continue;
        }
        if (in_files && g_str_has_prefix (*l, LICENSES_PREFIX) && !g_str_has_suffix (*l, "/")
            && (*l)[strlen (LICENSES_PREFIX)] != '\0')
            g_ptr_array_add (files, g_strdup (*l + strlen (LICENSES_PREFIX)));
    }
    return files;
}

/* The standard texts of the identifiers in @licenses that the licenses package has, as paths
 * relative to SPDX_DIR ("MIT.txt", "exceptions/Classpath-exception-2.0.txt"), each once */
static GPtrArray *
standard_texts (char **licenses)
{
    GPtrArray *texts = g_ptr_array_new_with_free_func (g_free);

    for (char **line = licenses; line != NULL && *line != NULL; line++) {
        g_autofree char *spaced = g_strdup (*line);
        g_auto(GStrv) words = NULL;
        gboolean exception = FALSE;

        g_strdelimit (spaced, "()", ' ');
        words = g_strsplit (spaced, " ", -1);
        for (char **w = words; *w != NULL; w++) {
            g_autofree char *rel = NULL;
            g_autofree char *path = NULL;

            if (**w == '\0' || g_ascii_strcasecmp (*w, "AND") == 0 || g_ascii_strcasecmp (*w, "OR") == 0)
                continue;
            if (g_ascii_strcasecmp (*w, "WITH") == 0) {
                exception = TRUE;
                continue;
            }
            /* No path out of the folder: an identifier is letters, digits, "-", "." and "+" */
            if (strchr (*w, '/') != NULL || g_str_has_prefix (*w, ".")) {
                exception = FALSE;
                continue;
            }
            rel = exception ? g_strconcat ("exceptions/", *w, ".txt", NULL) : g_strconcat (*w, ".txt", NULL);
            exception = FALSE;
            path = g_build_filename (SPDX_DIR, rel, NULL);
            if (g_file_test (path, G_FILE_TEST_IS_REGULAR)
                && !g_ptr_array_find_with_equal_func (texts, rel, g_str_equal, NULL))
                g_ptr_array_add (texts, g_steal_pointer (&rel));
        }
    }
    return texts;
}

static GtkWidget *
package_page_new (GPtrArray *all, Package *p)
{
    GtkWidget *prefs = adw_preferences_page_new ();
    GtkWidget *group = adw_preferences_group_new ();
    GtkWidget *texts_group = adw_preferences_group_new ();
    g_autofree char *licenses = licenses_text (p);
    g_autoptr(GPtrArray) files = license_files (p);
    g_autoptr(GPtrArray) standard = standard_texts (p->licenses);
    GtkWidget *page;

    if (p->desc != NULL && *p->desc != '\0') {
        g_autofree char *escaped = g_markup_escape_text (p->desc, -1);

        adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (group), escaped);
    }
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), property_row_new (P_("Version"), p->version));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group),
                               property_row_new (P_("License"), licenses != NULL ? licenses : P_("Unknown")));
    if (p->url != NULL && *p->url != '\0')
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), link_row_new (P_("Project Website"), p->url, p->url));
    if (p->ours) {
        g_autofree char *uri = g_strconcat (PACKAGES_URL, p->base, NULL);

        adw_preferences_group_add (ADW_PREFERENCES_GROUP (group),
                                   link_row_new (P_("Source and Our Changes"),
                                                 P_("PKGBUILD and patches of PocketArch on GitHub"), uri));
    }
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), ADW_PREFERENCES_GROUP (group));

    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (texts_group), P_("License Texts"));
    for (guint i = 0; i < files->len; i++) {
        const char *rel = g_ptr_array_index (files, i);
        g_autofree char *path = g_build_filename (LICENSES_DIR, rel, NULL);

        adw_preferences_group_add (ADW_PREFERENCES_GROUP (texts_group), text_row_new (rel, NULL, path));
    }
    for (guint i = 0; i < standard->len; i++) {
        const char *rel = g_ptr_array_index (standard, i);
        g_autofree char *path = g_build_filename (SPDX_DIR, rel, NULL);
        g_autofree char *id = g_path_get_basename (rel);

        *strrchr (id, '.') = '\0';
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (texts_group),
                                   text_row_new (id, P_("Standard text of this license"), path));
    }
    if (files->len == 0 && standard->len == 0)
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (texts_group),
                                   row_new (P_("No license text on this phone"), NULL));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), ADW_PREFERENCES_GROUP (texts_group));

    page = navigation_page_new (prefs, p->name, NULL);
    /* The package lives in the list's array */
    g_object_set_data_full (G_OBJECT (page), "plinius-legal-packages", g_ptr_array_ref (all),
                            (GDestroyNotify) g_ptr_array_unref);
    return page;
}


/* --- The list of packages --- */

typedef struct {
    GtkStack           *stack;
    GtkStringList      *names;
    GtkCustomFilter    *filter;
    GtkFilterListModel *filtered;
    GPtrArray          *packages;  /* Package *, NULL until read */
    GHashTable         *by_name;   /* name → Package *, of packages */
    char               *query;     /* case-folded, NULL for all */
    GCancellable       *cancellable;
} ListPage;

static void
list_page_free (ListPage *lp)
{
    g_cancellable_cancel (lp->cancellable);
    g_object_unref (lp->cancellable);
    g_object_unref (lp->names);
    g_object_unref (lp->filter);
    g_object_unref (lp->filtered);
    g_clear_pointer (&lp->packages, g_ptr_array_unref);
    g_hash_table_unref (lp->by_name);
    g_free (lp->query);
    g_free (lp);
}

static gboolean
filter_func (gpointer item, gpointer data)
{
    ListPage *lp = data;
    Package *p;

    if (lp->query == NULL)
        return TRUE;
    p = g_hash_table_lookup (lp->by_name, gtk_string_object_get_string (item));
    return p != NULL && strstr (p->search, lp->query) != NULL;
}

static void
update_view (ListPage *lp)
{
    if (lp->packages == NULL)
        return;
    gtk_stack_set_visible_child_name (lp->stack, g_list_model_get_n_items (G_LIST_MODEL (lp->filtered)) > 0
                                                 ? "list" : "empty");
}

static void
search_changed_cb (GtkSearchEntry *entry, ListPage *lp)
{
    g_autofree char *query = g_strstrip (g_strdup (gtk_editable_get_text (GTK_EDITABLE (entry))));

    g_free (lp->query);
    lp->query = *query != '\0' ? g_utf8_casefold (query, -1) : NULL;
    gtk_filter_changed (GTK_FILTER (lp->filter), GTK_FILTER_CHANGE_DIFFERENT);
    update_view (lp);
}

static void
loaded_cb (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GError) error = NULL;
    GPtrArray *packages = g_task_propagate_pointer (G_TASK (result), &error);
    ListPage *lp = data;
    g_autofree const char **names = NULL;

    /* The page is gone */
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (packages == NULL) {
        g_debug ("Could not read %s: %s", PACMAN_LOCAL, error->message);
        gtk_stack_set_visible_child_name (lp->stack, "error");
        return;
    }

    lp->packages = packages;
    names = g_new0 (const char *, packages->len + 1);
    for (guint i = 0; i < packages->len; i++) {
        Package *p = g_ptr_array_index (packages, i);

        g_hash_table_insert (lp->by_name, p->name, p);
        names[i] = p->name;
    }
    gtk_string_list_splice (lp->names, 0, 0, names);
    update_view (lp);
}

static void
item_setup_cb (GtkSignalListItemFactory *factory, GtkListItem *item)
{
    GtkWidget *box = gtk_box_new (GTK_ORIENTATION_HORIZONTAL, 12);
    GtkWidget *labels = gtk_box_new (GTK_ORIENTATION_VERTICAL, 3);
    GtkWidget *title = gtk_label_new (NULL);
    GtkWidget *subtitle = gtk_label_new (NULL);

    gtk_label_set_xalign (GTK_LABEL (title), 0);
    gtk_label_set_ellipsize (GTK_LABEL (title), PANGO_ELLIPSIZE_END);
    gtk_label_set_xalign (GTK_LABEL (subtitle), 0);
    gtk_label_set_ellipsize (GTK_LABEL (subtitle), PANGO_ELLIPSIZE_END);
    gtk_widget_add_css_class (subtitle, "dim-label");
    gtk_widget_add_css_class (subtitle, "caption");
    gtk_box_append (GTK_BOX (labels), title);
    gtk_box_append (GTK_BOX (labels), subtitle);
    gtk_widget_set_hexpand (labels, TRUE);
    gtk_widget_set_valign (labels, GTK_ALIGN_CENTER);
    gtk_box_append (GTK_BOX (box), labels);
    gtk_box_append (GTK_BOX (box), gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_widget_set_margin_start (box, 12);
    gtk_widget_set_margin_end (box, 12);
    gtk_widget_set_margin_top (box, 10);
    gtk_widget_set_margin_bottom (box, 10);
    g_object_set_data (G_OBJECT (item), "title", title);
    g_object_set_data (G_OBJECT (item), "subtitle", subtitle);
    gtk_list_item_set_child (item, box);
}

static void
item_bind_cb (GtkSignalListItemFactory *factory, GtkListItem *item, ListPage *lp)
{
    const char *name = gtk_string_object_get_string (gtk_list_item_get_item (item));
    Package *p = g_hash_table_lookup (lp->by_name, name);

    gtk_label_set_text (g_object_get_data (G_OBJECT (item), "title"), name);
    gtk_label_set_text (g_object_get_data (G_OBJECT (item), "subtitle"), p != NULL ? p->summary : "");
    gtk_list_item_set_accessible_label (item, name);
}

static void
list_activate_cb (GtkListView *view, guint position, ListPage *lp)
{
    g_autoptr(GtkStringObject) item = g_list_model_get_item (G_LIST_MODEL (lp->filtered), position);
    Package *p = item != NULL ? g_hash_table_lookup (lp->by_name, gtk_string_object_get_string (item)) : NULL;

    if (p != NULL)
        push_page (GTK_WIDGET (view), package_page_new (lp->packages, p));
}

static GtkWidget *
status_page_new (const char *icon, const char *title)
{
    GtkWidget *status = adw_status_page_new ();

    adw_status_page_set_icon_name (ADW_STATUS_PAGE (status), icon);
    adw_status_page_set_title (ADW_STATUS_PAGE (status), title);
    return status;
}

static GtkWidget *
list_page_new (void)
{
    ListPage *lp = g_new0 (ListPage, 1);
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *search = gtk_search_entry_new ();
    GtkWidget *search_clamp = adw_clamp_new ();
    GtkWidget *scrolled = gtk_scrolled_window_new ();
    GtkWidget *clamp = adw_clamp_scrollable_new ();
    GtkWidget *spinner = adw_spinner_new ();
    GtkListItemFactory *factory = gtk_signal_list_item_factory_new ();
    GtkWidget *list;
    GtkWidget *page;
    g_autoptr(GTask) task = NULL;

    lp->cancellable = g_cancellable_new ();
    lp->by_name = g_hash_table_new (g_str_hash, g_str_equal);
    lp->names = gtk_string_list_new (NULL);
    lp->filter = gtk_custom_filter_new (filter_func, lp, NULL);
    lp->filtered = gtk_filter_list_model_new (G_LIST_MODEL (g_object_ref (lp->names)),
                                              GTK_FILTER (g_object_ref (lp->filter)));

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    gtk_search_entry_set_placeholder_text (GTK_SEARCH_ENTRY (search), P_("Search packages or licenses"));
    g_signal_connect (search, "search-changed", G_CALLBACK (search_changed_cb), lp);
    adw_clamp_set_child (ADW_CLAMP (search_clamp), search);
    gtk_widget_set_margin_start (search_clamp, 12);
    gtk_widget_set_margin_end (search_clamp, 12);
    gtk_widget_set_margin_bottom (search_clamp, 6);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), search_clamp);

    g_signal_connect (factory, "setup", G_CALLBACK (item_setup_cb), NULL);
    g_signal_connect (factory, "bind", G_CALLBACK (item_bind_cb), lp);
    list = gtk_list_view_new (GTK_SELECTION_MODEL (gtk_no_selection_new (G_LIST_MODEL (g_object_ref (lp->filtered)))),
                              factory);
    gtk_list_view_set_single_click_activate (GTK_LIST_VIEW (list), TRUE);
    gtk_widget_add_css_class (list, "card");
    gtk_widget_add_css_class (list, "separators");
    gtk_widget_set_overflow (list, GTK_OVERFLOW_HIDDEN);
    gtk_widget_set_margin_start (list, 12);
    gtk_widget_set_margin_end (list, 12);
    gtk_widget_set_margin_top (list, 6);
    gtk_widget_set_margin_bottom (list, 18);
    g_signal_connect (list, "activate", G_CALLBACK (list_activate_cb), lp);
    adw_clamp_scrollable_set_child (ADW_CLAMP_SCROLLABLE (clamp), list);
    gtk_scrolled_window_set_policy (GTK_SCROLLED_WINDOW (scrolled), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scrolled), clamp);
    gtk_widget_set_vexpand (scrolled, TRUE);

    gtk_widget_set_size_request (spinner, 32, 32);
    gtk_widget_set_halign (spinner, GTK_ALIGN_CENTER);
    gtk_widget_set_valign (spinner, GTK_ALIGN_CENTER);
    lp->stack = GTK_STACK (gtk_stack_new ());
    gtk_stack_add_named (lp->stack, spinner, "loading");
    gtk_stack_add_named (lp->stack, scrolled, "list");
    gtk_stack_add_named (lp->stack, status_page_new ("edit-find-symbolic", P_("No Results Found")), "empty");
    gtk_stack_add_named (lp->stack,
                         status_page_new ("dialog-warning-symbolic", P_("The installed packages could not be read")),
                         "error");
    gtk_stack_set_visible_child_name (lp->stack, "loading");
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), GTK_WIDGET (lp->stack));

    page = GTK_WIDGET (adw_navigation_page_new_with_tag (toolbar, P_("Packages and Licenses"), LIST_TAG));
    g_object_set_data_full (G_OBJECT (page), LIST_TAG, lp, (GDestroyNotify) list_page_free);

    task = g_task_new (NULL, lp->cancellable, loaded_cb, lp);
    g_task_run_in_thread (task, load_thread);
    return page;
}


/* --- Legal Notices --- */

static void
own_license_activated_cb (AdwActionRow *row)
{
    push_page (GTK_WIDGET (row), text_page_new (P_("License of PocketArch"), OWN_LICENSE));
}

static void
packages_activated_cb (AdwActionRow *row)
{
    push_page (GTK_WIDGET (row), list_page_new ());
}

/**
 * cc_plinius_legal_page_new:
 *
 * The page "Legal Notices": PocketArch's license and source code, and the way to the installed
 * packages with their licenses.
 */
GtkWidget *
cc_plinius_legal_page_new (void)
{
    GtkWidget *prefs = adw_preferences_page_new ();
    GtkWidget *own = adw_preferences_group_new ();
    GtkWidget *installed = adw_preferences_group_new ();
    GtkWidget *vendor = adw_preferences_group_new ();

    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (own), "PocketArch");
    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (own),
                                           P_("PocketArch is free software: you may use, study, share and "
                                              "improve it. Every program on this phone keeps the license "
                                              "its authors chose."));
    if (g_file_test (OWN_LICENSE, G_FILE_TEST_IS_REGULAR))
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (own),
                                   page_row_new (P_("License of PocketArch"), P_("MIT License"),
                                                 G_CALLBACK (own_license_activated_cb), NULL));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (own), link_row_new (P_("Source Code"), SOURCE_NAME, SOURCE_URL));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), ADW_PREFERENCES_GROUP (own));

    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (installed), P_("Installed Software"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (installed),
                               page_row_new (P_("Packages and Licenses"), P_("Every installed package with its license"),
                                             G_CALLBACK (packages_activated_cb), NULL));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), ADW_PREFERENCES_GROUP (installed));

    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (vendor),
                                           P_("The firmware and the Android drivers of the phone's manufacturer "
                                              "are not part of PocketArch. They stay on the phone under the "
                                              "manufacturer's license."));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), ADW_PREFERENCES_GROUP (vendor));

    return navigation_page_new (prefs, P_("Legal Notices"), PAGE_TAG);
}

static void
legal_row_activated_cb (AdwActionRow *row)
{
    push_page (GTK_WIDGET (row), cc_plinius_legal_page_new ());
}

/**
 * cc_plinius_legal_row_setup:
 * @row: the "Legal Notices" row at the end of About
 *
 * Gives @row our title and subtitle (our gettext domain), lets it open our page and shows it.
 */
void
cc_plinius_legal_row_setup (AdwActionRow *row)
{
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("_Legal Notices"));
    adw_preferences_row_set_use_underline (ADW_PREFERENCES_ROW (row), TRUE);
    adw_action_row_set_subtitle (row, P_("Licenses and source code"));
    adw_action_row_add_suffix (row, gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    g_signal_connect (row, "activated", G_CALLBACK (legal_row_activated_cb), NULL);
    gtk_widget_set_visible (GTK_WIDGET (row), TRUE);
}
