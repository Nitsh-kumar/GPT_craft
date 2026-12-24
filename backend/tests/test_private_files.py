"""What the built-in tools keep from the model, and what a command gets and is allowed to use."""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from app.ai.tools import private_files, workspace as tools
from app.ai.tools.process import CommandResult, run_command
from app.core.config import get_settings
from tests.test_approval_safety import call, chat, edit, model, parse, pick, workspace  # noqa: F401

INSIDE = "invented-content"


def put(root, name, content=INSIDE):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"first\n{content}\n", encoding="utf-8")
    return path


def read(path):
    return tools.read_workspace_file.invoke({"path": str(path)})


def search(path=".", query=INSIDE[2:-2]):  # An answer may repeat the query itself.
    return tools.search_workspace_symbols.invoke({"query": query, "path": path})


def link(make, *args, **kwargs):
    try:
        make(*args, **kwargs)
    except OSError:
        pytest.skip("This system does not allow this kind of link")


PRIVATE = [
    ".env", ".env.local", ".env.production", ".env-staging", ".env.example.local", "prod.env", ".envrc", ".flaskenv",
    ".dev.vars", ".envs/production/app", "sub/folder/.env", ".ENV", ".Env.Local", ".env.bak", ".env~", ".env copy",
    "..env.swp", ".env\u200b", ".\uff45nv", ".env ",
    "server.pem", "server.key", "SERVER.KEY", "server.key.old", "app.p12", "app.pfx", "site.crt", "release.keystore",
    "id_rsa", "id_ed25519", "deploy/id_ecdsa_work", "ssh_host_rsa_key", ".ssh/config", ".gnupg/trustdb",
    ".netrc", "_netrc", ".npmrc", ".pypirc", ".pgpass", ".git-credentials", ".htpasswd", "home/.aws/credentials",
    "home/.aws/config", ".docker/config.json", ".kube/config", "kubeconfig", "credentials.json", "Credentials.JSON",
    "credentials copy.json", "client_secret_123.json", "service-account.json", "secrets.yaml", "secrets.prod.yaml",
    ".streamlit/secrets.toml", "main.tfstate", "main.tfstate.backup", "prod.tfvars", ".config/gh/hosts.yml",
    ".bash_history", ".git/config", ".GIT/config", ".git/logs/HEAD", "lib/.git/config", "mirror.git/config",
    "prod-secrets.json", "app-secrets.yaml", "k8s-secret.yaml", "secrets/prod.yaml", ".secrets/x", ".yarnrc.yml",
    "pip.conf", ".mcp.json", "appsettings.Production.json", "password.txt", "db_passwords.csv", "api_key.txt", "apiKey.json",
    "env.local", "secrets.prod", "prod-secrets/app.toml", "credentials_old.json", "credentials.json.20240102", "auth/creds.yaml",
    "token.json", "github-token", "tokens.txt", "accessTokens.json", "auth_tokens.json", ".vault-token", ".vault_pass",
    "Secrets.plist", "private-key.json", "server.key.txt", "id_rsa.txt", "locales/.env", "my secret.txt", "dump.sql", "prod-backup.sql", "site.dump",
    "Passwords.md", "secrets.md", "notes/api-keys.md", "my-passwords.md", "recovery-codes.txt", "backup_codes.txt",
    "rootkey.csv", "aws_keys.csv", "wallet.dat", "env", "env.sh", "env.json", "env.yaml", "environment.prod",
    "claude_desktop_config.json", ".idea/dataSources.local.xml", "data.sql", "prod_data.sql", "session.har",
    "app.db", "app.db-wal", "data.sqlite3", "data.SQLITE", "cache.duckdb", "app.db.bak",
]
ORDINARY = [
    ".env.example", ".env.sample", ".env.template", "sub/.env.local.example", "example.env", "credentials.example.json",
    "prod.tfvars.example", ".gitignore", ".gitattributes", ".gitmodules", ".github/workflows/ci.yml", "env.py",
    "env.d.ts", "vite-env.d.ts", "environment.ts", "credentials.py", "credentials.ts", "secrets.py", "secret_store.go",
    "credentials/index.ts", "secrets/readme.md", "keys.py", "key.ts", "token.ts", "tokens.json", "database.py", "db.py",
    "db.ts", "schema.sql", "id_rsa.pub", "id_rsa_parser.py", "certificates.md", "check_secrets.py", "locales/en/auth.json",
    ".env.dist", "design-tokens.json", "tokens/colors.json", "design.tokens.json", "tokenizer.json", "tokenizer_config.json",
    "special_tokens_map.json", "token_counts.json", "credential-provider/package.json", "credentials/package.json",
    "secrets/__init__.py", "secrets/Makefile", "secrets/.gitignore", "templates/password_reset_subject.txt",
    "locales/en/forgot-password.json", "locales/en/passwords.json", "password-reset/copy.json", "secret.schema.json",
    "external-secrets.yaml", ".github/workflows/rotate-secrets.yml", "app-secrets.example.yaml", "docs/api-keys.md",
    "docs/guide/secrets.md", "password-hashing.md", "rotating-api-keys.md", "environment.yml", "environment.prod.ts",
    "env/readme.md", "seed_data.sql", "test-data.sql", "data/tokens.csv", "docker-compose.yml", "config/database.yml",
    "application.properties", "account-recovery.txt",
    "appsettings.json", "secretary.txt", "passwordless.json", "keyboard.json", "backup.py", "migrations/0001_tokens.sql",
    "child_env.py", "history.py", "git.py", ".envoy.yaml", "service-account.yaml", "password_reset.html",
]


