/*
 * CVA native launcher (5.11). The bundle's main executable (Contents/MacOS/<name>).
 *
 * Why: the old launcher was a shell script that exec'd python3.12, so the process that owned the
 * window, the mic and the Accessibility/Automation/Screen Recording requests was the python3.12
 * binary and macOS asked for permissions for "python3.12". This launcher embeds Python (libpython,
 * loaded from the bundle or the dev venv's base install) and runs the app in its own process, so the
 * process macOS sees is the bundle's signed executable: permissions are asked for and remembered for
 * CVA (its bundle id), the Dock and the menu bar show CVA, and child processes (TTS server, helpers)
 * are attributed to it as their responsible process.
 *
 * Configuration: Contents/Resources/launcher.cfg, one KEY=VALUE per line (# comments). "@RES" expands
 * to Contents/Resources, "@HOME" to $HOME. Keys:
 *   executable=  the Python executable sys.executable should be (a venv's python makes it a venv)
 *   home=        optional PYTHONHOME (the release bundle's Resources/python)
 *   script=      the program to run (app/main.py)
 *   cwd=         working directory
 *   log=         log file, relative to $HOME (stdout and stderr are appended to it)
 *   env=K=V      environment variable to set (repeatable)
 *   envappend=K=V  append V to the variable K (e.g. PATH)
 *   checks=1     refuse to start on Intel Macs / macOS < 13 with an alert; clear the quarantine flag
 *
 * Build: clang -O2 -I<python>/include/python3.12 launcher.c -L<python>/lib -lpython3.12
 *        -Wl,-rpath,<dir of libpython> -o <bundle>/Contents/MacOS/<name>
 */
#include <Python.h>

#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/xattr.h>
#include <unistd.h>

#define MAXV 4096

static char RES[PATH_MAX], BUNDLE[PATH_MAX], HOME_DIR[PATH_MAX];

static void expand(const char *in, char *out, size_t n) {
    out[0] = 0;
    while (*in && strlen(out) < n - 1) {
        if (strncmp(in, "@RES", 4) == 0) { strlcat(out, RES, n); in += 4; }
        else if (strncmp(in, "@HOME", 5) == 0) { strlcat(out, HOME_DIR, n); in += 5; }
        else { size_t l = strlen(out); out[l] = *in++; out[l + 1] = 0; }
    }
}

static void alert(const char *title, const char *msg) {
    char cmd[2048];
    snprintf(cmd, sizeof cmd, "/usr/bin/osascript -e 'display alert \"%s\" message \"%s\" as critical' >/dev/null 2>&1",
             title, msg);
    system(cmd);
}

static void mkdirs(const char *path) {
    char tmp[PATH_MAX];
    strlcpy(tmp, path, sizeof tmp);
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/') { *p = 0; mkdir(tmp, 0755); *p = '/'; }
    }
    mkdir(tmp, 0755);
}

