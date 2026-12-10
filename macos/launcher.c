/* App bundle executable: runs the antmonitor venv's Python inside this process, so
 * macOS sees the app bundle (Dock name/icon, pinning, single instance, menu bar item)
 * instead of a separate python3.12 program.
 *
 * Built by install_macos.sh with:
 *   VENV_PYTHON  path of the venv's bin/python (getpath finds pyvenv.cfg from it)
 *   ENTRY        antmonitor.main function to run (main or glucose_main)
 *   LOG_PATH     Python string literal of the file that receives stdout/stderr
 */
#include <Python.h>

#include <stdio.h>

static const char CODE_FMT[] =
    "import os\n"
    "fd = os.open(%s, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)\n"
    "os.dup2(fd, 1); os.dup2(fd, 2)\n"
    "import antmonitor.main as m\n"
    "m.%s()\n";

int main(int argc, char **argv) {
    (void)argc;
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    PyStatus status = PyConfig_SetBytesString(&config, &config.executable, VENV_PYTHON);
    if (PyStatus_Exception(status)) goto fail;
    static char code[8192];
    snprintf(code, sizeof code, CODE_FMT, LOG_PATH, ENTRY);
    char *args[] = {argv[0], "-c", code};
    status = PyConfig_SetBytesArgv(&config, 3, args);
    if (PyStatus_Exception(status)) goto fail;
    status = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(status)) goto fail;
    PyConfig_Clear(&config);
    return Py_RunMain();
fail:
    PyConfig_Clear(&config);
    Py_ExitStatusException(status);
}
