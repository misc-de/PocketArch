/* Stand-in for gnome-desktop-4's GnomeQrWidget: the text in a label inside, the size as its size
 * request, the alternative text as its accessible label. */
#include <gnome-qr-gtk/gnome-qr-widget.h>

struct _GnomeQrWidget {
    GtkWidget parent_instance;
    GtkWidget *label;
};

G_DEFINE_FINAL_TYPE (GnomeQrWidget, gnome_qr_widget, GTK_TYPE_WIDGET)

static void
gnome_qr_widget_dispose (GObject *object)
{
    GnomeQrWidget *self = GNOME_QR_WIDGET (object);

    g_clear_pointer (&self->label, gtk_widget_unparent);
    G_OBJECT_CLASS (gnome_qr_widget_parent_class)->dispose (object);
}

static void
gnome_qr_widget_class_init (GnomeQrWidgetClass *klass)
{
    G_OBJECT_CLASS (klass)->dispose = gnome_qr_widget_dispose;
    gtk_widget_class_set_layout_manager_type (GTK_WIDGET_CLASS (klass), GTK_TYPE_BIN_LAYOUT);
}

static void
gnome_qr_widget_init (GnomeQrWidget *self)
{
    /* As narrow as a QR code: the real widget asks for its size, not for its text's */
    self->label = gtk_label_new (NULL);
    gtk_label_set_wrap (GTK_LABEL (self->label), TRUE);
    gtk_label_set_wrap_mode (GTK_LABEL (self->label), PANGO_WRAP_CHAR);
    gtk_label_set_max_width_chars (GTK_LABEL (self->label), 20);
    gtk_widget_set_parent (self->label, GTK_WIDGET (self));
}

GtkWidget *
gnome_qr_widget_new (const char *text)
{
    GnomeQrWidget *self = g_object_new (GNOME_TYPE_QR_WIDGET, NULL);

    gnome_qr_widget_set_text (self, text);
    return GTK_WIDGET (self);
}

void
gnome_qr_widget_set_text (GnomeQrWidget *self, const char *text)
{
    gtk_label_set_label (GTK_LABEL (self->label), text);
}

const char *
gnome_qr_widget_get_text (GnomeQrWidget *self)
{
    return gtk_label_get_label (GTK_LABEL (self->label));
}

void
gnome_qr_widget_set_alternative_text (GnomeQrWidget *self, const char *text)
{
    gtk_accessible_update_property (GTK_ACCESSIBLE (self), GTK_ACCESSIBLE_PROPERTY_LABEL, text, -1);
}

void
gnome_qr_widget_set_size (GnomeQrWidget *self, size_t size)
{
    gtk_widget_set_size_request (GTK_WIDGET (self), (int) size, (int) size);
}

size_t
gnome_qr_widget_get_size (GnomeQrWidget *self)
{
    int width;

    gtk_widget_get_size_request (GTK_WIDGET (self), &width, NULL);
    return width < 0 ? 0 : (size_t) width;
}
