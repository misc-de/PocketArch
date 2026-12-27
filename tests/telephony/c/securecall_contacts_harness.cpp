// The address book of pocketarch-securecall (contacts.cpp as built) with a stand-in for libebook
// (libebook/libebook.h), for test_securecall_contacts.py. Arguments: "registry MS" or "registry fail",
// then one address book each: "CONNECT_MS QUERY_MS yes|no|error", CONNECT_MS "fail" for one that
// cannot be opened. Asks for +15550100 and prints the answer with the 100-ms steps the main loop
// made until then, then waits for what is still open.
#include "platform.h"

#include <libebook/libebook.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <vector>

struct _EBookQuery {
    std::string number;
};

namespace {

struct Book {
    std::string connect, result;
    int query_ms = 0;
};

std::string registry_ms = "0";
std::vector<Book> books;
int alive = 0;       // GTasks not finished
int cancelled = 0;   // steps ended by their cancellable

GQuark quark() { return g_quark_from_static_string("eds"); }

struct Step {
    GTask* task;
    guint timer;
    gulong cancel;
    bool fail;
    gpointer value;
};

gboolean finish(gpointer data)
{
    auto* s = static_cast<Step*>(data);
    GCancellable* c = g_task_get_cancellable(s->task);
    if (c && s->cancel)
        g_signal_handler_disconnect(c, s->cancel);
    alive--;
    if (c && g_cancellable_is_cancelled(c)) {
        cancelled++;
        g_task_return_new_error(s->task, G_IO_ERROR, G_IO_ERROR_CANCELLED, "cancelled");
    } else if (s->fail) {
        g_task_return_new_error(s->task, quark(), 1, "no such address book");
    } else {
        g_task_return_pointer(s->task, s->value, nullptr);
    }
    g_object_unref(s->task);
    delete s;
    return G_SOURCE_REMOVE;
}

// Ends after that time ("fail": with an error at once), or as soon as it is cancelled
void later(gpointer source, const std::string& ms, bool fail, gpointer value, GCancellable* c,
           GAsyncReadyCallback cb, gpointer data)
{
    alive++;
    auto* s = new Step {g_task_new(source, c, cb, data), 0, 0, fail || ms == "fail", value};
    g_task_set_check_cancellable(s->task, FALSE);
    s->timer = g_timeout_add(guint(std::atoi(ms.c_str())), finish, s);
    if (c)
        s->cancel = g_signal_connect(c, "cancelled", G_CALLBACK(+[](GCancellable*, gpointer data) {
            auto* s = static_cast<Step*>(data);
            g_source_remove(s->timer);
            g_idle_add(finish, s);
        }), s);
}

Book& book_of(gpointer o) { return books[GPOINTER_TO_UINT(g_object_get_data(G_OBJECT(o), "n"))]; }

} // namespace

void e_source_registry_new(GCancellable* c, GAsyncReadyCallback cb, gpointer data)
{
    later(nullptr, registry_ms, false, nullptr, c, cb, data);
}
ESourceRegistry* e_source_registry_new_finish(GAsyncResult* r, GError** e)
{
    g_task_propagate_pointer(G_TASK(r), e);
    return *e ? nullptr : static_cast<ESourceRegistry*>(g_object_new(G_TYPE_OBJECT, nullptr));
}
GList* e_source_registry_list_enabled(ESourceRegistry*, const gchar* extension)
{
    GList* l = nullptr;
    if (std::strcmp(extension, "Address Book"))
        return l;
    for (std::size_t i = 0; i < books.size(); i++) {
        auto* o = static_cast<GObject*>(g_object_new(G_TYPE_OBJECT, nullptr));
        g_object_set_data(o, "n", GUINT_TO_POINTER(guint(i)));
        l = g_list_append(l, o);
    }
    return l;
}
EBookQuery* e_book_query_field_test(EContactField, EBookQueryTest, const char* v) { return new _EBookQuery {v}; }
gchar* e_book_query_to_string(EBookQuery* q) { return g_strdup(("(tel " + q->number + ")").c_str()); }
void e_book_query_unref(EBookQuery* q) { delete q; }
void e_book_client_connect(ESource* s, guint32 wait, GCancellable* c, GAsyncReadyCallback cb, gpointer data)
{
    g_assert(wait == 5);
    // The source stands for its client too
    later(s, book_of(s).connect, false, s, c, cb, data);
}
EClient* e_book_client_connect_finish(GAsyncResult* r, GError** e)
{
    auto* s = static_cast<GObject*>(g_task_propagate_pointer(G_TASK(r), e));
    return s ? static_cast<EClient*>(g_object_ref(s)) : nullptr;
}
void e_book_client_get_contacts_uids(EBookClient* client, const gchar* sexp, GCancellable* c,
                                     GAsyncReadyCallback cb, gpointer data)
{
    g_assert_cmpstr(sexp, ==, "(tel +15550100)");
    Book& b = book_of(client);
    later(client, std::to_string(b.query_ms), b.result == "error", nullptr, c, cb, data);
}
gboolean e_book_client_get_contacts_uids_finish(EBookClient* client, GAsyncResult* r, GSList** uids, GError** e)
{
    GError* error = nullptr;
    g_task_propagate_pointer(G_TASK(r), &error);
    if (error) {
        g_propagate_error(e, error); // frees it if nobody wants it
        return FALSE;
    }
    if (book_of(client).result == "yes")
        *uids = g_slist_append(nullptr, g_strdup("uid"));
    return TRUE;
}

namespace securecall {
std::unique_ptr<Contacts> make_contacts();
}

int main(int argc, char** argv)
{
    for (int i = 1; i < argc; i++) {
        std::istringstream in(argv[i]);
        std::string first;
        in >> first;
        if (first == "registry") {
            in >> registry_ms;
        } else {
            Book b {first, "", 0};
            in >> b.query_ms >> b.result;
            books.push_back(b);
        }
    }
    static int steps = 0, answers = 0;
    g_timeout_add(100, [](gpointer) -> gboolean { steps++; return G_SOURCE_CONTINUE; }, nullptr);
    auto contacts = securecall::make_contacts();
    bool inside = true;
    contacts->has("+15550100", [&](bool yes) {
        answers++;
        std::printf("%s after %d steps%s\n", yes ? "yes" : "no", steps, inside ? ", at once" : "");
    });
    inside = false;
    while (!answers || alive)
        g_main_context_iteration(nullptr, TRUE);
    std::printf("%d answer, %d cancelled\n", answers, cancelled);
    return 0;
}
