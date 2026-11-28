#include <direct.h>
#include <fcntl.h>
#include <io.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>

inline int mkdir(const char* path, int) { return _mkdir(path); }

static const int binary_stdio = _set_fmode(_O_BINARY);
static const int unbuffered_stdout = setvbuf(stdout, nullptr, _IONBF, 0);
