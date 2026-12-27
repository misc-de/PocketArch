// Who calls org.pocketarch.SecureCall1 (callers.cpp), for test_securecall_callers.py:
//   judge LABEL PROGRAM     what caller_of() makes of them ("-": empty)
//   ask NAME                the program behind that name on the session bus, through the bus daemon
#include "callers.h"

#include <cstdio>
#include <cstring>

using namespace securecall;

static const char* name_of(Caller c)
{
    return c == Caller::Phone         ? "phone"
           : c == Caller::PhoneByFile ? "phone-by-file"
           : c == Caller::Settings    ? "settings"
                                      : "other";
}

int main(int argc, char** argv)
{
    if (argc == 4 && !std::strcmp(argv[1], "judge")) {
        auto text = [](const char* s) { return std::strcmp(s, "-") ? std::string(s) : std::string(); };
        std::puts(name_of(caller_of(text(argv[2]), text(argv[3]))));
        return 0;
    }
    GDBusConnection* bus = g_bus_get_sync(G_BUS_TYPE_SESSION, nullptr, nullptr);
    if (argc != 3 || !bus)
        return 2;
    {
        auto callers = make_callers(bus);
        GMainLoop* loop = g_main_loop_new(nullptr, FALSE);
        bool asked = false;
        callers->ask(argv[2], [&](Caller c) {
            std::puts(name_of(c));
            // Never from inside ask(): the service would wait for the bus meanwhile
            if (!asked)
                std::puts("at once");
            g_main_loop_quit(loop);
        });
        asked = true;
        g_main_loop_run(loop);
        g_main_loop_unref(loop);
    }
    g_object_unref(bus);
    return 0;
}
