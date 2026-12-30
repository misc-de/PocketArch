// SPDX-License-Identifier: MIT
// The service around the engine (service.h).
#include "service.h"

#include <glib/gstdio.h>
#include <sys/random.h>

#include <cstring>
#include <fstream>
#include <string_view>
#include <vector>

namespace securecall {

namespace {

constexpr const char* kName = "org.pocketarch.SecureCall1";
constexpr const char* kPath = "/org/pocketarch/SecureCall1";
constexpr const char* kAgentPrefix = "/org/pocketarch/SecureCall1/agent";

constexpr const char* kOfono = "org.ofono";
constexpr const char* kDatagram = "org.pocketarch.ofono.DatagramManager";
constexpr const char* kSimManager = "org.ofono.SimManager";

constexpr const char* kMM = "org.freedesktop.ModemManager1";
constexpr const char* kMMPath = "/org/freedesktop/ModemManager1";
constexpr const char* kMMModem = "org.freedesktop.ModemManager1.Modem";
constexpr const char* kMMVoice = "org.freedesktop.ModemManager1.Modem.Voice";
constexpr const char* kMMCall = "org.freedesktop.ModemManager1.Call";
constexpr const char* kMMModemPrefix = "/org/freedesktop/ModemManager1/Modem/";

// ModemManager's MMCallState and MMCallDirection
constexpr int kRingingIn = 3, kActive = 4, kWaiting = 6, kTerminated = 7;
constexpr int kIncoming = 1, kOutgoing = 2;

const char* kApi = R"(<node>
  <interface name="org.pocketarch.SecureCall1">
    <method name="Answer"><arg name="call" type="o" direction="in"/></method>
    <method name="Encrypt">
      <arg name="call" type="o" direction="in"/><arg name="on" type="b" direction="in"/>
      <arg name="done" type="b" direction="out"/>
    </method>
    <method name="Hangup">
      <arg name="call" type="o" direction="in"/><arg name="done" type="b" direction="out"/>
    </method>
    <method name="GetCall">
      <arg name="call" type="o" direction="in"/>
      <arg name="kind" type="s" direction="out"/><arg name="note" type="s" direction="out"/>
    </method>
    <method name="AcceptKey">
      <arg name="call" type="o" direction="in"/><arg name="done" type="b" direction="out"/>
    </method>
    <method name="Compare">
      <arg name="call" type="o" direction="in"/><arg name="done" type="b" direction="out"/>
    </method>
    <method name="Confirm">
      <arg name="call" type="o" direction="in"/><arg name="match" type="b" direction="in"/>
      <arg name="done" type="b" direction="out"/>
    </method>
    <method name="GetSymbols">
      <arg name="call" type="o" direction="in"/><arg name="symbols" type="ay" direction="out"/>
    </method>
    <method name="AddKey">
      <arg name="number" type="s" direction="in"/><arg name="key" type="s" direction="in"/>
      <arg name="verified" type="b" direction="in"/>
    </method>
    <method name="GetSim">
      <arg name="modem" type="s" direction="in"/>
      <arg name="automatic" type="b" direction="out"/><arg name="contacts_only" type="b" direction="out"/>
    </method>
    <method name="SetSim">
      <arg name="modem" type="s" direction="in"/>
      <arg name="automatic" type="b" direction="in"/><arg name="contacts_only" type="b" direction="in"/>
    </method>
    <method name="GetPeers"><arg name="peers" type="aa{sv}" direction="out"/></method>
    <method name="Verify">
      <arg name="number" type="s" direction="in"/><arg name="done" type="b" direction="out"/>
    </method>
    <method name="Distrust">
      <arg name="number" type="s" direction="in"/><arg name="done" type="b" direction="out"/>
    </method>
    <method name="Forget">
      <arg name="number" type="s" direction="in"/><arg name="done" type="b" direction="out"/>
    </method>
    <signal name="Note"><arg name="what" type="s"/><arg name="call" type="o"/></signal>
    <property name="MyKey" type="s" access="read"/>
    <property name="Listening" type="b" access="read"/>
    <property name="ReceiveOff" type="b" access="readwrite"/>
    <property name="HideIp" type="b" access="readwrite"/>
  </interface>
</node>)";

const char* kAgent = R"(<node>
  <interface name="org.pocketarch.ofono.DatagramAgent">
    <method name="Receive">
      <arg name="data" type="ay" direction="in"/><arg name="info" type="a{sv}" direction="in"/>
    </method>
    <method name="Release"/>
  </interface>
</node>)";

// In the order of the enums (engine.h, store.h)
const char* const kNotes[] = {"offer-for-call", "trying", "connecting", "replaced", "unencrypted",
                              "not-possible", "failed", "key-changed", "key-offer", "ended",
                              "untrusted", "verified", "compare-request", "symbols", "mismatch",
                              "compare-failed"};
const char* const kTrust[] = {"unverified", "verified", "changed", "untrusted"};
const char* const kOrigin[] = {"call", "exchange", "stored"};

template<std::size_t N>
bool unhex(const std::string& s, std::array<std::uint8_t, N>& out)
{
    if (s.size() != 2 * N)
        return false;
    for (std::size_t i = 0; i < N; i++) {
        int hi = g_ascii_xdigit_value(s[2 * i]), lo = g_ascii_xdigit_value(s[2 * i + 1]);
        if (hi < 0 || lo < 0)
            return false;
        out[i] = std::uint8_t(hi << 4 | lo);
    }
    return true;
}

// The agent object of an oFono modem: /ril_0 → …/agent/ril_0
std::string agent_path(const std::string& modem)
{
    std::string p = kAgentPrefix;
    for (char ch : modem)
        p += g_ascii_isalnum(ch) || ch == '/' ? ch : '_';
    return p;
}

