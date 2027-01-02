/* Stand-in for libhybris' Android properties: a test brings property_get() itself */
#pragma once
#define PROP_VALUE_MAX 92
int property_get(const char *key, char *value, const char *default_value);
