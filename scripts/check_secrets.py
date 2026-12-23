"""Fail when a file in the repository contains something that looks like a real credential.

Checks the current files only, not the Git history. It never prints the value it found.
"""
import argparse
import base64
import codecs
import fnmatch
import json
import re
import sys

from _repo import FAILED, NOT_RUN, PASSED, ROOT, repo_files, use_utf8_output

# Database passwords are often pasted unescaped, so more characters are accepted there.
URLS = (
    re.compile(r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb|rediss?|amqps?)(?:\+\w+)?://"
               r"[^\s:/@\"'`]*:(?P<password>[^\s\"'`]+)@(?P<host>\[[^\]\s]+\]|[^\s/:?#\"'`@]+)", re.I),
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@\"'`]*:(?P<password>[^\s/@\"'`]+)@"
               r"(?P<host>\[[^\]\s]+\]|[^\s/:?#\"'`@]+)", re.I),
)
KEYS = {
    "Anthropic key": r"sk-ant-[\w-]{20,}",
    "OpenAI key": r"sk-(?:proj-|svcacct-|admin-)[\w-]{20,}|sk-[A-Za-z0-9]{32,}",
    "OpenRouter key": r"sk-or-v1-[0-9a-f]{40,}",
    "Groq key": r"gsk_[A-Za-z0-9]{32,}",
    "Google key": r"AIza[\w-]{35}|GOCSPX-[\w-]{20,}",
    "GitHub token": r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{40,}",
    "AWS key": r"(?:AKIA|ASIA)[A-Z0-9]{16}",
    "Slack token": r"xox[abeoprs]-[\w-]{20,}",
    "Stripe key": r"[rs]k_live_[A-Za-z0-9]{20,}",
    "Hugging Face token": r"hf_[A-Za-z0-9]{30,}",
    "Supabase key": r"sbp_[0-9a-f]{40}|sb_secret_[\w-]{20,}",
    "LangSmith key": r"lsv2_(?:pt|sk)_[0-9a-f]{32}\w*",
    "private key": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----\s*(?:\\n)?[A-Za-z0-9+/=]{20,}",
}
KEYS = {kind: re.compile(rf"(?<![A-Za-z0-9_])(?:{pattern})") for kind, pattern in KEYS.items()}
JWT = re.compile(r"\beyJ[\w-]+\.(eyJ[\w-]+)\.[\w-]{20,}")

# Whole values only. A real password may also start with "my_" or "your_".
PLACEHOLDER_WORDS = {"password", "pass", "passwd", "pw", "pwd", "secret", "postgres", "changeme", "change-me",
                     "example", "placeholder", "redacted", "test", "token",
                     "your_password", "your-password", "yourpassword", "your_db_password"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "0.0.0.0", "host", "db", "postgres",
               "host.containers.internal", "host.docker.internal"}
RESERVED_ENDINGS = (".invalid", ".test", ".example", ".localhost", "example.com", "example.org", "example.net")
# ${NAME}, $NAME, {name}, <name>, %s, [name], ***
TEMPLATE = re.compile(r"\$?\{[^{}]*\}|\$\(?\w+\)?|<[^<>]*>|%s|%\(\w+\)s|\[[^\[\]]*\]|[*.xX_-]+")


# A literal value given to something named like a credential, in code and configuration.
NAME = r"(?<![A-Za-z0-9])[\w.-]*(?:password|passwd|pwd|secret|token|(?:api|secret|private|access)[_-]?key)"
QUOTED = r"""(?P<quote>["'`])(?P<value>(?:(?!(?P=quote)).)+)(?P=quote)"""
ASSIGNED = (
    # name = "value", name: "value", "name": "value", settings["name"] = "value", name: str = "value"
    re.compile(NAME + r"""["']?\]?\s*(?::\s*[\w.\[\]| ]+?\s*=|:|=)\s*[bru]?""" + QUOTED, re.I),
    # getenv("NAME", "value"), setdefault("name", "value")
    re.compile(r"""\b\w*(?:get|getenv|setdefault|setenv)\(\s*["']""" + NAME + r"""["']\s*,\s*""" + QUOTED, re.I),
)
# Files where values usually have no quotes.
BARE = re.compile(NAME + r"""["']?(?:\s*=[ \t]*|:[ \t]+)(?P<value>[^\s"'`#$<{\[(][^\s"'`]*)""", re.I)
BARE_FILES = re.compile(r"(?:^|/)[^/]*(?:\.env(?:\.[\w.-]+)?|\.ya?ml|\.ini|\.cfg|\.conf|\.properties|\.sh|"
                        r"Containerfile|Dockerfile)$", re.I)
# Prose and generated lock files. URLs and known key formats are still checked there.
NOT_CODE = ("*.md", "*.txt", "*.lock", "*package-lock.json")
SHORTEST = 6