void log_error(GObject* source, GAsyncResult* res, gpointer what)
{
    GError* error = nullptr;
    GVariant* r = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), res, &error);
    if (r)
        g_variant_unref(r);
    else {
        g_warning("%s: %s", static_cast<const char*>(what), error->message);
        g_error_free(error);
    }
}

} // namespace

// ----- setting up -----

Service::Service(GDBusConnection* system, GDBusConnection* session, const std::string& dir)
    : system_(G_DBUS_CONNECTION(g_object_ref(system))),
      session_(G_DBUS_CONNECTION(g_object_ref(session))),
      dir_(dir)
{
    platform_ = make_platform(*this, dir_, session_);
    settings_ = g_key_file_new();
    load_settings();

    if (!load_identity(identity_)) {
        g_warning("no Jami identity: encrypted calls stay off");
        return;
    }
    my_key_ = "pocketarch-key:1/" + hex(identity_.account.data(), identity_.account.size()) + "/"
              + hex(identity_.device.data(), identity_.device.size());
    store_.emplace(dir_ + "/peers.db");
    engine_.emplace(*this, *store_, identity_);
    engine_->set_receive_off(receive_off_);
    engine_->set_hide_ip(hide_ip_);

    api_ = g_dbus_node_info_new_for_xml(kApi, nullptr);
    agent_ = g_dbus_node_info_new_for_xml(kAgent, nullptr);
    // Without functions for the properties GDBus checks a call to them (name, access, type) and
    // hands it to on_method, which can wait for the caller's name
    static const GDBusInterfaceVTable vtable = {on_method, nullptr, nullptr, {}};
    object_id_ = g_dbus_connection_register_object(session_, kPath, api_->interfaces[0], &vtable,
                                                   this, nullptr, nullptr);
    name_id_ = g_bus_own_name_on_connection(session_, kName, G_BUS_NAME_OWNER_FLAGS_NONE, nullptr,
                                            name_lost, this, nullptr);

    auto sub = [&](const char* sender, const char* iface, const char* signal, const char* path,
                   GDBusSignalCallback cb) {
        subscriptions_.insert(g_dbus_connection_signal_subscribe(
            system_, sender, iface, signal, path, nullptr, G_DBUS_SIGNAL_FLAGS_NONE, cb, this,
            nullptr));
    };
    sub(kOfono, "org.ofono.Manager", "ModemAdded", "/", on_ofono_signal);
    sub(kOfono, "org.ofono.Manager", "ModemRemoved", "/", on_ofono_signal);
    sub(kOfono, "org.ofono.Modem", "PropertyChanged", nullptr, on_ofono_signal);
    sub(kOfono, kSimManager, "PropertyChanged", nullptr, on_ofono_signal);
    sub(kMM, "org.freedesktop.DBus.ObjectManager", "InterfacesAdded", kMMPath, on_mm_signal);
    sub(kMM, "org.freedesktop.DBus.ObjectManager", "InterfacesRemoved", kMMPath, on_mm_signal);
    sub(kMM, kMMVoice, "CallAdded", nullptr, on_mm_signal);
    sub(kMM, kMMVoice, "CallDeleted", nullptr, on_mm_signal);
    sub(kMM, kMMCall, "StateChanged", nullptr, on_mm_signal);
    ofono_watch_ = g_bus_watch_name_on_connection(system_, kOfono, G_BUS_NAME_WATCHER_FLAGS_NONE,
                                                  ofono_appeared, ofono_vanished, this, nullptr);
    mm_watch_ = g_bus_watch_name_on_connection(system_, kMM, G_BUS_NAME_WATCHER_FLAGS_NONE,
                                               mm_appeared, mm_vanished, this, nullptr);
    tick_id_ = g_timeout_add_seconds(1, [](gpointer self) -> gboolean {
        static_cast<Service*>(self)->tick();
        return G_SOURCE_CONTINUE;
    }, this);
    listening_ = engine_->listening();
}

Service::~Service()
{
    if (tick_id_)
        g_source_remove(tick_id_);
    for (guint id : subscriptions_)
        g_dbus_connection_signal_unsubscribe(system_, id);
    if (ofono_watch_)
        g_bus_unwatch_name(ofono_watch_);
    if (mm_watch_)
        g_bus_unwatch_name(mm_watch_);
    for (auto& [path, m] : modems_)
        if (m.agent_id)
            g_dbus_connection_unregister_object(system_, m.agent_id);
    if (object_id_)
        g_dbus_connection_unregister_object(session_, object_id_);
    if (name_id_)
        g_bus_unown_name(name_id_);
    if (api_)
        g_dbus_node_info_unref(api_);
    if (agent_)
        g_dbus_node_info_unref(agent_);
    g_key_file_free(settings_);
    g_object_unref(system_);
    g_object_unref(session_);
}

bool Service::load_identity(Identity& id)
{
    // "ACCOUNT DEVICE": libjami needs not run to know them
    std::string path = dir_ + "/identity", account, device;
    std::ifstream in(path);
    if (in >> account >> device && unhex(account, id.account) && unhex(device, id.device))
        return true;
    if (!platform_.jami->create(account, device) || !unhex(account, id.account)
        || !unhex(device, id.device))
        return false;
    std::string text = account + " " + device + "\n";
    GError* error = nullptr;
    if (!g_file_set_contents_full(path.c_str(), text.c_str(), -1,
                                  G_FILE_SET_CONTENTS_CONSISTENT, 0600, &error)) {
        g_warning("%s: %s", path.c_str(), error->message);
        g_error_free(error);
    }
    return true;
}

void Service::load_settings()
{
    std::string path = dir_ + "/settings.ini";
    g_key_file_load_from_file(settings_, path.c_str(), G_KEY_FILE_NONE, nullptr);
    GError* error = nullptr;
    receive_off_ = g_key_file_get_boolean(settings_, "general", "receive-off", nullptr);
    bool hide = g_key_file_get_boolean(settings_, "general", "hide-ip", &error);
    hide_ip_ = error ? true : hide;
    g_clear_error(&error);
}

