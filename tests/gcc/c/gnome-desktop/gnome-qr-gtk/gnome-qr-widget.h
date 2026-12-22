/* Stand-in for gnome-desktop-4's gnome-qr-widget.h (not on the host): a label inside with the text the
 * QR code would hold, so that a dump shows it (gnome_qr_stub.c). */
#pragma once

#include <gtk/gtk.h>

G_BEGIN_DECLS

#define GNOME_TYPE_QR_WIDGET (gnome_qr_widget_get_type ())
G_DECLARE_FINAL_TYPE (GnomeQrWidget, gnome_qr_widget, GNOME, QR_WIDGET, GtkWidget)

GtkWidget *gnome_qr_widget_new (const char *text);
void gnome_qr_widget_set_text (GnomeQrWidget *self, const char *text);
const char *gnome_qr_widget_get_text (GnomeQrWidget *self);
void gnome_qr_widget_set_alternative_text (GnomeQrWidget *self, const char *text);
void gnome_qr_widget_set_size (GnomeQrWidget *self, size_t size);
size_t gnome_qr_widget_get_size (GnomeQrWidget *self);

G_END_DECLS
