// SPDX-License-Identifier: MIT
// The service around the engine (docs/PLAN-E2E-ANRUFE.md, "Dienst"): it watches the mobile calls
// in ModemManager, receives offer SMS from oFono as the agent of port 16180 (ofono-sailfish 0004)
// and sends them with MessageManager.SendDataMessage, runs libjami through the platform, and
// offers org.pocketarch.SecureCall1 on the session bus to Calls, Contacts and Settings.
//
// Calls are named by their ModemManager object path, modems by their oFono path (ofono2mm gives
// it as the Device of a ModemManager modem). The settings of a SIM follow its IMSI, stored as a
// hash: a SIM moved to the other slot keeps them, another SIM in the slot starts with them off.
#pragma once

#include "engine.h"
#include "platform.h"
#include "store.h"

#include <gio/gio.h>

#include <map>
#include <memory>
#include <optional>
#include <set>
#include <string>

namespace securecall {

constexpr std::uint16_t kPort = 16180;

class Service final : public Ports, public JamiEvents {
public:
    // dir: data directory (identity, peers.db, settings.ini, libjami's account), made by main
    Service(GDBusConnection* system, GDBusConnection* session, const std::string& dir);
    ~Service() override;
    Service(const Service&) = delete;
    Service& operator=(const Service&) = delete;

    // False if this phone has no Jami identity (libjami could not make one): nothing to offer
    bool ready() const { return engine_.has_value(); }

    // For the test stand-ins of the platform: run the deadlines now
    void tick();

private:
    struct Modem {
        bool datagram = false;    // oFono offers the DatagramManager (0004) on it
        bool sim = false;         // ... and a SimManager
        bool asked_sim = false;
        std::string imsi_hash;
        bool registered = false;  // our agent is registered for kPort
        unsigned agent_id = 0;    // the agent object on the system bus
    };
    struct MobileCall {
        std::string modem;        // oFono path
        bool known = false;       // the engine has heard of it
        bool active = false;
        int state = 0;            // the latest state, before the call's properties came
    };

    // Ports
    Nonce random_nonce() override;
    sas::Key random_key() override;
    NumberKind kind(const std::string& number) override;
    bool is_contact(const std::string& number) override;
    bool send_offer(const std::string& modem, const std::string& number,
                    const std::array<std::uint8_t, kOfferSize>& sms) override;
    void jami_start() override;
    void jami_stop() override;
    void jami_call(const std::string& account, const std::string& device, const Nonce& nonce,
                   bool relay_only) override;
    void jami_accept(const std::string& jami_call) override;
    void jami_hangup(const std::string& jami_call) override;
    void jami_send(const std::string& account, const std::string& text) override;
    void mobile_answer(const std::string& call) override;
    void mobile_hangup(const std::string& call) override;
    void note(Note what, const std::string& call, const std::string& number) override;

    // JamiEvents
    void jami_connected(const std::string& jami_call, const std::string& account,
                        const std::string& device) override;
    void jami_incoming(const std::string& jami_call, const std::string& account,
                       const std::string& device, const Nonce& nonce) override;
    void jami_ended(const std::string& jami_call) override;
    void jami_message(const std::string& account, const std::string& text) override;

    bool load_identity(Identity& id);
    void load_settings();
    void save_settings();
    SimSetting sim_setting(const std::string& imsi_hash) const;
    void apply_sim(const std::string& modem);
    void after();

    // oFono
    static void ofono_appeared(GDBusConnection*, const gchar*, const gchar* owner, gpointer self);
    static void ofono_vanished(GDBusConnection*, const gchar*, gpointer self);
    static void on_ofono_signal(GDBusConnection*, const gchar* sender, const gchar* path,
                                const gchar* iface, const gchar* signal, GVariant* params,
                                gpointer self);
    void modem_added(const std::string& path, GVariant* props);
    void modem_interfaces(const std::string& path, GVariant* interfaces);
    void modem_removed(const std::string& path);
    void ask_sim(const std::string& path);
    void sim_identity(const std::string& path, const std::string& imsi);
    void update_listening();
    void register_agent(const std::string& path, Modem& m);
    void unregister_agent(const std::string& path, Modem& m);
    static void on_agent_call(GDBusConnection*, const gchar* sender, const gchar* path,
                              const gchar* iface, const gchar* method, GVariant* params,
                              GDBusMethodInvocation* inv, gpointer self);

    // ModemManager
    static void mm_appeared(GDBusConnection*, const gchar*, const gchar* owner, gpointer self);
    static void mm_vanished(GDBusConnection*, const gchar*, gpointer self);
    static void on_mm_signal(GDBusConnection*, const gchar* sender, const gchar* path,
                             const gchar* iface, const gchar* signal, GVariant* params,
                             gpointer self);
    void mm_object(const std::string& path, GVariant* interfaces);
    void call_added(const std::string& modem_path, const std::string& call);
    void call_properties(const std::string& call, GVariant* props);
    void call_state(const std::string& call, int state);
    void call_gone(const std::string& call);

    // org.pocketarch.SecureCall1
    static void name_lost(GDBusConnection*, const gchar*, gpointer self);
    static void on_method(GDBusConnection*, const gchar* sender, const gchar* path,
                          const gchar* iface, const gchar* method, GVariant* params,
                          GDBusMethodInvocation* inv, gpointer self);
    static GVariant* on_get(GDBusConnection*, const gchar* sender, const gchar* path,
                            const gchar* iface, const gchar* prop, GError** error, gpointer self);
    static gboolean on_set(GDBusConnection*, const gchar* sender, const gchar* path,
                           const gchar* iface, const gchar* prop, GVariant* value,
                           GError** error, gpointer self);
    std::string modem_of(const std::string& name) const;
    GVariant* peers() const;
    void add_key(const std::string& number, const std::string& key, bool verified,
                 std::int64_t now, GDBusMethodInvocation* inv);
    void emit_changed(const char* prop, GVariant* value);

    GDBusConnection* system_;
    GDBusConnection* session_;
    std::string dir_;
    Platform platform_;
    std::optional<Store> store_;
    std::optional<Engine> engine_;
    Identity identity_ {};
    std::string my_key_;

    GKeyFile* settings_ = nullptr;
    bool receive_off_ = false;
    bool hide_ip_ = true;
    bool listening_ = false;

    std::string ofono_owner_;
    std::map<std::string, Modem> modems_;              // oFono path → modem
    std::map<std::string, std::string> mm_modems_;     // ModemManager path → oFono path
    std::map<std::string, MobileCall> calls_;          // ModemManager call path → call
    std::map<std::string, Note> last_note_;            // call → the latest note about it

    std::set<guint> subscriptions_;
    guint ofono_watch_ = 0, mm_watch_ = 0, name_id_ = 0, object_id_ = 0, tick_id_ = 0;
    int ticks_ = 0;
    GDBusNodeInfo* api_ = nullptr;
    GDBusNodeInfo* agent_ = nullptr;
};

} // namespace securecall
