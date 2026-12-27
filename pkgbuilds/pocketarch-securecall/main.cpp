// SPDX-License-Identifier: MIT
// pocketarch-securecall: encrypted calls between PocketArch phones (docs/PLAN-E2E-ANRUFE.md).
// A user service; its data lives in $XDG_DATA_HOME/pocketarch-securecall, readable by the person
// alone.
#include "service.h"

#include <glib-unix.h>
#include <glib/gstdio.h>

#include <csignal>
#include <cstdio>
#include <string>

// The unit does not start it again after this one (RestartPreventExitStatus)
constexpr int kNoIdentity = 69;

int main(int argc, char** argv)
{
    // A helper that ended (jami.cpp) must not take the service with it
    std::signal(SIGPIPE, SIG_IGN);
    std::string dir = argc > 1 ? argv[1]
                               : std::string(g_get_user_data_dir()) + "/pocketarch-securecall";
    if (g_mkdir_with_parents(dir.c_str(), 0700) != 0 || g_chmod(dir.c_str(), 0700) != 0) {
        std::fprintf(stderr, "pocketarch-securecall: cannot use %s\n", dir.c_str());
        return 1;
    }
    GError* error = nullptr;
    GDBusConnection* system = g_bus_get_sync(G_BUS_TYPE_SYSTEM, nullptr, &error);
    GDBusConnection* session = system ? g_bus_get_sync(G_BUS_TYPE_SESSION, nullptr, &error) : nullptr;
    if (!session) {
        std::fprintf(stderr, "pocketarch-securecall: %s\n", error->message);
        g_error_free(error);
        return 1;
    }
    int rc = 0;
    {
        securecall::Service service(system, session, dir);
        if (service.ready()) {
            GMainLoop* loop = g_main_loop_new(nullptr, FALSE);
            // systemd stops it with SIGTERM: the service leaves the buses in order
            g_unix_signal_add(SIGTERM, [](gpointer loop) -> gboolean {
                g_main_loop_quit(static_cast<GMainLoop*>(loop));
                return G_SOURCE_REMOVE;
            }, loop);
            g_main_loop_run(loop);
            g_main_loop_unref(loop);
        } else {
            rc = kNoIdentity;
        }
    }
    g_object_unref(session);
    g_object_unref(system);
    return rc;
}
