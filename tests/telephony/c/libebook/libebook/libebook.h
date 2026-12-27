// Stand-in for evolution-data-server's libebook, with the signatures of 3.62, as far as
// pocketarch-securecall's contacts.cpp uses it; the functions are in ../../securecall_contacts_harness.cpp.
// Every address book is one line of the test's setup.
#pragma once

#include <gio/gio.h>

typedef GObject ESourceRegistry;
typedef GObject ESource;
typedef GObject EClient;
typedef GObject EBookClient;
typedef struct _EBookQuery EBookQuery;
typedef enum { E_CONTACT_TEL } EContactField;
typedef enum { E_BOOK_QUERY_EQUALS_NATIONAL_PHONE_NUMBER } EBookQueryTest;

#define E_SOURCE(o) ((ESource*)(o))
#define E_BOOK_CLIENT(o) ((EBookClient*)(o))
#define E_SOURCE_EXTENSION_ADDRESS_BOOK "Address Book"

void e_source_registry_new(GCancellable* cancellable, GAsyncReadyCallback callback, gpointer data);
ESourceRegistry* e_source_registry_new_finish(GAsyncResult* result, GError** error);
GList* e_source_registry_list_enabled(ESourceRegistry* registry, const gchar* extension);

EBookQuery* e_book_query_field_test(EContactField field, EBookQueryTest test, const char* value);
gchar* e_book_query_to_string(EBookQuery* query);
void e_book_query_unref(EBookQuery* query);

void e_book_client_connect(ESource* source, guint32 wait_for_connected_seconds,
                           GCancellable* cancellable, GAsyncReadyCallback callback, gpointer data);
EClient* e_book_client_connect_finish(GAsyncResult* result, GError** error);
void e_book_client_get_contacts_uids(EBookClient* client, const gchar* sexp,
                                     GCancellable* cancellable, GAsyncReadyCallback callback,
                                     gpointer data);
gboolean e_book_client_get_contacts_uids_finish(EBookClient* client, GAsyncResult* result,
                                                GSList** uids, GError** error);