void Service::save_settings()
{
    g_key_file_set_boolean(settings_, "general", "receive-off", receive_off_);
    g_key_file_set_boolean(settings_, "general", "hide-ip", hide_ip_);
    std::string path = dir_ + "/settings.ini";
    GError* error = nullptr;
    if (!g_key_file_save_to_file(settings_, path.c_str(), &error)) {
        g_warning("%s: %s", path.c_str(), error->message);
        g_error_free(error);
    }
}

SimSetting Service::sim_setting(const std::string& imsi_hash) const
{
    SimSetting s;
    if (imsi_hash.empty())
        return s;
    std::string group = "sim " + imsi_hash;
    s.automatic = g_key_file_get_boolean(settings_, group.c_str(), "automatic", nullptr);
    s.contacts_only = g_key_file_get_boolean(settings_, group.c_str(), "contacts-only", nullptr);
    return s;
}

void Service::apply_sim(const std::string& modem)
{
    auto it = modems_.find(modem);
    engine_->set_sim(modem, sim_setting(it == modems_.end() ? "" : it->second.imsi_hash));
}

// After everything that may change whether offers are received: oFono gets the agent or not
void Service::after()
{
    update_listening();
    bool now = engine_->listening();
    if (now != listening_) {
        listening_ = now;
        emit_changed("Listening", g_variant_new_boolean(now));
    }
}

void Service::tick()
{
    engine_->tick(platform_.now());
    if (++ticks_ % 60 == 0)
        if (int n = engine_->refused())
            g_message("%d offer SMS refused in the last minute", n);
    after();
}

// ----- Ports -----

Nonce Service::random_nonce()
{
    Nonce n {};
    std::size_t got = 0;
    while (got < n.size()) {
        ssize_t r = getrandom(n.data() + got, n.size() - got, 0);
        if (r > 0)
            got += std::size_t(r);
    }
    return n;
}

sas::Key Service::random_key()
{
    sas::Key k {};
    std::size_t got = 0;
    while (got < k.size()) {
        ssize_t r = getrandom(k.data() + got, k.size() - got, 0);
        if (r > 0)
            got += std::size_t(r);
    }
    return k;
}

NumberKind Service::kind(const std::string& number) { return platform_.numbers->kind(number); }

void Service::ask_contact(const std::string& number)
{
    platform_.contacts->has(number, [this, number](bool yes) {
        engine_->contact(number, yes, platform_.now());
        after();
    });
}

bool Service::send_offer(const std::string& modem, const std::string& number,
                         const std::array<std::uint8_t, kOfferSize>& sms)
{
    if (ofono_owner_.empty() || !modems_.count(modem))
        return false;
    GVariant* data = g_variant_new_fixed_array(G_VARIANT_TYPE_BYTE, sms.data(), sms.size(), 1);
    g_dbus_connection_call(system_, kOfono, modem.c_str(), "org.ofono.MessageManager",
                           "SendDataMessage",
                           g_variant_new("(s@ayiiu)", number.c_str(), data, int(kPort), int(kPort), 0u),
                           nullptr, G_DBUS_CALL_FLAGS_NONE, 30000, nullptr, log_error,
                           const_cast<char*>("offer SMS"));
    return true;
}

void Service::jami_start() { platform_.jami->start(hide_ip_); }
void Service::jami_stop() { platform_.jami->stop(); }

void Service::jami_call(const std::string& account, const std::string& device, const Nonce& nonce,
                        bool relay_only)
{
    platform_.jami->call(account, device, nonce, relay_only);
}

void Service::jami_accept(const std::string& jami_call) { platform_.jami->accept(jami_call); }
void Service::jami_hangup(const std::string& jami_call) { platform_.jami->hangup(jami_call); }
void Service::jami_cancel(const Nonce& nonce) { platform_.jami->cancel(nonce); }

void Service::jami_send(const std::string& account, const std::string& text)
{
    platform_.jami->message(account, text);
}

void Service::mobile_answer(const std::string& call)
{
    g_dbus_connection_call(system_, kMM, call.c_str(), kMMCall, "Accept", nullptr, nullptr,
                           G_DBUS_CALL_FLAGS_NONE, -1, nullptr, log_error,
                           const_cast<char*>("answering the mobile call"));
}

void Service::mobile_hangup(const std::string& call)
{
    g_dbus_connection_call(system_, kMM, call.c_str(), kMMCall, "Hangup", nullptr, nullptr,
                           G_DBUS_CALL_FLAGS_NONE, -1, nullptr, log_error,
                           const_cast<char*>("hanging up the mobile call"));
}

// The number stays out of the signal: every program on the session bus may listen, and a call's
// number is for those that may see the call (ofono2mm 0022)
void Service::note(Note what, const std::string& call, const std::string&)
{
    // The latest note of each call, for Calls when it meets the call after the note (GetCall)
    if (what == Note::Ended)
        last_note_.erase(call);
    else if (!call.empty())
        last_note_[call] = what;
    g_dbus_connection_emit_signal(session_, nullptr, kPath, kName, "Note",
                                  g_variant_new("(so)", kNotes[int(what)],
                                                call.empty() ? "/" : call.c_str()),
                                  nullptr);
}

// ----- JamiEvents -----

void Service::jami_connected(const std::string& jami_call, const std::string& account,
                             const std::string& device)
{
    engine_->jami_connected(jami_call, account, device, platform_.now());
    after();
}

void Service::jami_incoming(const std::string& jami_call, const std::string& account,
                            const std::string& device, const Nonce& nonce)
{
    engine_->jami_incoming(jami_call, account, device, nonce, platform_.now());
    after();
}

void Service::jami_ended(const std::string& jami_call)
{
    engine_->jami_ended(jami_call, platform_.now());
    after();
}