int main(int argc, char **argv) {
    (void)argc; (void)argv;
    char exe[PATH_MAX], real[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || !realpath(exe, real)) {
        fprintf(stderr, "launcher: cannot find itself\n");
        return 1;
    }
    char tmp[PATH_MAX];
    strlcpy(tmp, real, sizeof tmp);
    char *macos = dirname(tmp);                      /* .../Contents/MacOS */
    char contents[PATH_MAX];
    strlcpy(contents, dirname(macos), sizeof contents);   /* .../Contents */
    snprintf(RES, sizeof RES, "%s/Resources", contents);
    strlcpy(tmp, contents, sizeof tmp);
    strlcpy(BUNDLE, dirname(tmp), sizeof BUNDLE);
    const char *h = getenv("HOME");
    strlcpy(HOME_DIR, h ? h : "/tmp", sizeof HOME_DIR);

    char cfg_path[PATH_MAX];
    snprintf(cfg_path, sizeof cfg_path, "%s/launcher.cfg", RES);
    FILE *cf = fopen(cfg_path, "r");
    if (!cf) {
        alert("CVA can't start", "launcher.cfg is missing from the app bundle. Rebuild or reinstall CVA.");
        return 1;
    }
    char executable[MAXV] = "", home[MAXV] = "", script[MAXV] = "", cwd[MAXV] = "", logrel[MAXV] = "";
    int checks = 0;
    char line[MAXV], val[MAXV];
    while (fgets(line, sizeof line, cf)) {
        line[strcspn(line, "\r\n")] = 0;
        if (!line[0] || line[0] == '#') continue;
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        expand(eq + 1, val, sizeof val);
        if (!strcmp(line, "executable")) strlcpy(executable, val, sizeof executable);
        else if (!strcmp(line, "home")) strlcpy(home, val, sizeof home);
        else if (!strcmp(line, "script")) strlcpy(script, val, sizeof script);
        else if (!strcmp(line, "cwd")) strlcpy(cwd, val, sizeof cwd);
        else if (!strcmp(line, "log")) strlcpy(logrel, val, sizeof logrel);
        else if (!strcmp(line, "checks")) checks = atoi(val);
        else if (!strcmp(line, "env")) {
            char *e2 = strchr(val, '=');
            if (e2) { *e2 = 0; setenv(val, e2 + 1, 1); }
        }
        else if (!strcmp(line, "envappend")) {      /* envappend=PATH=:/opt/homebrew/bin */
            char *e2 = strchr(val, '=');
            if (e2) {
                *e2 = 0;
                const char *cur = getenv(val);
                char joined[MAXV * 2];
                snprintf(joined, sizeof joined, "%s%s", cur ? cur : "", e2 + 1);
                setenv(val, joined, 1);
            }
        }
    }
    fclose(cf);

    /* log: append stdout + stderr */
    if (logrel[0]) {
        char logp[PATH_MAX], logdir[PATH_MAX];
        snprintf(logp, sizeof logp, "%s/%s", HOME_DIR, logrel);
        strlcpy(logdir, logp, sizeof logdir);
        mkdirs(dirname(logdir));
        int fd = open(logp, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd >= 0) { dup2(fd, 1); dup2(fd, 2); close(fd); }
    }
    setvbuf(stdout, NULL, _IOLBF, 0);

    if (checks) {
        int arm = 0; size_t sz = sizeof arm;
        if (sysctlbyname("hw.optional.arm64", &arm, &sz, NULL, 0) != 0 || arm != 1) {
            alert("CVA needs a Mac with Apple Silicon",
                  "It runs its speech models with MLX, which needs an M1 chip or newer. This Mac has an Intel processor.");
            fprintf(stderr, "launcher: not an Apple Silicon Mac, exiting\n");
            return 1;
        }
        char ver[64] = ""; sz = sizeof ver;
        if (sysctlbyname("kern.osproductversion", ver, &sz, NULL, 0) == 0 && atoi(ver) > 0 && atoi(ver) < 13) {
            char msg[256];
            snprintf(msg, sizeof msg, "This Mac runs macOS %s.", ver);
            alert("CVA needs macOS 13 or newer", msg);
            return 1;
        }
        /* copied from a downloaded DMG: clear the quarantine flag inside the bundle once it has been opened */
        if (executable[0] && getxattr(executable, "com.apple.quarantine", NULL, 0, 0, 0) >= 0) {
            char cmd[PATH_MAX + 64];
            snprintf(cmd, sizeof cmd, "/usr/bin/xattr -dr com.apple.quarantine '%s' 2>/dev/null", BUNDLE);
            system(cmd);
        }
    }

    unsetenv("PYTHONHOME"); unsetenv("PYTHONPATH"); unsetenv("PYTHONSTARTUP");
    unsetenv("PYTHONEXECUTABLE"); unsetenv("VIRTUAL_ENV"); unsetenv("__PYVENV_LAUNCHER__");
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("CVA_NATIVE_LAUNCHER", real, 1);     /* the app can tell how it was started */
    if (cwd[0] && chdir(cwd) != 0) chdir(HOME_DIR);
    fprintf(stderr, "launcher: starting %s (embedded Python, %s)\n", BUNDLE, executable);

    PyStatus st;
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.user_site_directory = 0;
    config.parse_argv = 0;
    st = PyConfig_SetBytesString(&config, &config.executable, executable);
    if (PyStatus_Exception(st)) goto fail;
    st = PyConfig_SetBytesString(&config, &config.program_name, executable);
    if (PyStatus_Exception(st)) goto fail;
    if (home[0]) {
        st = PyConfig_SetBytesString(&config, &config.home, home);
        if (PyStatus_Exception(st)) goto fail;
    }
    char *pyargv[] = {script, NULL};
    st = PyConfig_SetBytesArgv(&config, 1, pyargv);
    if (PyStatus_Exception(st)) goto fail;
    st = PyConfig_SetBytesString(&config, &config.run_filename, script);
    if (PyStatus_Exception(st)) goto fail;
    st = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(st)) goto fail;
    PyConfig_Clear(&config);
    return Py_RunMain();

fail:
    PyConfig_Clear(&config);
    fprintf(stderr, "launcher: Python failed to start: %s\n", st.err_msg ? st.err_msg : "?");
    alert("CVA can't start", "Its Python couldn't start. See ~/Library/Logs for details.");
    return 1;
}
