/* Preloaded into sptmod and the git it runs: writes down every flush and every
 * move or deletion of a file, in order, into the file TRACE names. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define REAL(name) ((__typeof__(&name))dlsym(RTLD_NEXT, #name))

static void note(const char *what, const char *path)
{
    char line[8192];
    int length = snprintf(line, sizeof line, "%s %s\n", what, path);
    int log = open(getenv("TRACE"), O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0600);
    if (log < 0 || write(log, line, (size_t)length) != length)
        abort();
    close(log);
}

/* Only what worked counts: deleting a file that is not there is no step. */
static int noted(int result, const char *what, const char *path)
{
    if (result == 0)
        note(what, path);
    return result;
}

int syncfs(int file) { return noted(REAL(syncfs)(file), "flush", "-"); }
int unlink(const char *path) { return noted(REAL(unlink)(path), "delete", path); }
int rename(const char *from, const char *to) { return noted(REAL(rename)(from, to), "move", to); }

int unlinkat(int folder, const char *path, int flags)
{
    return noted(REAL(unlinkat)(folder, path, flags), "delete", path);
}

int renameat(int source, const char *from, int target, const char *to)
{
    return noted(REAL(renameat)(source, from, target, to), "move", to);
}

/* Whoever asks for the C library by name gets the functions above, too. */
void *dlopen(const char *name, int mode)
{
    return REAL(dlopen)(name != NULL && strstr(name, "libc.so") != NULL ? NULL : name, mode);
}