# Known harmless values: (files, value) -> reason. This is the only place for exceptions.
TEST_VALUES = {
    ("backend/.env.example", "replace_with_a_new_random_secret"): "instruction; the app refuses to start with it",
    ("backend/.env.example", "replace_with_your_provider_key"): "instruction; the app treats it as no key",
    ("backend/app/core/config.py", "your-secret-key-change-in-production"): "the app refuses to start with it",
    ("backend/tests/test_auth_hardening.py", "your-secret-key-change-in-production"): "proves that refusal",
    ("backend/tests/*", "offline-test-secret"): "signs tokens inside the test run only",
    ("backend/tests/*", "password123"): "password of accounts in the temporary test database",
    ("backend/tests/test_auth_hardening.py", "supabase-hs256-offline-test-secret"): "signs made-up tokens",
    ("backend/tests/test_auth_hardening.py", "hs256-offline-secret"): "signs made-up tokens",
    ("backend/tests/test_auth_hardening.py", "google-access-token"): "answer of a fake Google server",
    ("backend/tests/test_auth_hardening.py", "google-refresh-token"): "answer of a fake Google server",
    ("backend/tests/test_auth_hardening.py", "new-google-token-should-not-save"): "answer of a fake Google server",
    ("backend/tests/test_auth_hardening.py", "should-not-link"): "answer of a fake Google server",
    ("backend/tests/test_checkpointer.py", "tok-123"): "made-up value in a saved conversation",
    ("frontend/e2e/edge_cases.spec.ts", "CorrectPassword123!"): "typed into a page with a fake backend",
    ("frontend/e2e/edge_cases.spec.ts", "offline-test-token"): "answer of a fake backend",
    ("frontend/e2e/edge_cases.spec.ts", "offline-refresh-token"): "answer of a fake backend",
    ("frontend/tests/stream.test.ts", "Partial"): "a piece of reply text, which the protocol calls a token",
}


def is_placeholder(value):
    return value.lower() in PLACEHOLDER_WORDS or TEMPLATE.fullmatch(value) is not None


def is_sample_key(value):
    value = value.lower()
    return any(word in value for word in ("example", "placeholder", "your_", "your-", "xxxx")) or len(set(value)) < 12


def is_service_token(payload):
    """Supabase's public browser token is fine. Its service token bypasses all access rules."""
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("role") == "service_role"


def is_harmless(value, name):
    """Expressions, text with spaces, placeholders and the documented test values."""
    return (len(value) < SHORTEST or re.search(r"\s|\$[\w{(]|\{.*\}", value) is not None or is_placeholder(value)
            or any(value == allowed and fnmatch.fnmatchcase(name, files) for files, allowed in TEST_VALUES))


def decode(data):
    """Return the text of a file, or None for a file that is not text."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    if b"\0" not in data:
        return data.decode("utf-8-sig", "replace")
    # UTF-16 without a mark: in mostly Latin text, every second byte is zero.
    half = len(data) // 2
    for encoding, zeros, others in (("utf-16-le", data[1::2], data[::2]), ("utf-16-be", data[::2], data[1::2])):
        if half and zeros.count(0) > half * 0.6 and others.count(0) < half * 0.05:
            return data.decode(encoding, "replace")
    return None


def findings(text, name=""):
    """Return sorted (line number, kind) pairs. The value itself is never returned."""
    found = set()

    def add(match, kind):
        found.add((text.count("\n", 0, match.start()) + 1, kind))

    for pattern in URLS:
        for match in pattern.finditer(text):
            host = match["host"].lower()
            if not (host in LOCAL_HOSTS or host.endswith(RESERVED_ENDINGS) or is_placeholder(match["password"])):
                add(match, "URL with a password")
    for kind, pattern in KEYS.items():
        for match in pattern.finditer(text):
            if not is_sample_key(match[0]):
                add(match, kind)
    for match in JWT.finditer(text):
        if is_service_token(match[1]):
            add(match, "Supabase service token")
    if name and not any(fnmatch.fnmatchcase(name, files) for files in NOT_CODE):
        for pattern in ASSIGNED + ((BARE,) if BARE_FILES.search(name) else ()):
            for match in pattern.finditer(text):
                if not is_harmless(match["value"], name):
                    add(match, "password, secret, token or key")
    return sorted(found)


def main():
    use_utf8_output()
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        names = repo_files()
    except RuntimeError as error:
        print(f"Could not look for secrets: {error}")
        return NOT_RUN
    problems = []
    for name in names:
        text = decode((ROOT / name).read_bytes())
        if text is not None:
            problems += [f"{name}:{line}: {kind}" for line, kind in findings(text, name)]
    print("\n".join(problems) or f"No credentials found in {len(names)} files.")
    return FAILED if problems else PASSED


if __name__ == "__main__":
    sys.exit(main())
