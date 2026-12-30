// SPDX-License-Identifier: MIT
// pocketarch-securecall-jami: libjami for the service, in a process of its own. The service starts
// it for a call and closes its input after (docs/PLAN-E2E-ANRUFE.md, "libjami nur bei Bedarf");
// libjami cannot be started again in the same process once it was stopped, and a crash of
// libjami ends this process, not the service. Measured with docs/e2e-probe/jami-probe.cpp,
// libjami 17.
//
//   pocketarch-securecall-jami DIR create   make the account if there is none, print
//                                           "identity ACCOUNT DEVICE", end
//   pocketarch-securecall-jami DIR          run; one command per line on stdin:
//       start hidden|open
//       call ACCOUNT DEVICE NONCE relay|direct     send the nonce, then call that account
//       accept ID          hangup ID
//       cancel NONCE       give up the call placed with it, unless it stands already
//       message ACCOUNT TEXT  a message for comparing symbols (kSasMime) to that account
//     and one event per line on stdout:
//       connected ID ACCOUNT DEVICE      a call of ours has TLS with that device
//       incoming ID ACCOUNT DEVICE NONCE a call came, with the nonce its caller sent just before
//       ended ID
//       message ACCOUNT TEXT             such a message came (letters, digits, spaces only)
//   End of stdin: libjami stops, the process ends.
//
// libjami cannot carry data of ours in a call, so the side that calls sends the offer's nonce as
// an account message (kMime) just before; the called side holds a Jami call until that message
// is there (at most kNonceWait). Messages and calls both arrive over TLS with the sender's
// account: the nonce is bound to it. Which device of the account is on the other end, libjami
// tells only in its list of connections (dhtnet: "peer" is the account, "device" the device,
// status 0 connected). libjami reports from threads of its own; everything goes through the
// main loop first.
#include <jami/callmanager_interface.h>
#include <jami/configurationmanager_interface.h>
#include <jami/jami.h>

#include <glib.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

