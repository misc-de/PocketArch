/* The enum types of libcall-ui, for call_screen_harness.c and dial_page_harness.c */
#pragma once

#include "call-ui.h"
#include "cui-enums.h"

/* What gnome.mkenums_simple() makes of cui-call.h */
#define DEFINE_ENUM(name, func, ...)                                    \
  GType func (void)                                                     \
  {                                                                     \
    static const GEnumValue values[] = { __VA_ARGS__, { 0, NULL, NULL } }; \
    static GType type;                                                  \
    if (!type)                                                          \
      type = g_enum_register_static (name, values);                     \
    return type;                                                        \
  }
#define VALUE(v) { v, #v, #v }

DEFINE_ENUM ("CuiCallState", cui_call_state_get_type, VALUE (CUI_CALL_STATE_UNKNOWN),
             VALUE (CUI_CALL_STATE_ACTIVE), VALUE (CUI_CALL_STATE_HELD),
             VALUE (CUI_CALL_STATE_CALLING), VALUE (CUI_CALL_STATE_INCOMING),
             VALUE (CUI_CALL_STATE_DISCONNECTED))
#if GTK_MAJOR_VERSION == 4
DEFINE_ENUM ("CuiCallType", cui_call_type_get_type, VALUE (CUI_CALL_TYPE_UNKNOWN),
             VALUE (CUI_CALL_TYPE_CELLULAR), VALUE (CUI_CALL_TYPE_SIP_VOICE))
#endif
