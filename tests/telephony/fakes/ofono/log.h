/*
 * Stands in for oFono's <ofono/log.h>: every line the plugin logs goes to stdout, so a test can
 * read what the code says about itself. The harness carries the one function behind these.
 */

#ifndef FAKE_OFONO_LOG_H
#define FAKE_OFONO_LOG_H

void harness_log(const char *level, const char *format, ...)
	__attribute__((format(printf, 2, 3)));

#define ofono_info(...)  harness_log("info", __VA_ARGS__)
#define ofono_warn(...)  harness_log("warn", __VA_ARGS__)
#define ofono_error(...) harness_log("error", __VA_ARGS__)
#define ofono_debug(...) harness_log("debug", __VA_ARGS__)
#define DBG(...)         harness_log("debug", __VA_ARGS__)

#endif /* FAKE_OFONO_LOG_H */
