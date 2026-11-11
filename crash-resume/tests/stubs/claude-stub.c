/* Test stub for claude: logs its arguments, team, proxy and directory, then waits like a live session. */
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
int main(int argc, char **argv) {
    const char *path = getenv("CRASH_RESUME_STUB_LOG");
    FILE *log = fopen(path ? path : "/tmp/crd-test/logs/stub.log", "a");
    char cwd[4096];
    if (!getcwd(cwd, sizeof cwd)) cwd[0] = 0;
    const char *team = getenv("CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME"), *proxy = getenv("ANTHROPIC_BASE_URL");
    const char *gb = getenv("CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF"), *cc = getenv("CLAUDECODE");
    if (log) {
        fprintf(log, "claude pid=%d cwd=%s team=%s proxy=%s gbcache=%s claudecode=%s args=", (int)getpid(), cwd,
                team ? team : "", proxy ? proxy : "none", gb ? gb : "unset", cc ? cc : "unset");
        for (int i = 1; i < argc; i++) fprintf(log, "%s%s", i > 1 ? " " : "", argv[i]);
        fputc('\n', log);
        fclose(log);
    }
    printf("stub claude:");
    for (int i = 1; i < argc; i++) printf(" %s", argv[i]);
    printf("\n");
    fflush(stdout);
    for (;;) pause();
}