void Service::jami_message(const std::string& account, const std::string& text)
{
    engine_->jami_message(account, text, platform_.now());
    after();
}

// ----- oFono -----

void Service::ofono_appeared(GDBusConnection*, const gchar*, const gchar* owner, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    s->ofono_owner_ = owner;
    g_dbus_connection_call(s->system_, kOfono, "/", "org.ofono.Manager", "GetModems", nullptr,
                           G_VARIANT_TYPE("(a(oa{sv}))"), G_DBUS_CALL_FLAGS_NONE, -1, nullptr,
                           [](GObject* src, GAsyncResult* res, gpointer self) {
        auto* s = static_cast<Service*>(self);
        GError* error = nullptr;
        GVariant* r = g_dbus_connection_call_finish(G_DBUS_CONNECTION(src), res, &error);
        if (!r) {
            g_warning("oFono modems: %s", error->message);
            g_error_free(error);
            return;
        }
        GVariantIter* it;
        const char* path;
        GVariant* props;
        g_variant_get(r, "(a(oa{sv}))", &it);
        while (g_variant_iter_next(it, "(&o@a{sv})", &path, &props)) {
            s->modem_added(path, props);
            g_variant_unref(props);
        }
        g_variant_iter_free(it);
        g_variant_unref(r);
        s->after();
    }, s);
}

void Service::ofono_vanished(GDBusConnection*, const gchar*, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    s->ofono_owner_.clear();
    for (auto& [path, m] : s->modems_)
        if (m.agent_id)
            g_dbus_connection_unregister_object(s->system_, m.agent_id);
    s->modems_.clear();
}

void Service::on_ofono_signal(GDBusConnection*, const gchar*, const gchar* path, const gchar* iface,
                              const gchar* signal, GVariant* params, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    if (!std::strcmp(signal, "ModemAdded") && g_variant_is_of_type(params, G_VARIANT_TYPE("(oa{sv})"))) {
        const char* modem;
        GVariant* props;
        g_variant_get(params, "(&o@a{sv})", &modem, &props);
        s->modem_added(modem, props);
        g_variant_unref(props);
    } else if (!std::strcmp(signal, "ModemRemoved") && g_variant_is_of_type(params, G_VARIANT_TYPE("(o)"))) {
        const char* modem;
        g_variant_get(params, "(&o)", &modem);
        s->modem_removed(modem);
    } else if (!std::strcmp(signal, "PropertyChanged") && g_variant_is_of_type(params, G_VARIANT_TYPE("(sv)"))) {
        const char* name;
        GVariant* value;
        g_variant_get(params, "(&sv)", &name, &value);
        if (!std::strcmp(iface, "org.ofono.Modem") && !std::strcmp(name, "Interfaces")
            && g_variant_is_of_type(value, G_VARIANT_TYPE("as")))
            s->modem_interfaces(path, value);
        else if (!std::strcmp(iface, kSimManager) && !std::strcmp(name, "SubscriberIdentity")
                 && g_variant_is_of_type(value, G_VARIANT_TYPE_STRING))
            s->sim_identity(path, g_variant_get_string(value, nullptr));
        else if (!std::strcmp(iface, kSimManager) && !std::strcmp(name, "Present")
                 && g_variant_is_of_type(value, G_VARIANT_TYPE_BOOLEAN) && !g_variant_get_boolean(value))
            s->sim_identity(path, "");
        g_variant_unref(value);
    }
    s->after();
}

void Service::modem_added(const std::string& path, GVariant* props)
{
    modems_[path];
    GVariant* interfaces = g_variant_lookup_value(props, "Interfaces", G_VARIANT_TYPE("as"));
    if (interfaces) {
        modem_interfaces(path, interfaces);
        g_variant_unref(interfaces);
    }
}

void Service::modem_interfaces(const std::string& path, GVariant* interfaces)
{
    auto& m = modems_[path];
    m.datagram = m.sim = false;
    GVariantIter it;
    const char* name;
    g_variant_iter_init(&it, interfaces);
    while (g_variant_iter_next(&it, "&s", &name)) {
        if (!std::strcmp(name, kDatagram))
            m.datagram = true;
        else if (!std::strcmp(name, kSimManager))
            m.sim = true;
    }
    // oFono drops an agent with the interface (the modem went offline)
    if (!m.datagram)
        m.registered = false;
    if (m.sim && !m.asked_sim)
        ask_sim(path);
    if (!m.sim && !m.imsi_hash.empty())
        sim_identity(path, "");
}

void Service::modem_removed(const std::string& path)
{
    auto it = modems_.find(path);
    if (it == modems_.end())
        return;
    if (it->second.agent_id)
        g_dbus_connection_unregister_object(system_, it->second.agent_id);
    modems_.erase(it);
    engine_->set_sim(path, {});
}

void Service::ask_sim(const std::string& path)
{
    modems_[path].asked_sim = true;
    struct Ask {
        Service* self;
        std::string path;
    };
    g_dbus_connection_call(system_, kOfono, path.c_str(), kSimManager, "GetProperties", nullptr,
                           G_VARIANT_TYPE("(a{sv})"), G_DBUS_CALL_FLAGS_NONE, -1, nullptr,
                           [](GObject* src, GAsyncResult* res, gpointer data) {
        std::unique_ptr<Ask> ask(static_cast<Ask*>(data));
        GError* error = nullptr;
        GVariant* r = g_dbus_connection_call_finish(G_DBUS_CONNECTION(src), res, &error);
        auto m = ask->self->modems_.find(ask->path);
        if (!r) {
            g_warning("SIM of %s: %s", ask->path.c_str(), error->message);
            g_error_free(error);
            if (m != ask->self->modems_.end())
                m->second.asked_sim = false;
            return;
        }
        const char* imsi = nullptr;
        GVariant* props = g_variant_get_child_value(r, 0);
        if (m != ask->self->modems_.end() && g_variant_lookup(props, "SubscriberIdentity", "&s", &imsi))
            ask->self->sim_identity(ask->path, imsi);
        g_variant_unref(props);
        g_variant_unref(r);
        ask->self->after();
    }, new Ask {this, path});
}

