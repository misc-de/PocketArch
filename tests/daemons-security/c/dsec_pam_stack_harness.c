/*
 * One pam_authenticate () with the real libpam on a pam.d directory of the test, as login does it:
 *   dsec_pam_stack_harness CONFDIR SERVICE USER PASSWORD
 * Prints "rc NAME-OR-NUMBER" and "msg TEXT" for what the modules say.
 */
#include <security/pam_appl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int
conversation (int n, const struct pam_message **msg, struct pam_response **resp, void *password)
{
  *resp = calloc (n, sizeof **resp);
  for (int i = 0; i < n; i++) {
    if (msg[i]->msg_style == PAM_PROMPT_ECHO_OFF || msg[i]->msg_style == PAM_PROMPT_ECHO_ON)
      (*resp)[i].resp = strdup (password);
    else
      printf ("msg %s\n", msg[i]->msg);
  }
  return PAM_SUCCESS;
}

static void
no_delay (int retval, unsigned usec, void *data)
{
}

int
main (int argc, char **argv)
{
  struct pam_conv conv = { conversation, argv[4] };
  pam_handle_t *pamh = NULL;
  int rc = pam_start_confdir (argv[2], argv[3], &conv, argv[1], &pamh);

  if (rc != PAM_SUCCESS)
    return 1;
  pam_set_item (pamh, PAM_FAIL_DELAY, (const void *)no_delay);
  rc = pam_authenticate (pamh, 0);
  if (rc == PAM_SUCCESS)
    puts ("rc SUCCESS");
  else
    printf ("rc %s\n", rc == PAM_AUTH_ERR ? "AUTH_ERR" : rc == PAM_MAXTRIES ? "MAXTRIES" : "OTHER");
  return pam_end (pamh, rc) != PAM_SUCCESS;
}
