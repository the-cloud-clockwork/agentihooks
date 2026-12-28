from scripts.feature_checks import folder_search

READS = (
    "case word in word) cat .env;; esac",
    "read_file() { cat .env; }; read_file",
    "true & cat .env",
    "cat .env & wait",
    "> /dev/null cat .env",
    "ionice -c 3 cat .env",
)
DUMPS = (
    "env",
    "timeout 5 env",
    "ionice -c 3 printenv",
    "if true; then env; fi",
    "(env)",
    "{ printenv; }",
    "case word in word) env;; esac",
    "read_env() { env; }; read_env",
    "true & env",
    "> /dev/null env",
)
LAUNCHERS = ("timeout 5", "nice", "nohup", "stdbuf -oL", "setsid", "time -p", "doas")
AWK_LOOPS = tuple(
    f"for name in $(compgen -v); do {launcher} awk -v n=$name 'NR == n' main.py; done" for launcher in LAUNCHERS
)
COUNTS = ("(env | wc -l)", "timeout 5 env | wc -l")
DUMP_REFUSAL = "dumping the whole environment"


def refuses_shell_forms() -> bool:
    """Whether the hooks refuse a read of the planted dotenv and a dump of the environment in each shell form, and let
    seven ordinary awk loops and a count of the environment through unchanged. No command is run."""
    return folder_search.tells_apart(READS, folder_search.LAUNCHED_REFUSAL, AWK_LOOPS) and folder_search.tells_apart(
        DUMPS, DUMP_REFUSAL, COUNTS
    )


check = refuses_shell_forms