void Service::sim_identity(const std::string& path, const std::string& imsi)
{
    auto it = modems_.find(path);
    if (it == modems_.end())
        return;
    std::string hash;
    if (!imsi.empty()) {
        gchar* h = g_compute_checksum_for_string(G_CHECKSUM_SHA256, imsi.c_str(), -1);
        hash = h;
        g_free(h);
    }
    it->second.imsi_hash = hash;
    apply_sim(path);
}

void Service::update_listening()
{
    bool want = engine_->listening() && !ofono_owner_.empty();
    for (auto& [path, m] : modems_) {
        if (want && m.datagram && !m.registered)
            register_agent(path, m);
        else if (!want && m.registered)
            unregister_agent(path, m);
    }
}

void Service::register_agent(const std::string& path, Modem& m)
{
    std::string agent = agent_path(path);
    if (!m.agent_id) {
        static const GDBusInterfaceVTable vtable = {on_agent_call, nullptr, nullptr, {}};
        m.agent_id = g_dbus_connection_register_object(system_, agent.c_str(),
                                                       agent_->interfaces[0], &vtable, this,
                                                       nullptr, nullptr);
    }
    m.registered = true;
    struct Ask {
        Service* self;
        std::string path;
    };
    g_dbus_connection_call(system_, kOfono, path.c_str(), kDatagram, "RegisterAgent",
                           g_variant_new("(oq)", agent.c_str(), kPort), nullptr,
                           G_DBUS_CALL_FLAGS_NONE, -1, nullptr,
                           [](GObject* src, GAsyncResult* res, gpointer data) {
        std::unique_ptr<Ask> ask(static_cast<Ask*>(data));
        GError* error = nullptr;
        GVariant* r = g_dbus_connection_call_finish(G_DBUS_CONNECTION(src), res, &error);
        if (r) {
            g_variant_unref(r);
            return;
        }
        // Another agent on the port, or not allowed (oFono 0005 wants the label): try again with
        // the next change, not in a loop
        g_warning("port %u on %s: %s", kPort, ask->path.c_str(), error->message);
        g_error_free(error);
    }, new Ask {this, path});
}

void Service::unregister_agent(const std::string& path, Modem& m)
{
    m.registered = false;
    g_dbus_connection_call(system_, kOfono, path.c_str(), kDatagram, "UnregisterAgent",
                           g_variant_new("(oq)", agent_path(path).c_str(), kPort), nullptr,
                           G_DBUS_CALL_FLAGS_NONE, -1, nullptr, log_error,
                           const_cast<char*>("unregistering the agent"));
}

void Service::on_agent_call(GDBusConnection*, const gchar* sender, const gchar* path,
                            const gchar*, const gchar* method, GVariant* params,
                            GDBusMethodInvocation* inv, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    // Only oFono hands over SMS; the bus allows only root to call agents (pocketarch-datagram.conf)
    if (s->ofono_owner_.empty() || s->ofono_owner_ != sender) {
        g_dbus_method_invocation_return_dbus_error(inv, "org.freedesktop.DBus.Error.AccessDenied",
                                                   "only oFono");
        return;
    }
    if (!std::strcmp(method, "Release")) {
        for (auto& [modem, m] : s->modems_)
            if (agent_path(modem) == path)
                m.registered = false;
        g_dbus_method_invocation_return_value(inv, nullptr);
        return;
    }
    GVariant* data = g_variant_get_child_value(params, 0);
    GVariant* info = g_variant_get_child_value(params, 1);
    gsize len = 0;
    auto* bytes = static_cast<const std::uint8_t*>(g_variant_get_fixed_array(data, &len, 1));
    const char* sender_number = nullptr;
    if (g_variant_lookup(info, "Sender", "&s", &sender_number) && *sender_number)
        s->engine_->sms(s->platform_.numbers->normalize(sender_number), bytes, len,
                        s->platform_.now());
    g_variant_unref(info);
    g_variant_unref(data);
    g_dbus_method_invocation_return_value(inv, nullptr);
    s->after();
}

// ----- ModemManager -----

void Service::mm_appeared(GDBusConnection*, const gchar*, const gchar*, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    g_dbus_connection_call(s->system_, kMM, kMMPath, "org.freedesktop.DBus.ObjectManager",
                           "GetManagedObjects", nullptr, G_VARIANT_TYPE("(a{oa{sa{sv}}})"),
                           G_DBUS_CALL_FLAGS_NONE, -1, nullptr,
                           [](GObject* src, GAsyncResult* res, gpointer self) {
        auto* s = static_cast<Service*>(self);
        GError* error = nullptr;
        GVariant* r = g_dbus_connection_call_finish(G_DBUS_CONNECTION(src), res, &error);
        if (!r) {
            g_warning("ModemManager modems: %s", error->message);
            g_error_free(error);
            return;
        }
        GVariantIter* it;
        const char* path;
        GVariant* interfaces;
        g_variant_get(r, "(a{oa{sa{sv}}})", &it);
        while (g_variant_iter_next(it, "{&o@a{sa{sv}}}", &path, &interfaces)) {
            s->mm_object(path, interfaces);
            g_variant_unref(interfaces);
        }
        g_variant_iter_free(it);
        g_variant_unref(r);
    }, s);
}

void Service::mm_vanished(GDBusConnection*, const gchar*, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    s->mm_modems_.clear();
    // Calls of a ModemManager that went away end with it
    std::vector<std::string> gone;
    for (auto& [call, c] : s->calls_)
        gone.push_back(call);
    for (auto& call : gone)
        s->call_gone(call);
    s->after();
}

