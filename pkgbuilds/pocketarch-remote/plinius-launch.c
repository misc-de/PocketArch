// SPDX-License-Identifier: MIT
/*
 * plinius-launch: the program file of a Python program that others trust by its AppArmor label.
 *
 * A label belongs to a program's path (pocketarch-apparmor). Attached to a script it could be taken:
 * the kernel picks the profile by the file it opened, but hands Python the name it was started by, and
 * Python opens that again. With a link of its own to the script, turned to another file in between, any
 * program could run its Python code under the label. This program is no script: it runs SCRIPT, root's
 * file, by its fixed path, in this very process, so that the label needs no way into /usr/bin/python3.
 *
 * As "/usr/bin/python3 -I SCRIPT ARGUMENTS...": -I ignores PYTHONPATH and the person's site-packages.
 * GI_TYPELIB_PATH goes for the same reason: a typelib says which C function a call from Python runs.
 *
 * Built with -DSCRIPT='"/usr/lib/.../script"'. pocketarch-ai and pocketarch-remote have the same file.
 */
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv)
{
	/* The stable ABI's library, and no link to it: the program goes on with the next minor version */
	void *python = dlopen("libpython3.so", RTLD_NOW | RTLD_GLOBAL);
	int (*run)(int, char **) = python ? (int (*)(int, char **))dlsym(python, "Py_BytesMain") : NULL;
	char **args = calloc((size_t)argc + 4, sizeof(*args));
	int n = 0;

	if (!run || !args) {
		fprintf(stderr, "Cannot start Python: %s\n", run ? "out of memory" : dlerror());
		return 1;
	}
	unsetenv("GI_TYPELIB_PATH");
	args[n++] = "/usr/bin/python3";
	args[n++] = "-I";
	args[n++] = SCRIPT;
	for (int i = 1; i < argc; i++)
		args[n++] = argv[i];
	return run(n, args);
}