namespace {

using Nonce = std::array<std::uint8_t, 16>;

constexpr const char* kMime = "application/x-pocketarch-offer";
constexpr const char* kSasMime = "application/x-pocketarch-sas";
constexpr std::size_t kSasMax = 200;       // longest message for comparing symbols
constexpr guint kNonceWait = 3;            // seconds a Jami call waits for its nonce
constexpr std::int64_t kNonceKeep = 30;    // seconds a nonce waits for its call
constexpr int kCreateWait = 60;            // seconds for a new account's keys

GMainLoop* loop;
bool running = false;
std::string account_id;                       // libjami's id of our account
std::map<std::string, std::pair<Nonce, std::int64_t>> nonces; // their account → nonce, when
std::map<std::string, std::string> waiting;   // incoming Jami call → their account
struct Outgoing {
    std::string account;
    std::string device;
    std::string nonce;
    bool connected = false;
};
std::map<std::string, Outgoing> outgoing;     // our Jami call → whom we called

// The service's lines go to a stream of their own: pjlib, inside libjami, prints to standard
// output ("pjlib ... initialized"), which goes to standard error instead
FILE* proto = stdout;

void say(const std::string& line)
{
    std::fprintf(proto, "%s\n", line.c_str());
    std::fflush(proto);
}

void post(std::function<void()> f)
{
    g_idle_add_full(
        G_PRIORITY_DEFAULT,
        [](gpointer data) -> gboolean {
            (*static_cast<std::function<void()>*>(data))();
            return G_SOURCE_REMOVE;
        },
        new std::function<void()>(std::move(f)),
        [](gpointer data) { delete static_cast<std::function<void()>*>(data); });
}

std::int64_t now() { return g_get_real_time() / G_USEC_PER_SEC; }

std::string hex(const Nonce& n)
{
    std::string out;
    char b[3];
    for (auto byte : n) {
        std::snprintf(b, sizeof b, "%02x", byte);
        out += b;
    }
    return out;
}

bool parse_nonce(const std::string& s, Nonce& out)
{
    if (s.size() != 2 * out.size())
        return false;
    for (std::size_t i = 0; i < out.size(); i++) {
        int hi = g_ascii_xdigit_value(s[2 * i]), lo = g_ascii_xdigit_value(s[2 * i + 1]);
        if (hi < 0 || lo < 0)
            return false;
        out[i] = std::uint8_t(hi << 4 | lo);
    }
    return true;
}

// "jami:abc…@ring.dht" → "abc…"
std::string account_of(std::string uri)
{
    for (const char* scheme : {"jami:", "ring:"})
        if (uri.rfind(scheme, 0) == 0)
            uri.erase(0, std::char_traits<char>::length(scheme));
    if (auto at = uri.find('@'); at != std::string::npos)
        uri.erase(at);
    return uri;
}

std::string device_of(const std::string& account, const std::string& prefer)
{
    std::set<std::string> devices;
    for (auto& c : libjami::getConnectionList(account_id, ""))
        if (c["peer"] == account && c["status"] == "0")
            devices.insert(c["device"]);
    if (devices.count(prefer))
        return prefer;
    if (devices.empty()) {
        g_warning("no connection to the other device");
        return "-";
    }
    return *devices.begin();
}

void incoming(const std::string& id, const std::string& account)
{
    auto n = nonces.find(account);
    if (n == nonces.end() || now() - n->second.second > kNonceKeep) {
        // The message may come just after the call: wait a moment for it
        waiting[id] = account;
        g_timeout_add_seconds_full(G_PRIORITY_DEFAULT, kNonceWait, [](gpointer data) -> gboolean {
            auto* id = static_cast<std::string*>(data);
            if (waiting.erase(*id))
                libjami::refuse(account_id, *id);
            return G_SOURCE_REMOVE;
        }, new std::string(id), [](gpointer data) { delete static_cast<std::string*>(data); });
        return;
    }
    Nonce nonce = n->second.first;
    nonces.erase(n);
    say("incoming " + id + " " + account + " " + device_of(account, "") + " " + hex(nonce));
}

void message(const std::string& account, const std::string& value)
{
    Nonce n;
    if (!parse_nonce(value, n))
        return;
    for (auto it = nonces.begin(); it != nonces.end();)
        it = now() - it->second.second > kNonceKeep ? nonces.erase(it) : std::next(it);
    nonces[account] = {n, now()};
    for (auto& [id, from] : waiting)
        if (from == account) {
            std::string call = id;
            waiting.erase(call);
            incoming(call, account);
            return;
        }
}

// Only what a message for comparing symbols can hold goes on: one line on the service's input
bool sas_text(const std::string& text)
{
    if (text.empty() || text.size() > kSasMax)
        return false;
    for (char c : text)
        if (!(c == ' ' || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')))
            return false;
    return true;
}

void sas_message(const std::string& account, const std::string& text)
{
    if (sas_text(text))
        say("message " + account + " " + text);
}

void changed(const std::string& id, const std::string& state)
{
    if (state == "CURRENT") {
        auto out = outgoing.find(id);
        if (out != outgoing.end()) {
            out->second.connected = true;
            say("connected " + id + " " + out->second.account + " "
                + device_of(out->second.account, out->second.device));
        }
    } else if (state == "OVER" || state == "HUNGUP" || state == "FAILURE" || state == "BUSY"
               || state == "PEER_BUSY") {
        outgoing.erase(id);
        waiting.erase(id);
        say("ended " + id);
    }
}

bool boot()
{
    // Never LIBJAMI_FLAG_NO_LOCAL_VIDEO: the audio inputs live in the VideoManager, without it
    // libjami crashes seconds into a call (AudioRtpSession::startSender)
    if (!libjami::init(libjami::InitFlag(0)))
        return false;
    std::map<std::string, std::shared_ptr<libjami::CallbackWrapperBase>> h;
    h.insert(libjami::exportable_callback<libjami::CallSignal::IncomingCall>(
        [](const std::string&, const std::string& id, const std::string& from,
           const std::vector<std::map<std::string, std::string>>&) {
            post([id, from] { incoming(id, account_of(from)); });
        }));
    h.insert(libjami::exportable_callback<libjami::CallSignal::StateChange>(
        [](const std::string&, const std::string& id, const std::string& state, int) {
            post([id, state] { changed(id, state); });
        }));
    h.insert(libjami::exportable_callback<libjami::ConfigurationSignal::IncomingAccountMessage>(
        [](const std::string&, const std::string& from, const std::string&,
           const std::map<std::string, std::string>& payloads) {
            if (auto sas = payloads.find(kSasMime); sas != payloads.end()) {
                std::string text = sas->second;
                post([from, text] { sas_message(account_of(from), text); });
                return;
            }
            auto it = payloads.find(kMime);
            if (it == payloads.end())
                return;
            std::string value = it->second;
            post([from, value] { message(account_of(from), value); });
        }));
    libjami::registerSignalHandlers(h);
    return libjami::start();
}

int create()
{
    if (!boot())
        return 1;
    if (libjami::getAccountList().empty()) {
        auto d = libjami::getAccountTemplate("RING");
        d["Account.alias"] = "PocketArch";
        d["Account.archivePassword"] = "";
        d["Account.upnpEnabled"] = "false";
        d["Account.peerDiscovery"] = "false";
        libjami::addAccount(d);
    }
    // The keys take a few seconds (M3: 3.5 s)
    std::string account, device;
    for (int i = 0; i < kCreateWait * 10; i++) {
        auto list = libjami::getAccountList();
        if (!list.empty()) {
            // The device is among the volatile details only, once the account has loaded
            account = account_of(libjami::getAccountDetails(list.front())["Account.username"]);
            device = libjami::getVolatileAccountDetails(list.front())["Account.deviceID"];
            if (account.size() == 40 && device.size() == 64)
                break;
        }
        g_usleep(100000);
    }
    // Never libjami::fini(): on the phone it does not come back for minutes (its threads end,
    // the main thread waits on), and the service waits for this process. The account is on disk
    // since its keys were made; the end of the process releases everything else
    if (account.size() != 40 || device.size() != 64)
        _exit(1);
    say("identity " + account + " " + device);
    _exit(0);
}

void start(bool hide_ip)
{
    if (running)
        return;
    if (!boot()) {
        g_warning("libjami did not start");
        g_main_loop_quit(loop);
        return;
    }
    auto list = libjami::getAccountList();
    if (list.empty()) {
        g_warning("no account");
        g_main_loop_quit(loop);
        return;
    }
    running = true;
    account_id = list.front();
    auto d = libjami::getAccountDetails(account_id);
    // Calls from devices that are no contacts (the first call between two phones); only while
    // libjami runs for a call, and only those with the nonce get further
    d["DHT.PublicInCalls"] = "true";
    d["Account.upnpEnabled"] = "false";
    d["Account.peerDiscovery"] = "false";
    // "Hide my IP address": the DHT sees the proxy, not the phone. libjami 17 has no relay-only
    // ICE: the other side may still learn the address (doc/encrypted-calls.md)
    d["Account.proxyEnabled"] = hide_ip ? "true" : "false";
    libjami::setAccountDetails(account_id, d);
    // The audio bridge does echo cancellation (AEC3) for every call: libjami's own processing
    // costs 20 % of a core (M7)
    libjami::setEchoCancellationState("none");
    libjami::setNoiseSuppressState("none");
    libjami::setAgcState(false);
    libjami::setVoiceActivityDetectionState(false);
}

void command(const std::string& line)
{
    std::istringstream in(line);
    std::string cmd, a, b, c, d;
    in >> cmd >> a >> b >> c >> d;
    if (cmd == "start") {
        start(a == "hidden");
    } else if (!running) {
        return;
    } else if (cmd == "call") {
        Nonce n;
        if (!parse_nonce(c, n))
            return;
        libjami::sendAccountTextMessage(account_id, a, {{kMime, c}}, 0);
        std::vector<std::map<std::string, std::string>> media {{{"MEDIA_TYPE", "MEDIA_TYPE_AUDIO"},
                                                                {"ENABLED", "true"},
                                                                {"MUTED", "false"},
                                                                {"SOURCE", ""},
                                                                {"LABEL", "audio_0"}}};
        std::string id = libjami::placeCallWithMedia(account_id, a, media);
        if (id.empty())
            g_warning("the call was not placed");
        else
            outgoing[id] = {a, b, c, false};
    } else if (cmd == "message") {
        // "message ACCOUNT TEXT\n": the text is the rest of the line
        std::string text = line.substr(std::min(line.size(), 9 + a.size()));
        while (!text.empty() && text.back() == '\n')
            text.pop_back();
        if (sas_text(text))
            libjami::sendAccountTextMessage(account_id, a, {{kSasMime, text}}, 0);
    } else if (cmd == "accept") {
        libjami::accept(account_id, a);
    } else if (cmd == "hangup") {
        libjami::hangUp(account_id, a);
    } else if (cmd == "cancel") {
        // One that stands was reported, and the service has taken it or hangs it up itself
        for (const auto& [id, out] : outgoing)
            if (out.nonce == a && !out.connected) {
                std::string call = id; // its end erases it from the list
                libjami::hangUp(account_id, call);
                break;
            }
    }
}

gboolean on_input(GIOChannel* ch, GIOCondition, gpointer)
{
    gchar* line = nullptr;
    if (g_io_channel_read_line(ch, &line, nullptr, nullptr, nullptr) != G_IO_STATUS_NORMAL) {
        g_main_loop_quit(loop);
        return G_SOURCE_REMOVE;
    }
    command(line);
    g_free(line);
    return G_SOURCE_CONTINUE;
}

} // namespace

int main(int argc, char** argv)
{
    if (argc < 2) {
        std::fprintf(stderr, "usage: %s DIR [create]\n", argv[0]);
        return 2;
    }
    int fd = dup(STDOUT_FILENO);
    if (fd < 0 || !(proto = fdopen(fd, "w")) || dup2(STDERR_FILENO, STDOUT_FILENO) < 0)
        return 1;
    // Everything libjami keeps stays below the service's directory
    std::string dir = argv[1];
    g_setenv("XDG_CONFIG_HOME", (dir + "/jami/config").c_str(), TRUE);
    g_setenv("XDG_DATA_HOME", (dir + "/jami/data").c_str(), TRUE);
    g_setenv("XDG_CACHE_HOME", (dir + "/jami/cache").c_str(), TRUE);
    if (argc > 2)
        return create();

    loop = g_main_loop_new(nullptr, FALSE);
    GIOChannel* in = g_io_channel_unix_new(0);
    g_io_add_watch(in, GIOCondition(G_IO_IN | G_IO_HUP), on_input, nullptr);
    g_io_channel_unref(in);
    g_main_loop_run(loop);
    // Without libjami::fini(), as in create(): the service waits for this process to end
    std::fflush(proto);
    _exit(0);
}