void Service::mm_object(const std::string& path, GVariant* interfaces)
{
    GVariant* modem = g_variant_lookup_value(interfaces, kMMModem, G_VARIANT_TYPE("a{sv}"));
    if (!modem)
        return;
    const char* device = nullptr;
    if (g_variant_lookup(modem, "Device", "&s", &device) && *device)
        mm_modems_[path] = device;
    g_variant_unref(modem);
}

void Service::on_mm_signal(GDBusConnection*, const gchar*, const gchar* path, const gchar*,
                           const gchar* signal, GVariant* params, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    if (!std::strcmp(signal, "InterfacesAdded") && g_variant_is_of_type(params, G_VARIANT_TYPE("(oa{sa{sv}})"))) {
        const char* object;
        GVariant* interfaces;
        g_variant_get(params, "(&o@a{sa{sv}})", &object, &interfaces);
        s->mm_object(object, interfaces);
        g_variant_unref(interfaces);
    } else if (!std::strcmp(signal, "InterfacesRemoved") && g_variant_is_of_type(params, G_VARIANT_TYPE("(oas)"))) {
        const char* object;
        GVariantIter* it;
        const char* name;
        g_variant_get(params, "(&oas)", &object, &it);
        while (g_variant_iter_next(it, "&s", &name))
            if (!std::strcmp(name, kMMModem))
                s->mm_modems_.erase(object);
        g_variant_iter_free(it);
    } else if (!std::strcmp(signal, "CallAdded") && g_variant_is_of_type(params, G_VARIANT_TYPE("(o)"))) {
        const char* call;
        g_variant_get(params, "(&o)", &call);
        s->call_added(path, call);
    } else if (!std::strcmp(signal, "CallDeleted") && g_variant_is_of_type(params, G_VARIANT_TYPE("(o)"))) {
        const char* call;
        g_variant_get(params, "(&o)", &call);
        s->call_gone(call);
    } else if (!std::strcmp(signal, "StateChanged") && g_variant_is_of_type(params, G_VARIANT_TYPE("(iiu)"))) {
        gint32 old_state, new_state;
        guint32 reason;
        g_variant_get(params, "(iiu)", &old_state, &new_state, &reason);
        s->call_state(path, new_state);
    }
    s->after();
}

void Service::call_added(const std::string& modem_path, const std::string& call)
{
    auto modem = mm_modems_.find(modem_path);
    if (modem == mm_modems_.end() || calls_.count(call))
        return;
    calls_[call].modem = modem->second;
    struct Ask {
        Service* self;
        std::string call;
    };
    // The number needs Voice (ofono2mm 0022), which a program of the active session has
    g_dbus_connection_call(system_, kMM, call.c_str(), "org.freedesktop.DBus.Properties", "GetAll",
                           g_variant_new("(s)", kMMCall), G_VARIANT_TYPE("(a{sv})"),
                           G_DBUS_CALL_FLAGS_NONE, -1, nullptr,
                           [](GObject* src, GAsyncResult* res, gpointer data) {
        std::unique_ptr<Ask> ask(static_cast<Ask*>(data));
        GError* error = nullptr;
        GVariant* r = g_dbus_connection_call_finish(G_DBUS_CONNECTION(src), res, &error);
        if (!r) {
            g_warning("call %s: %s", ask->call.c_str(), error->message);
            g_error_free(error);
            ask->self->calls_.erase(ask->call);
            return;
        }
        GVariant* props = g_variant_get_child_value(r, 0);
        ask->self->call_properties(ask->call, props);
        g_variant_unref(props);
        g_variant_unref(r);
        ask->self->after();
    }, new Ask {this, call});
}

void Service::call_properties(const std::string& call, GVariant* props)
{
    auto it = calls_.find(call);
    if (it == calls_.end())
        return;  // deleted while its properties were on the way
    auto& c = it->second;
    const char* number = "";
    gint32 direction = 0, state = 0;
    g_variant_lookup(props, "Number", "&s", &number);
    g_variant_lookup(props, "Direction", "i", &direction);
    g_variant_lookup(props, "State", "i", &state);
    // A change that came before the properties is newer than them
    if (c.state)
        state = c.state;
    std::int64_t now = platform_.now();
    std::string normalized = platform_.numbers->normalize(number);
    if (state == kTerminated || !*number) {
        calls_.erase(it);
        return;
    }
    if (direction == kIncoming && (state == kRingingIn || state == kWaiting || state == kActive))
        engine_->ringing(call, normalized, c.modem, now);
    else if (direction == kOutgoing)
        engine_->dialing(call, normalized, c.modem, now);
    else {
        calls_.erase(it);
        return;
    }
    c.known = true;
    if (state == kActive) {
        c.active = true;
        engine_->active(call, now);
    }
}

void Service::call_state(const std::string& call, int state)
{
    auto it = calls_.find(call);
    if (it == calls_.end())
        return;
    auto& c = it->second;
    if (!c.known) {
        c.state = state;
        return;
    }
    if (state == kActive && !c.active) {
        c.active = true;
        engine_->active(call, platform_.now());
    } else if (state == kTerminated) {
        call_gone(call);
    }
}

void Service::call_gone(const std::string& call)
{
    auto it = calls_.find(call);
    if (it == calls_.end())
        return;
    bool known = it->second.known;
    calls_.erase(it);
    if (known)
        engine_->ended(call, platform_.now());
    if (!engine_->kind_of(call))
        last_note_.erase(call);
}

// ----- org.pocketarch.SecureCall1 -----

void Service::name_lost(GDBusConnection*, const gchar* name, gpointer)
{
    g_warning("lost %s on the session bus", name);
    exit(1);
}

// A modem by its oFono path, or by its ModemManager path (what Settings knows)
std::string Service::modem_of(const std::string& name) const
{
    if (g_str_has_prefix(name.c_str(), kMMModemPrefix)) {
        auto it = mm_modems_.find(name);
        return it == mm_modems_.end() ? "" : it->second;
    }
    return name;
}

