// SPDX-License-Identifier: MIT
// libjami for the service (platform.h), through the helper pocketarch-securecall-jami
// (jami-helper.cpp): started for a call, its input closed after it. libjami cannot start again in
// the process it stopped in, and a crash of libjami ends the helper, not the service. Calls the
// helper knew of end with it.
#include "platform.h"

#include <glib-unix.h>
#include <glib.h>

#include <unistd.h>

#include <cstdio>
#include <set>
#include <sstream>

namespace securecall {

namespace {

std::string hexof(const Nonce& n)
{
    std::string out;
    char b[3];
    for (auto byte : n) {
        std::snprintf(b, sizeof b, "%02x", byte);
        out += b;
    }
    return out;
}

bool nonce_of(const std::string& s, Nonce& out)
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

class HelperJami final : public Jami {
public:
    HelperJami(JamiEvents& events, const std::string& dir, const std::string& program)
        : events_(events), dir_(dir), program_(program)
    {
    }

    ~HelperJami() override { stop(); }

    bool create(std::string& account, std::string& device) override
    {
        const char* argv[] = {program_.c_str(), dir_.c_str(), "create", nullptr};
        gchar* out = nullptr;
        gint status = 0;
        GError* error = nullptr;
        if (!g_spawn_sync(nullptr, const_cast<gchar**>(argv), nullptr, G_SPAWN_DEFAULT, nullptr,
                          nullptr, &out, nullptr, &status, &error)) {
            g_warning("%s: %s", program_.c_str(), error->message);
            g_error_free(error);
            return false;
        }
        // The line that names the identity; whatever else the helper printed is not ours
        std::istringstream in(out);
        g_free(out);
        bool found = false;
        for (std::string line; !found && std::getline(in, line);) {
            std::istringstream words(line);
            std::string word;
            found = words >> word >> account >> device && word == "identity";
        }
        return g_spawn_check_wait_status(status, nullptr) && found;
    }

    void start(bool hide_ip) override
    {
        hide_ip_ = hide_ip;
        wanted_ = true;
        ensure();
    }

    void stop() override
    {
        wanted_ = false;
        if (!child_)
            return;
        // The helper stops libjami and ends once its input is closed; the calls it had end with it
        close(child_->in);
        child_->in = -1;
        child_ = nullptr;
    }

    void call(const std::string& account, const std::string& device, const Nonce& nonce,
              bool relay_only) override
    {
        if (ensure())
            send("call " + account + " " + device + " " + hexof(nonce) + " "
                 + (relay_only ? "relay" : "direct"));
    }

    void accept(const std::string& jami_call) override
    {
        if (child_)
            send("accept " + jami_call);
    }

    void hangup(const std::string& jami_call) override
    {
        if (child_)
            send("hangup " + jami_call);
    }

    void cancel(const Nonce& nonce) override
    {
        if (child_)
            send("cancel " + hexof(nonce));
    }

    void message(const std::string& account, const std::string& text) override
    {
        if (child_)
            send("message " + account + " " + text);
    }

private:
    struct Child {
        HelperJami* self;
        GPid pid;
        int in;
        std::string pending;   // a line not yet complete
        std::set<std::string> calls;
    };

    // The helper runs while the engine wants libjami: started again if it ended on its own
    bool ensure()
    {
        if (child_ || !wanted_)
            return child_ != nullptr;
        const char* argv[] = {program_.c_str(), dir_.c_str(), nullptr};
        GPid pid;
        int in, out;
        GError* error = nullptr;
        if (!g_spawn_async_with_pipes(nullptr, const_cast<gchar**>(argv), nullptr,
                                      G_SPAWN_DO_NOT_REAP_CHILD, nullptr, nullptr, &pid, &in,
                                      &out, nullptr, &error)) {
            g_warning("%s: %s", program_.c_str(), error->message);
            g_error_free(error);
            return false;
        }
        child_ = new Child {this, pid, in, {}, {}};
        g_unix_fd_add(out, GIOCondition(G_IO_IN | G_IO_HUP | G_IO_ERR), on_output, child_);
        g_child_watch_add(pid, on_exit, child_);
        send(std::string("start ") + (hide_ip_ ? "hidden" : "open"));
        return true;
    }

    void send(const std::string& line)
    {
        std::string l = line + "\n";
        if (write(child_->in, l.data(), l.size()) != ssize_t(l.size()))
            g_warning("%s: %s not sent", program_.c_str(), line.c_str());
    }

    static gboolean on_output(gint fd, GIOCondition, gpointer data)
    {
        auto* c = static_cast<Child*>(data);
        char buf[512];
        ssize_t n = read(fd, buf, sizeof buf);
        if (n <= 0) {
            close(fd);
            return G_SOURCE_REMOVE;
        }
        c->pending.append(buf, std::size_t(n));
        std::size_t nl;
        while ((nl = c->pending.find('\n')) != std::string::npos) {
            std::string line = c->pending.substr(0, nl);
            c->pending.erase(0, nl + 1);
            c->self->event(*c, line);
        }
        return G_SOURCE_CONTINUE;
    }

    static void on_exit(GPid pid, gint status, gpointer data)
    {
        auto* c = static_cast<Child*>(data);
        g_spawn_close_pid(pid);
        HelperJami* self = c->self;
        if (self->child_ == c) {
            // Not asked to end: libjami failed or crashed. The next call starts it again
            g_warning("%s ended (status %d)", self->program_.c_str(), status);
            close(c->in);
            self->child_ = nullptr;
        }
        for (const auto& id : c->calls)
            self->events_.jami_ended(id);
        delete c;
    }

    void event(Child& c, const std::string& line)
    {
        std::istringstream in(line);
        std::string what, id, account, device, nonce;
        in >> what >> id >> account >> device >> nonce;
        if (device == "-")
            device.clear();
        Nonce n;
        if (what == "connected" && account.size()) {
            c.calls.insert(id);
            events_.jami_connected(id, account, device);
        } else if (what == "incoming" && nonce_of(nonce, n)) {
            c.calls.insert(id);
            events_.jami_incoming(id, account, device, n);
        } else if (what == "ended" && id.size()) {
            c.calls.erase(id);
            events_.jami_ended(id);
        } else if (what == "message" && id.size() && line.size() > 9 + id.size()) {
            // "message ACCOUNT TEXT": the text is the rest of the line
            events_.jami_message(id, line.substr(9 + id.size()));
        } else {
            g_warning("%s: %s", program_.c_str(), line.c_str());
        }
    }

    JamiEvents& events_;
    std::string dir_;
    std::string program_;
    bool hide_ip_ = true;
    bool wanted_ = false;
    Child* child_ = nullptr;
};

} // namespace

std::unique_ptr<Jami> make_jami(JamiEvents& events, const std::string& dir,
                                const std::string& program)
{
    return std::make_unique<HelperJami>(events, dir, program);
}

} // namespace securecall
