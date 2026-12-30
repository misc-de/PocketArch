/*
 * As much of libfolks as calls-contacts-row.c asks for, for contacts_row_harness.c: the host
 * running the tests need not have folks. Names, types and return values as in folks 0.15.
 */
#pragma once
#include <gee.h>
#include <gio/gio.h>

#define FOLKS_ABSTRACT_FIELD_DETAILS_PARAM_TYPE "type"

typedef struct { GObject parent; char *number; GeeHashMultiMap *parameters; } FolksPhoneFieldDetails;
typedef struct { GObjectClass parent; } FolksPhoneFieldDetailsClass;
GType folks_phone_field_details_get_type (void);
G_DEFINE_AUTOPTR_CLEANUP_FUNC (FolksPhoneFieldDetails, g_object_unref)
#define FOLKS_PHONE_FIELD_DETAILS(o) \
  (G_TYPE_CHECK_INSTANCE_CAST ((o), folks_phone_field_details_get_type (), FolksPhoneFieldDetails))
#define FOLKS_IS_PHONE_FIELD_DETAILS(o) \
  (G_TYPE_CHECK_INSTANCE_TYPE ((o), folks_phone_field_details_get_type ()))
char *folks_phone_field_details_get_normalised (FolksPhoneFieldDetails *self);

/* The base class in folks; here the only kind of details there is */
typedef FolksPhoneFieldDetails FolksAbstractFieldDetails;
G_DEFINE_AUTOPTR_CLEANUP_FUNC (FolksAbstractFieldDetails, g_object_unref)
/* A new reference, NULL when the parameter isn't there */
GeeCollection *folks_abstract_field_details_get_parameter_values (FolksAbstractFieldDetails *self,
                                                                  const char *name);

typedef struct { GObject parent; char *name; GeeSet *numbers; } FolksIndividual;
typedef struct { GObjectClass parent; } FolksIndividualClass;
GType folks_individual_get_type (void);
#define FOLKS_IS_INDIVIDUAL(o) (G_TYPE_CHECK_INSTANCE_TYPE ((o), folks_individual_get_type ()))

/* No pictures here */
typedef FolksIndividual FolksAvatarDetails;
#define FOLKS_AVATAR_DETAILS(o) ((FolksAvatarDetails *) (o))
static inline GLoadableIcon *
folks_avatar_details_get_avatar (FolksAvatarDetails *self) { return NULL; }