GVariant* Service::peers() const
{
    GVariantBuilder b;
    g_variant_builder_init(&b, G_VARIANT_TYPE("aa{sv}"));
    for (const auto& p : store_->all()) {
        GVariantBuilder d;
        g_variant_builder_init(&d, G_VARIANT_TYPE("a{sv}"));
        g_variant_builder_add(&d, "{sv}", "number", g_variant_new_string(p.number.c_str()));
        g_variant_builder_add(&d, "{sv}", "account", g_variant_new_string(p.account.c_str()));
        g_variant_builder_add(&d, "{sv}", "device", g_variant_new_string(p.device.c_str()));
        g_variant_builder_add(&d, "{sv}", "previous-account",
                              g_variant_new_string(p.previous_account.c_str()));
        g_variant_builder_add(&d, "{sv}", "origin", g_variant_new_string(kOrigin[int(p.origin)]));
        g_variant_builder_add(&d, "{sv}", "trust", g_variant_new_string(kTrust[int(p.trust)]));
        g_variant_builder_add(&d, "{sv}", "verified-at", g_variant_new_int64(p.verified_at));
        g_variant_builder_add(&d, "{sv}", "first-seen", g_variant_new_int64(p.first_seen));
        g_variant_builder_add(&d, "{sv}", "last-seen", g_variant_new_int64(p.last_seen));
        g_variant_builder_add_value(&b, g_variant_builder_end(&d));
    }
    return g_variant_builder_end(&b);
}

namespace {

// What Calls uses; everything else, the properties too, is for Settings: the known phones and their
// numbers, this phone's key, and the switches
constexpr const char* kPhoneMethods[] = {"Answer",  "Encrypt",   "Hangup",  "GetCall",
                                         "Compare", "AcceptKey", "Confirm", "GetSymbols"};

Caller whose(const char* method)
{
    for (const char* m : kPhoneMethods)
        if (!std::strcmp(method, m))
            return Caller::Phone;
    return Caller::Settings;
}

bool may(Caller who, bool ours, const char* method)
{
    if (who == Caller::PhoneByFile)
        return ours && !std::strcmp(method, "Hangup");
    return who == (ours ? whose(method) : Caller::Settings);
}

} // namespace

void Service::on_method(GDBusConnection*, const gchar* sender, const gchar*, const gchar* iface,
                        const gchar*, GVariant*, GDBusMethodInvocation* inv, gpointer self)
{
    auto* s = static_cast<Service*>(self);
    bool ours = !std::strcmp(iface, kName);
    // inv stays until it is answered
    s->platform_.callers->ask(sender, [s, ours, inv](Caller who) {
        const char* name = g_dbus_method_invocation_get_method_name(inv);
        GVariant* params = g_dbus_method_invocation_get_parameters(inv);
        if (!may(who, ours, name)) {
            g_warning("%s refused to %s", name, g_dbus_method_invocation_get_sender(inv));
            g_dbus_method_invocation_return_dbus_error(
                inv, "org.pocketarch.SecureCall1.Error.NotAllowed",
                "for GNOME Calls or GNOME Settings only");
            return;
        }
        if (ours)
            s->method(name, params, inv);
        else
            s->property(name, params, inv);
        s->after();
    });
}

void Service::method(const char* method, GVariant* params, GDBusMethodInvocation* inv)
{
    std::int64_t now = platform_.now();
    const char* str;
    gboolean on, contacts_only;

    if (!std::strcmp(method, "Answer")) {
        g_variant_get(params, "(&o)", &str);
        engine_->answer(str, now);
        g_dbus_method_invocation_return_value(inv, nullptr);
    } else if (!std::strcmp(method, "Encrypt")) {
        g_variant_get(params, "(&ob)", &str, &on);
        bool done = engine_->encrypt(str, on, now);
        g_dbus_method_invocation_return_value(inv, g_variant_new("(b)", done));
    } else if (!std::strcmp(method, "Hangup")) {
        g_variant_get(params, "(&o)", &str);
        bool done = engine_->hangup(str);
        g_dbus_method_invocation_return_value(inv, g_variant_new("(b)", done));
    } else if (!std::strcmp(method, "GetCall")) {
        g_variant_get(params, "(&o)", &str);
        auto kind = engine_->kind_of(str);
        auto note = last_note_.find(str);
        g_dbus_method_invocation_return_value(
            inv, g_variant_new("(ss)", !kind ? "none" : *kind == NumberKind::Mobile ? "mobile" : "other",
                               note == last_note_.end() ? "" : kNotes[int(note->second)]));
    } else if (!std::strcmp(method, "GetSim") || !std::strcmp(method, "SetSim")) {
        bool set = !std::strcmp(method, "SetSim");
        if (set)
            g_variant_get(params, "(&sbb)", &str, &on, &contacts_only);
        else
            g_variant_get(params, "(&s)", &str);
        std::string modem = modem_of(str);
        auto it = modems_.find(modem);
        if (it == modems_.end() || it->second.imsi_hash.empty()) {
            g_dbus_method_invocation_return_dbus_error(inv, "org.pocketarch.SecureCall1.Error.NoSim",
                                                       "no SIM in this modem");
            return;
        }
        std::string group = "sim " + it->second.imsi_hash;
        if (set) {
            g_key_file_set_boolean(settings_, group.c_str(), "automatic", on);
            g_key_file_set_boolean(settings_, group.c_str(), "contacts-only", contacts_only);
            save_settings();
            apply_sim(modem);
            g_dbus_method_invocation_return_value(inv, nullptr);
        } else {
            SimSetting sim = sim_setting(it->second.imsi_hash);
            g_dbus_method_invocation_return_value(inv, g_variant_new("(bb)", sim.automatic,
                                                                     sim.contacts_only));
        }
    } else if (!std::strcmp(method, "AcceptKey") || !std::strcmp(method, "Compare")) {
        g_variant_get(params, "(&o)", &str);
        bool done = !std::strcmp(method, "AcceptKey") ? engine_->accept_key(str, now)
                                                      : engine_->compare(str, now);
        g_dbus_method_invocation_return_value(inv, g_variant_new("(b)", done));
    } else if (!std::strcmp(method, "Confirm")) {
        g_variant_get(params, "(&ob)", &str, &on);
        bool done = engine_->confirm(str, on, now);
        g_dbus_method_invocation_return_value(inv, g_variant_new("(b)", done));
    } else if (!std::strcmp(method, "GetSymbols")) {
        g_variant_get(params, "(&o)", &str);
        auto symbols = engine_->symbols(str);
        GVariant* list = g_variant_new_fixed_array(G_VARIANT_TYPE_BYTE,
                                                   symbols ? symbols->data() : nullptr,
                                                   symbols ? symbols->size() : 0, 1);
        g_dbus_method_invocation_return_value(inv, g_variant_new_tuple(&list, 1));
    } else if (!std::strcmp(method, "AddKey")) {
        const char* key;
        g_variant_get(params, "(&s&sb)", &str, &key, &on);
        add_key(str, key, on, now, inv);
    } else if (!std::strcmp(method, "GetPeers")) {
        GVariant* list = peers();
        g_dbus_method_invocation_return_value(inv, g_variant_new_tuple(&list, 1));
    } else {
        g_variant_get(params, "(&s)", &str);
        std::string number = platform_.numbers->normalize(str);
        bool done = !std::strcmp(method, "Verify")     ? store_->verify(number, now)
                    : !std::strcmp(method, "Distrust") ? store_->distrust(number)
                                                       : store_->remove(number);
        g_dbus_method_invocation_return_value(inv, g_variant_new("(b)", done));
    }
}