@pytest.mark.parametrize("name", PRIVATE)
def test_private_file_is_neither_read_nor_searched(workspace, name):
    put(workspace, name)
    for answer in (read(name), search(), search(name)):
        assert INSIDE not in answer
    assert "private" in read(name) and "Ask the user" in read(name)
    assert "private" in search(name)


@pytest.mark.parametrize("name", ORDINARY)
def test_ordinary_file_stays_readable(workspace, name):
    put(workspace, name)
    assert INSIDE in read(name) and INSIDE in search()
    assert "private" not in search()


def test_a_private_file_is_found_under_every_spelling_of_its_path(workspace):
    put(workspace, ".env")
    (workspace / "sub").mkdir()
    for path in ("./.env", "sub/../.env", workspace / ".env", ".//.env"):
        assert "private" in read(path) and INSIDE not in read(path)


def test_symbolic_links_do_not_change_what_is_private(workspace):
    put(workspace, ".env")
    put(workspace, ".git/config")
    put(workspace, "plain.txt")
    link(os.symlink, ".env", workspace / "notes.txt")
    link(os.symlink, "notes.txt", workspace / "again.txt")
    link(os.symlink, ".git", workspace / "folder", target_is_directory=True)
    link(os.symlink, "plain.txt", workspace / "id_rsa")
    link(os.symlink, "id_rsa", workspace / "other.txt")
    for name in ("notes.txt", "again.txt", "folder/config", "id_rsa", "other.txt"):
        assert "private" in read(name) and INSIDE not in read(name), name
        assert INSIDE not in search(name), name
    assert "private" in tools.list_workspace_directory.invoke({"path": "folder"})
    assert INSIDE in read("plain.txt")


def test_hard_links_to_private_files_are_private_and_others_are_not(workspace):
    put(workspace, "deep/.env")
    put(workspace, "plain.txt", "ordinary")
    link(os.link, workspace / "deep/.env", workspace / "notes.txt")
    link(os.link, workspace / "deep/.env", workspace / ".env.example")
    link(os.link, workspace / "plain.txt", workspace / "same.txt")
    for name in ("notes.txt", ".env.example"):
        assert "private" in read(name) and INSIDE not in read(name)
    assert INSIDE not in search()
    assert "ordinary" in read("same.txt") and "same.txt:2: ordinary" in search(query="ordinary")


def test_hard_link_that_cannot_be_checked_is_not_read(workspace, monkeypatch):
    put(workspace, "plain.txt")
    link(os.link, workspace / "plain.txt", workspace / "same.txt")
    monkeypatch.setattr(private_files, "MAX_ENTRIES", 1)
    assert "private" in read("same.txt") and INSIDE not in read("same.txt")


@pytest.mark.parametrize("start", ["-----BEGIN PRIVATE KEY-----", "-----BEGIN OPENSSH PRIVATE KEY-----",
                                   "-----BEGIN PGP PRIVATE KEY BLOCK-----", "SQLite format 3\0"])
def test_keys_and_databases_are_recognised_by_how_they_begin(workspace, start):
    (workspace / "notes.txt").write_text(f"{start}\n{INSIDE}\n")
    assert "private" in read("notes.txt") and INSIDE not in read("notes.txt") + search()
    put(workspace, "docs.md", f"A key file begins with {start.rstrip(chr(0))} {INSIDE}")
    assert "docs.md:2" in search()


