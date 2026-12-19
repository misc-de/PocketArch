// SPDX-License-Identifier: MIT
// The address book for the service (platform.h): whether a number belongs to a contact, in any
// address book of evolution-data-server, compared as GNOME Contacts and Calls do (the national
// part of the number).
#include "platform.h"

#include <libebook/libebook.h>

namespace securecall {

namespace {

constexpr guint32 kConnectWait = 5;   // seconds for an address book to open

class AddressBook final : public Contacts {
public:
    ~AddressBook() override
    {
        if (registry_)
            g_object_unref(registry_);
    }

    bool has(const std::string& number) override
    {
        GError* error = nullptr;
        if (!registry_)
            registry_ = e_source_registry_new_sync(nullptr, &error);
        if (!registry_) {
            g_warning("address book: %s", error->message);
            g_error_free(error);
            return false;
        }
        EBookQuery* q = e_book_query_field_test(E_CONTACT_TEL,
                                                E_BOOK_QUERY_EQUALS_NATIONAL_PHONE_NUMBER,
                                                number.c_str());
        gchar* sexp = e_book_query_to_string(q);
        e_book_query_unref(q);
        bool found = false;
        GList* sources = e_source_registry_list_enabled(registry_, E_SOURCE_EXTENSION_ADDRESS_BOOK);
        for (GList* l = sources; l && !found; l = l->next) {
            EClient* client = e_book_client_connect_sync(E_SOURCE(l->data), kConnectWait, nullptr,
                                                         &error);
            if (!client) {
                g_clear_error(&error);
                continue;
            }
            GSList* uids = nullptr;
            if (e_book_client_get_contacts_uids_sync(E_BOOK_CLIENT(client), sexp, &uids, nullptr,
                                                     nullptr))
                found = uids != nullptr;
            g_slist_free_full(uids, g_free);
            g_object_unref(client);
        }
        g_list_free_full(sources, g_object_unref);
        g_free(sexp);
        return found;
    }

private:
    ESourceRegistry* registry_ = nullptr;
};

} // namespace

std::unique_ptr<Contacts> make_contacts() { return std::make_unique<AddressBook>(); }

} // namespace securecall
