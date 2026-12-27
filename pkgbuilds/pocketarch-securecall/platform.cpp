// SPDX-License-Identifier: MIT
// The real platform of the service (platform.h): libjami in its helper, libphonenumber,
// evolution-data-server, the callers' labels from the bus.
#include "platform.h"

#include <glib.h>

namespace securecall {

std::unique_ptr<Numbers> make_numbers();
std::unique_ptr<Contacts> make_contacts();

Platform make_platform(JamiEvents& events, const std::string& dir, GDBusConnection* session)
{
    Platform p;
    p.jami = make_jami(events, dir, "/usr/lib/pocketarch-securecall/pocketarch-securecall-jami");
    p.numbers = make_numbers();
    p.contacts = make_contacts();
    p.callers = make_callers(session);
    p.now = [] { return std::int64_t(g_get_real_time() / G_USEC_PER_SEC); };
    return p;
}

} // namespace securecall