@pytest.mark.parametrize("content", [
    "\ufeff-----BEGIN PRIVATE KEY-----\n", "Bag Attributes\n  name: x\n-----BEGIN RSA PRIVATE KEY-----\nabcdefgh12345678\n",
    "key: |\n  -----BEGIN EC PRIVATE KEY-----\n  abcdefgh12345678\n", "PuTTY-User-Key-File-3: ssh-ed25519\n",
    "# created: today\nAGE-SECRET-KEY-1INVENTED\n",
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be"])
def test_a_key_is_recognised_in_other_encodings_and_after_other_text(workspace, content, encoding):
    (workspace / "notes.txt").write_bytes(f"{content}{INSIDE}\n".encode(encoding))
    assert "private" in read("notes.txt") and "notes.txt" in search().splitlines()[0]


KEY_START = "-----BEGIN PRIVATE KEY-----"


@pytest.mark.parametrize("text", [
    json.dumps({"type": "service_account", "private_key": f"{KEY_START}\n{'A' * 64}\n"}),
    json.dumps({"type": "service_account", "private_key": f"{KEY_START}\n{'A' * 64}\n"}, indent=2),
    json.dumps(json.dumps({"private_key": f"{KEY_START}\r\n{'A' * 64}\n"})),
    f'KEY = """{KEY_START}\n{"A" * 64}\n"""',
])
def test_a_key_inside_a_value_is_recognised(workspace, text):
    put(workspace, "myproj-1a2b3c4d5e6f.json", f"{text}\n{INSIDE}")
    assert "private" in read("myproj-1a2b3c4d5e6f.json") and INSIDE not in read("myproj-1a2b3c4d5e6f.json") + search()


@pytest.mark.parametrize("kind", ["w", "w:gz", "w:bz2", "w:xz", "zip", "stored zip"])
def test_archives_are_not_read_as_text(workspace, kind):
    source = put(workspace, ".env")
    if "zip" in kind:
        with zipfile.ZipFile(workspace / "copy.txt", "w", zipfile.ZIP_DEFLATED if kind == "zip" else zipfile.ZIP_STORED) as z:
            z.write(source, "notes.txt")
    else:
        with tarfile.open(workspace / "copy.txt", kind) as t:
            t.add(source, "notes.txt")
    assert "not a text file" in read("copy.txt")
    assert INSIDE not in read("copy.txt") + search() and "copy.txt" not in search()


def test_text_in_other_encodings_stays_readable(workspace):
    (workspace / "wide.txt").write_bytes("plain text\n".encode("utf-16"))
    (workspace / "old.txt").write_bytes("caf\u00e9 plain\n".encode("latin-1"))
    (workspace / "empty.txt").write_bytes(b"")
    assert "not a text file" not in read("wide.txt") + read("empty.txt") and "plain" in read("old.txt")


def test_text_about_keys_stays_readable(workspace):
    put(workspace, "guide.md", f"```\n-----BEGIN PRIVATE KEY-----\n...\n```\n{INSIDE}")
    put(workspace, "sample.json", json.dumps({"private_key": f"{KEY_START}\n...\n", "note": INSIDE}))
    assert INSIDE in read("sample.json")
    put(workspace, "parser.py", f'START = "-----BEGIN PRIVATE KEY-----"  # {INSIDE}')
    assert INSIDE in read("guide.md") and INSIDE in read("parser.py")


@pytest.mark.parametrize("target", ["private", "outside"])
@pytest.mark.parametrize("put_back", [True, False])
def test_file_replaced_by_a_link_before_it_is_opened_is_not_read(workspace, tmp_path, monkeypatch, target, put_back):
    plain = put(workspace, "plain.txt", "ordinary")
    other = put(workspace, ".env") if target == "private" else put(tmp_path, "elsewhere.txt")
    link(os.symlink, other, workspace / "probe")
    (workspace / "probe").unlink()
    real, swapped = Path.open, []

    def swap_and_open(path, *args, **kwargs):
        if path.name != "plain.txt" or swapped:
            return real(path, *args, **kwargs)
        swapped.append(plain.rename(workspace / "aside"))
        plain.symlink_to(other)
        handle = real(path, *args, **kwargs)
        if put_back:
            plain.unlink()
            (workspace / "aside").rename(plain)
        return handle

    monkeypatch.setattr(Path, "open", swap_and_open)
    assert INSIDE not in read("plain.txt") and swapped


def test_a_name_in_other_letter_case_is_checked_as_it_is_stored(workspace):
    put(workspace, "appSecrets.json")
    if not (workspace / "appsecrets.json").exists():
        pytest.skip("This disk tells upper and lower case apart")
    assert "private" in read("appsecrets.json") and INSIDE not in read("appsecrets.json")


def test_search_names_the_private_files_it_left_out(workspace):
    put(workspace, "a.py")
    put(workspace, "conf/.env")
    assert "a.py:2" in search() and "conf/.env" in search()
    nothing = search(query="absent")
    assert "No matches found" in nothing and "conf/.env" in nothing


def test_private_folder_is_not_listed(workspace):
    put(workspace, ".git/invented-branch")
    put(workspace, ".ssh/invented-host")
    for name in (".git", ".ssh"):
        answer = tools.list_workspace_directory.invoke({"path": name})
        assert "private" in answer and "invented" not in answer


@pytest.mark.parametrize("decision", ["approve", "reject", "modify", "changed meanwhile"])
@pytest.mark.parametrize("mode", ["write", "append"])
def test_edit_of_a_private_file_shows_its_old_content_to_the_user_only(chat, model, workspace, mode, decision):
    path = put(workspace, ".env")
    model.script = [[edit("c1", ".env", "NEW=1\n", mode=mode)], "done"]
    card = chat.card()
    if mode == "write":
        assert f"-{INSIDE}" in card["diff"]  # The user sees what would be lost.
    if decision == "changed meanwhile":
        path.write_text(f"{INSIDE} later", encoding="utf-8")
        response = chat.decide(card)
    elif decision == "modify":
        response = chat.decide(card, "modify", modifiedParams={"path": ".env", "content": "NEW=2\n", "mode": mode})
    else:
        response = chat.decide(card, decision)
    assert pick(parse(response), "action_result")
    assert len(model.seen) == 2
    assert not any(INSIDE in str(messages) for messages in model.seen)


# --- What a command gets from the backend ---

def test_a_command_gets_none_of_the_backends_settings(workspace, monkeypatch):
    for name in ("SECRET_KEY", "GROQ_API_KEY", "DATABASE_URL", "A_SETTING_ADDED_LATER"):
        monkeypatch.setenv(name, INSIDE)
    done = run_command(f'"{sys.executable}" -c "import os; print(dict(os.environ))"', str(workspace), 20)
    assert done.returncode == 0 and "PATH" in done.stdout and INSIDE not in done.stdout


@pytest.mark.parametrize("program", ["python", "node", "npm", "git", "uv"])
def test_developer_programs_start(workspace, program):
    if program == "python":
        program = f'"{sys.executable}"'
    elif not shutil.which(program):
        pytest.skip(f"{program} is not installed")
    done = run_command(f"{program} --version", str(workspace), 30)
    assert done.returncode == 0 and done.stdout.strip(), done.stderr


def test_git_can_commit_in_the_workspace(workspace):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    put(workspace, "a.txt")
    done = run_command("git init -q . && git add a.txt && git -c user.name=Test -c user.email=test@example.com "
                       "-c commit.gpgsign=false commit -qm first && git log --oneline", str(workspace), 30)
    assert done.returncode == 0 and "first" in done.stdout, done.stderr


# --- The time limit ---

@pytest.fixture
def used(monkeypatch):
    """Records the limit that a command is really run with."""
    limits = []

    def record(command, cwd, timeout, stopped):
        limits.append(timeout)
        return CommandResult(0, "out", "", None, False, False)

    monkeypatch.setattr(tools, "run_command", record)
    monkeypatch.delenv("GPTCRAFT_COMMAND_TIMEOUT", raising=False)
    return limits


def configure(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("GPTCRAFT_COMMAND_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("GPTCRAFT_COMMAND_TIMEOUT", value)


@pytest.mark.parametrize("configured,asked,expected", [
    (None, None, 30), (None, 600, 30), (None, 10, 10), (None, 0, 30), (None, -5, 30), (None, 2**60, 30),
    ("45", None, 45), ("45", 600, 45), ("45", 30, 30), ("5", None, 5), ("5", 30, 5), (" 45 ", None, 45),
    ("", None, 30), ("0", None, 30), ("-1", 600, 30), ("abc", 600, 30), ("inf", 600, 30), ("nan", None, 30),
    ("1.5", None, 30), ("9" * 5000, 20, 20),
    ("9999", 9999, 60),  # A reply, and with it its command, ends after generation_timeout_seconds.
])
def test_the_card_shows_the_limit_that_is_used(chat, model, workspace, monkeypatch, used, configured, asked, expected):
    configure(monkeypatch, configured)
    monkeypatch.setattr(get_settings(), "generation_timeout_seconds", 60)
    args = {} if asked is None else {"timeout": asked}
    model.script = [[call("c1", "run_terminal_command", command="echo hi", **args)], "done"]
    card = chat.card()
    assert card["parameters"] == {"command": "echo hi", **({} if expected == 30 else {"timeout": expected})}
    chat.decide(card)
    assert used == [expected]


@pytest.mark.parametrize("shown,later,expected", [("45", "10", 10), ("45", None, 30), (None, "45", 30), (None, "5", 5), ("10", "45", 10)])
@pytest.mark.parametrize("decision", ["approve", "modify"])
def test_the_stricter_of_the_shown_and_the_current_limit_applies(
        chat, model, workspace, monkeypatch, used, shown, later, expected, decision):
    configure(monkeypatch, shown)
    model.script = [[call("c1", "run_terminal_command", command="echo hi")], "done"]
    card = chat.card()
    configure(monkeypatch, later)
    response = chat.decide(card, decision, **({"modifiedParams": {"command": "echo changed"}} if decision == "modify" else {}))
    assert used == [expected]
    [result] = pick(parse(response), "action_result")
    assert result["status"] == "completed"
    was_lowered = expected != int(shown or 30)
    assert (f"time limit was {expected} seconds" in result["output"]) == was_lowered


@pytest.mark.parametrize("limit,expected", [(5, [5]), (45, [45]), (46, []), (0, []), (True, []), ("20", []), (None, []), (1.5, [])])
def test_a_limit_changed_by_the_user_is_used_or_refused(chat, model, workspace, monkeypatch, used, limit, expected):
    configure(monkeypatch, "45")
    model.script = [[call("c1", "run_terminal_command", command="echo hi")], "done"]
    [result] = pick(parse(chat.decide(chat.card(), "modify", modifiedParams={"timeout": limit})), "action_result")
    assert used == expected
    assert result["status"] == ("completed" if expected else "failed")


@pytest.mark.parametrize("decision", ["approve", "modify"])
@pytest.mark.parametrize("owner,asked,limit", [(None, None, 30), (None, 10, 10), ("5", None, 5), ("45", 40, 40)])
def test_a_request_stored_without_its_limit_is_shown_again_with_it(
        chat, model, workspace, monkeypatch, used, owner, asked, limit, decision):
    configure(monkeypatch, owner)
    args = {} if asked is None else {"timeout": asked}
    model.script = [[call("c1", "run_terminal_command", command="echo hi", **args)], "done"]
    real = tools.interrupt
    with monkeypatch.context() as earlier:
        earlier.setattr(tools, "interrupt", lambda payload: real(
            {**{k: v for k, v in payload.items() if k != "shownFile"}, "parameters": {"command": "echo hi"}}))
        old = chat.card()
    changes = {"modifiedParams": {"command": "echo changed"}} if decision == "modify" else {}
    [card] = pick(parse(chat.decide(old, decision, **changes)), "approval_required")
    command = "echo changed" if changes else "echo hi"
    assert used == [] and card["actionId"] != old["actionId"]
    assert card["parameters"] == {"command": command, **({} if limit == 30 else {"timeout": limit})}
    assert chat.pending()["parameters"] == card["parameters"]
    [result] = pick(parse(chat.decide(card)), "action_result")
    assert used == [limit] and result["status"] == "completed"


def test_a_request_stored_without_its_limit_can_be_rejected_at_once(chat, model, workspace, monkeypatch, used):
    model.script = [[call("c1", "run_terminal_command", command="echo hi")], "done"]
    real = tools.interrupt
    with monkeypatch.context() as earlier:
        earlier.setattr(tools, "interrupt", lambda payload: real({k: v for k, v in payload.items() if k != "shownFile"}))
        old = chat.card()
    events = parse(chat.decide(old, "reject"))
    assert pick(events, "action_result")[0]["status"] == "rejected" and not pick(events, "approval_required") and used == []
