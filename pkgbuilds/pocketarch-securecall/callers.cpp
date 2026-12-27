// SPDX-License-Identifier: MIT
// Who calls the service, from the bus daemon (callers.h).
#include "callers.h"

#include <cstring>

#ifndef SETTINGS_PROGRAM
#define SETTINGS_PROGRAM "/usr/bin/gnome-control-center"
#endif

#ifndef PHONE_PROGRAM
#define PHONE_PROGRAM "/usr/bin/gnome-calls"
#endif

namespace securecall {

namespace {

constexpr int kBusWait = 2000; // milliseconds for the bus daemon's answer

std::string label_of(GVariant* credentials)
{
    GVariant* bytes = g_variant_lookup_value(credentials, "LinuxSecurityLabel",
                                             G_VARIANT_TYPE_BYTESTRING);
    if (!bytes)
        return "";
    // With a NUL at its end, or without
    gsize len = 0;
    auto* text = static_cast<const char*>(g_variant_get_fixed_array(bytes, &len, 1));
    std::string label(text ? text : "", text ? strnlen(text, len) : 0);
    g_variant_unref(bytes);
    return label;
}

std::string program_of(GVariant* credentials)
{
    guint32 pid = 0;
    if (!g_variant_lookup(credentials, "ProcessID", "u", &pid) || pid == 0)
        return "";
    gchar* target = g_file_read_link(("/proc/" + std::to_string(pid) + "/exe").c_str(), nullptr);
    std::string program = target ? target : "";
    g_free(target);
    return program;
}

class BusCallers final : public Callers {
public:
    explicit BusCallers(GDBusConnection* session)
        : session_(G_DBUS_CONNECTION(g_object_ref(session)))
    {
    }
    ~BusCallers() override { g_object_unref(session_); }

    void ask(const std::string& sender, std::function<void(Caller)> done) override
    {
        g_dbus_connection_call(session_, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                               "org.freedesktop.DBus", "GetConnectionCredentials",
                               g_variant_new("(s)", sender.c_str()), G_VARIANT_TYPE("(a{sv})"),
                               G_DBUS_CALL_FLAGS_NONE, kBusWait, nullptr,
                               [](GObject* src, GAsyncResult* res, gpointer data) {
            std::unique_ptr<std::function<void(Caller)>> done(
                static_cast<std::function<void(Caller)>*>(data));
            GVariant* r = g_dbus_connection_call_finish(G_DBUS_CONNECTION(src), res, nullptr);
            Caller who = Caller::Other;
            if (r) {
                GVariant* credentials = g_variant_get_child_value(r, 0);
                who = caller_of(label_of(credentials), program_of(credentials));
                g_variant_unref(credentials);
                g_variant_unref(r);
            }
            (*done)(who);
        }, new std::function<void(Caller)>(std::move(done)));
    }

private:
    GDBusConnection* session_;
};

} // namespace

Caller caller_of(const std::string& label, const std::string& program)
{
    if (label == "plinius.calls (enforce)")
        return Caller::Phone;
    // " (deleted)": an update replaced the file while the program runs
    if (program == PHONE_PROGRAM || program == PHONE_PROGRAM " (deleted)")
        return Caller::PhoneByFile;
    if (program == SETTINGS_PROGRAM || program == SETTINGS_PROGRAM " (deleted)")
        return Caller::Settings;
    return Caller::Other;
}

std::unique_ptr<Callers> make_callers(GDBusConnection* session)
{
    return std::make_unique<BusCallers>(session);
}

} // namespace securecall