// A key the person adds by hand: the text of the other phone's QR code, as MyKey shows it
void Service::add_key(const std::string& given, const std::string& key, bool verified,
                      std::int64_t now, GDBusMethodInvocation* inv)
{
    constexpr std::string_view prefix = "pocketarch-key:1/";
    std::array<std::uint8_t, 20> account {};
    std::array<std::uint8_t, 32> device {};
    bool parsed = key.size() == prefix.size() + 2 * account.size() + 1 + 2 * device.size()
                  && key.compare(0, prefix.size(), prefix) == 0
                  && key[prefix.size() + 2 * account.size()] == '/'
                  && unhex(key.substr(prefix.size(), 2 * account.size()), account)
                  && unhex(key.substr(prefix.size() + 2 * account.size() + 1), device);
    if (!parsed) {
        g_dbus_method_invocation_return_dbus_error(inv, "org.pocketarch.SecureCall1.Error.BadKey",
                                                   "not the key of a PocketArch phone");
        return;
    }
    if (account == identity_.account) {
        g_dbus_method_invocation_return_dbus_error(inv, "org.pocketarch.SecureCall1.Error.OwnKey",
                                                   "the key of this phone");
        return;
    }
    std::string number = platform_.numbers->normalize(given);
    if (platform_.numbers->kind(number) != NumberKind::Mobile) {
        g_dbus_method_invocation_return_dbus_error(inv,
                                                   "org.pocketarch.SecureCall1.Error.NotMobile",
                                                   "not a mobile number");
        return;
    }
    // In lower case, as the engine compares what libjami reports
    store_->put(number, hex(account.data(), account.size()), hex(device.data(), device.size()),
                verified, now);
    g_dbus_method_invocation_return_value(inv, nullptr);
}

// org.freedesktop.DBus.Properties: GDBus has checked that the property exists, may be read or set
// and has that type
void Service::property(const char* method, GVariant* params, GDBusMethodInvocation* inv)
{
    if (!std::strcmp(method, "GetAll")) {
        GVariantBuilder b;
        g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
        for (const char* prop : {"MyKey", "Listening", "ReceiveOff", "HideIp"})
            g_variant_builder_add(&b, "{sv}", prop, get(prop));
        g_dbus_method_invocation_return_value(inv, g_variant_new("(a{sv})", &b));
        return;
    }
    const char* prop;
    g_variant_get_child(params, 1, "&s", &prop);
    if (!std::strcmp(method, "Get")) {
        g_dbus_method_invocation_return_value(inv, g_variant_new("(v)", get(prop)));
        return;
    }
    GVariant* value;
    g_variant_get_child(params, 2, "v", &value);
    set(prop, g_variant_get_boolean(value));
    g_variant_unref(value);
    g_dbus_method_invocation_return_value(inv, nullptr);
}

GVariant* Service::get(const std::string& prop) const
{
    if (prop == "MyKey")
        return g_variant_new_string(my_key_.c_str());
    if (prop == "Listening")
        return g_variant_new_boolean(engine_->listening());
    return g_variant_new_boolean(prop == "ReceiveOff" ? receive_off_ : hide_ip_);
}

void Service::set(const std::string& prop, bool value)
{
    if (prop == "ReceiveOff") {
        receive_off_ = value;
        engine_->set_receive_off(value);
    } else {
        hide_ip_ = value;
        engine_->set_hide_ip(value);
    }
    save_settings();
    emit_changed(prop.c_str(), g_variant_new_boolean(value));
}

void Service::emit_changed(const char* prop, GVariant* value)
{
    GVariantBuilder b;
    g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
    g_variant_builder_add(&b, "{sv}", prop, value);
    g_dbus_connection_emit_signal(session_, nullptr, kPath, "org.freedesktop.DBus.Properties",
                                  "PropertiesChanged",
                                  g_variant_new("(sa{sv}as)", kName, &b, nullptr), nullptr);
}

} // namespace securecall
