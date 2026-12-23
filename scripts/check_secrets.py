"""Fail when a file in the repository contains something that looks like a real credential.

Checks the current files only, not the Git history. It never prints the value it found.
"""
import argparse
import base64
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

PLACEHOLDER_WORDS = {"password", "pass", "passwd", "pw", "pwd", "secret", "postgres", "changeme", "change-me",
                     "example", "placeholder", "redacted", "test", "token"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "0.0.0.0", "host", "db", "postgres",
               "host.containers.internal", "host.docker.internal"}
RESERVED_ENDINGS = (".invalid", ".test", ".example", ".localhost", "example.com", "example.org", "example.net")
# ${NAME}, $NAME, {name}, <name>, %s, [name], ***
TEMPLATE = re.compile(r"\$?\{[^{}]*\}|\$\(?\w+\)?|<[^<>]*>|%s|%\(\w+\)s|\[[^\[\]]*\]|[*.xX_-]+")


def is_placeholder(value):
    return (value.lower() in PLACEHOLDER_WORDS
            or re.match(r"(?:your|replace|my|insert)[_-]", value, re.I) is not None
            or TEMPLATE.fullmatch(value) is not None)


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


def findings(text):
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
        data = (ROOT / name).read_bytes()
        if b"\0" not in data:
            problems += [f"{name}:{line}: {kind}" for line, kind in findings(data.decode("utf-8", "replace"))]
    print("\n".join(problems) or f"No credentials found in {len(names)} files.")
    return FAILED if problems else PASSED


if __name__ == "__main__":
    sys.exit(main())
