// SPDX-License-Identifier: MIT
// The address book for the service (platform.h): whether a number belongs to a contact, in any
// address book of evolution-data-server, compared as GNOME Contacts and Calls do (the national
// part of the number). Every step is asynchronous and all address books are asked at once: a remote
// one can take seconds, and the service has calls to look after meanwhile.
#include "platform.h"

#include <libebook/libebook.h>

namespace securecall {

namespace {

constexpr guint32 kConnectWait = 5;   // seconds for an address book to open
constexpr guint kAnswerWait = 10;     // seconds until a number counts as no contact

// One number asked for: lives until its last step has ended, answers once
struct Query {
    std::string sexp;
    std::function<void(bool)> done;
    GCancellable* cancel = g_cancellable_new();
    guint timeout = 0;
    int books = 0;                    // address books still to answer
    ESourceRegistry* registry = nullptr;

    ~Query()
    {
        g_clear_object(&registry);
        g_object_unref(cancel);
    }

    void answer(bool yes)
    {
        if (!done)
            return;
        if (timeout)
            g_source_remove(timeout);
        timeout = 0;
        auto tell = std::move(done);
        done = nullptr;
        // The other address books need not go on
        g_cancellable_cancel(cancel);
        tell(yes);
    }

    void book_done(bool yes)
    {
        books--;
        if (yes || books == 0)
            answer(yes);
    }
};
using QueryPtr = std::shared_ptr<Query>;

// A reference to the query for one asynchronous step
gpointer hold(const QueryPtr& q) { return new QueryPtr(q); }
QueryPtr taken(gpointer data)
{
    std::unique_ptr<QueryPtr> held(static_cast<QueryPtr*>(data));
    return *held;
}

void on_uids(GObject* client, GAsyncResult* res, gpointer data)
{
    QueryPtr q = taken(data);
    GSList* uids = nullptr;
    bool found = e_book_client_get_contacts_uids_finish(E_BOOK_CLIENT(client), res, &uids, nullptr)
                 && uids;
    g_slist_free_full(uids, g_free);
    q->book_done(found);
}

void on_client(GObject*, GAsyncResult* res, gpointer data)
{
    QueryPtr q = taken(data);
    EClient* client = e_book_client_connect_finish(res, nullptr);
    if (!client) {
        q->book_done(false);
        return;
    }
    e_book_client_get_contacts_uids(E_BOOK_CLIENT(client), q->sexp.c_str(), q->cancel, on_uids,
                                    hold(q));
    g_object_unref(client);
}

void on_registry(GObject*, GAsyncResult* res, gpointer data)
{
    QueryPtr q = taken(data);
    GError* error = nullptr;
    q->registry = e_source_registry_new_finish(res, &error);
    if (!q->registry) {
        // Not a message for a query that has timed out: it cancelled this step itself
        if (q->done)
            g_warning("address book: %s", error->message);
        g_error_free(error);
        q->answer(false);
        return;
    }
    GList* sources = e_source_registry_list_enabled(q->registry,
                                                    E_SOURCE_EXTENSION_ADDRESS_BOOK);
    q->books = int(g_list_length(sources));
    for (GList* l = sources; l; l = l->next)
        e_book_client_connect(E_SOURCE(l->data), kConnectWait, q->cancel, on_client, hold(q));
    if (!sources)
        q->answer(false);
    g_list_free_full(sources, g_object_unref);
}

class AddressBook final : public Contacts {
public:
    void has(const std::string& number, std::function<void(bool)> done) override
    {
        auto q = std::make_shared<Query>();
        q->done = std::move(done);
        EBookQuery* query = e_book_query_field_test(E_CONTACT_TEL,
                                                    E_BOOK_QUERY_EQUALS_NATIONAL_PHONE_NUMBER,
                                                    number.c_str());
        gchar* sexp = e_book_query_to_string(query);
        e_book_query_unref(query);
        q->sexp = sexp;
        g_free(sexp);
        q->timeout = g_timeout_add_seconds_full(G_PRIORITY_DEFAULT, kAnswerWait,
                                                [](gpointer data) -> gboolean {
            Query& q = **static_cast<QueryPtr*>(data);
            q.timeout = 0;
            q.answer(false);
            return G_SOURCE_REMOVE;
        }, hold(q), [](gpointer data) { taken(data); });
        e_source_registry_new(q->cancel, on_registry, hold(q));
    }
};

} // namespace

std::unique_ptr<Contacts> make_contacts() { return std::make_unique<AddressBook>(); }

} // namespace securecall
