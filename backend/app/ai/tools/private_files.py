"""Which files the automatic tools keep from the model.

The read tools run without approval, and what they return goes to the model. A document may
contain instructions aimed at the model, so files that normally hold secrets must not be
within its reach unless the user decides so. This is the only place with that rule.

Names decide, because most secrets cannot be recognised by their content. Three rules:
known names (FILES), known places (PLACES), and data or text files that are named after
secrets (_named_after_secrets). Source files about secrets, such as credentials.py, stay
readable. A hard link from outside the workspace cannot be traced to its other name.

Readable on purpose, although they can hold a secret: docker-compose.yml, config/database.yml,
application.properties, appsettings.json, settings.py, config.json, .gitconfig and shell
start-up files. They are ordinary parts of a project that are normally shared, with the secrets
kept elsewhere, and the assistant could hardly help with a project without them. The same is
true of pages in a docs folder. Files that are not text, such as archives, are never read.
"""
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import BinaryIO, Iterator, Optional

DATA = (r"(jsonc?|json5|ya?ml|toml|ini|cfg|conf(ig)?|properties|plist|xcconfig|xml|[ct]sv|te?xt|lst|list|env|tfvars"
        r"|pickle|pkl)")
STAGE = r"(local|prod(uction)?|dev(elopment)?|stag(e|ing)|test(ing)?|qa|live)"

# (what it is, names), compared with the whole file name in lower case.
FILES = [(reason, re.compile(pattern)) for reason, pattern in (
    ("environment settings", r"\.env(\d*|[._ -].*)|.*\.env|\.envrc(\..*)?|\.flaskenv|\.dev\.vars(\..*)?"
                             rf"|env|env\.({STAGE}|txt|sh|jsonc?|ya?ml|toml|ini|cfg)|\.environment|environment\.{STAGE}"),
    ("a private key or certificate",
     r".*\.(pem|key|p8|p12|pfx|pkcs12|p7b|p7c|der|crt|cer|jks|jceks|keystore|truststore|bks|ppk|kdbx?|keytab|ovpn"
     r"|gpg|pgp|mobileprovision|keychain(-db)?)|id_(rsa|dsa|ecdsa|ed25519)[\w-]*|ssh_host_\w+_key"),
    ("credentials",
     r"rootkey\.csv|wallet\.dat|claude_desktop_config\.json|.*\.har"
     r"|[._]netrc|\.npmrc|\.yarnrc(\.yml)?|\.pypirc|pip\.conf|\.pgpass|pgpass\.conf|\.my\.cnf|\.mylogin\.cnf"
     r"|\.htpasswd|\.dockercfg|\.dockerconfigjson|\.s3cfg|\.boto|\.terraformrc|terraform\.rc|\.vault[_-]pass"
     r"|(.*\.)?kubeconfig|rclone\.conf|local\.settings\.json|wp-config\.php|.*\.tfstate|.*\.tfvars(\.json)?"
     rf"|appsettings\.{STAGE}\.json|\.?mcp(_servers)?\.json|\.claude\.json|\.curlrc|\.wgetrc|\.msmtprc|\.smbcredentials"
     r"|\.databrickscfg|kaggle\.json|ngrok\.yml|key(store)?\.properties|cookies(\.txt)?|logins\.json"
     r"|(.*[._-])?service[_-]?account([_-]?keys?)?([._-].*)?\.json|.*firebase-adminsdk.*\.json"
     r"|msal_token_cache\.\w+|\..+_history"),
    ("a database",
     r"(.*[._-])?(dump|backup)\.sql|(?!.*(seed|test|sample|example|demo|mock|fixture))(.*[._-])?data\.sql|.*\.dump|.*\.(db|db3|sqlite|sqlite3|sqlitedb|s3db|sl3|duckdb|mdb|accdb|mdf|ldf|rdb|realm|ibd|myd)"
     r"([.-](wal|shm|journal|migrate|lock))?"),
)]

# (what it is, places), searched in the path below the workspace. Folders end with "/".
PLACES = [(reason, re.compile(pattern)) for reason, pattern in (
    ("Git's own data", r"(^|/)\.git(/|$)|\.git/(config|head|\w+_head|packed-refs|(hooks|info|logs|objects|refs"
                       r"|worktrees|modules)/)"),
    ("environment settings", r"(^|/)\.envs?/"),
    ("credentials",
     r"(^|/)(\.(ssh|gnupg|password-store|kube|oci|terraform\.d|hg)/|\.config/(gcloud|gh|op|rclone)/"
     r"|\.aws/(config$|sso/|cli/)|\.docker/config\.json$|\.m2/settings|\.gradle/gradle\.properties$"
     r"|\.bundle/config$|\.idea/datasources|\.(composer|codex)/auth\.json$)|^auth\.json$"),
)]

# Compared with the words of a name: "prod-secrets.json" and "prodSecrets.json" are "prod secrets".
SECRET = (r"(client )?secrets?( keys?)?|credentials?|creds|passwords?|passwd|passphrases?|pass phrases?|privkey"
          r"|(recovery|backup) codes?|seed phrases?"
          r"|(api|access|private|auth|signing|encryption|master|root|aws|ssh) ?keys?"
          r"|(api|access|auth|oauth|refresh|session|bearer|id) ?tokens?")
SECRET_WORDS = re.compile(rf"\b({SECRET})\b")
ONLY_SECRETS = re.compile(rf"({STAGE} |app |my )?({SECRET})( {STAGE})?")
# Other files with tokens in their name are often about design or language models, for example
# tokens.json and token_counts.json. Only a name that ends with the word counts here.
TOKEN = re.compile(r"(.* )?token")
TOKENS_AS_TEXT = re.compile(r"(.* )?tokens?")
# These words say that the file is about secrets and does not hold them.
ABOUT = re.compile(r"\b(reset|forgot(ten)?|changed?|recovery(?! codes?)|policy|rules|strength|schema|external|sealed"
                   r"|design|theme|colou?rs?)\b")
ORDINARY_PLACES = re.compile(r"(^|/)(\.github|locales?|i18n|lang|translations|schemas?)/")
DOCUMENT = re.compile(r"md|markdown|rst|adoc|org")
DOCUMENTATION = re.compile(r"(^|/)(docs?|documentation|website|guides?)/")
PROJECT_FILES = re.compile(
    r"(package(-lock)?|project|tsconfig.*|composer|deno|biome)\.jsonc?|(pyproject|cargo)\.toml|(chart|kustomization)\.yaml"
    r"|cmakelists\.txt|requirements.*\.txt|(makefile|dockerfile|license|readme|codeowners)(\..*)?"
    r"|\.(git(ignore|keep|attributes)|dockerignore|npmignore|editorconfig)")

# The name says that it is a template: .env.example, example.env, credentials.sample.json. Also .env.dist,
# which some frameworks commit as the list of settings to fill in.
EXAMPLE = r"(example|sample|template|tmpl|tpl|dist)"
TEMPLATE = re.compile(rf"(.*[._-])?{EXAMPLE}(\.(env|tfvars|{DATA}))?")

# A key at the start of the file, on a line of its own, or inside a value such as the
# "private_key" of a JSON file. The last two need key data after the marker, because source
# code and documents mention the marker alone.
KEY = re.compile(rb"\s*(-----BEGIN [A-Z0-9 ]*PRIVATE KEY|PuTTY-User-Key-File-)"
                 rb"|(?s:.*?)\n[ \t]*(-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----[ \t\r]*\n[ \t]*([A-Za-z0-9+/=]{8}|[\w-]+: )"
                 rb"|AGE-SECRET-KEY-1)"
                 rb"|(?s:.*?)-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----(\\+[rn]|\s)*[A-Za-z0-9+/=]{20}")
# Compressed files and archives that may have no zero byte near their start.
PACKED = re.compile(rb"\x1f\x8b|BZh|\xfd7zXZ|\x28\xb5\x2f\xfd|7z\xbc\xaf|Rar!|PK[\x03\x05]|!<arch>|%PDF-")
CHECKED_START = 16 * 1024

MAX_ENTRIES = 50_000
NOT_SCANNED = {"node_modules", ".venv", "venv", "__pycache__", "objects"}


class PrivateFile(Exception):
    """The file is kept from the model. The text says why."""


def private_message(path: str, reason: object) -> str:
    return (f"Error: '{path}' is private ({reason}), because such files normally hold secrets. "
            "Its contents were not read. Ask the user if you need something from it.")


def _plain(name: str) -> str:
    """One spelling for all names that a file system may treat as the same."""
    name = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", name).casefold())
    return "".join(c for c in name if unicodedata.category(c) != "Cf").rstrip(". ")


def _names(name: str) -> Iterator[str]:
    """The name, and the names it was probably copied from: backups and editor files."""
    yield name
    yield name.partition(":")[0]  # Windows: a named stream of the file.
    yield name.removesuffix(".txt")  # Added by editors and mail programs.
    if swap := re.fullmatch(r"\.(.+)\.sw[a-p]", name):
        yield swap[1]
    copied = r"([._ -](bak|backup|old|orig|save|copy|tmp)| copy \d+| \(\d+\)|\.\d+)"
    yield re.sub(rf"^\.?#|(~|#|{copied})+$", "", name)
    yield re.sub(rf"{copied}+(?=\.\w+$)", "", name)


def _words(name: str) -> str:
    """The words of a name, for example "api key json" for apiKey.json."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", unicodedata.normalize("NFKC", name))
    return " ".join(re.findall(r"[^\W\d_]+", _plain(name)))


def _named_after_secrets(parts: list[str], names: set[str]) -> bool:
    """Whether a data or text file has a name, or is in a folder, that promises secrets."""
    if ORDINARY_PLACES.search(_plain("/".join(parts))) or any(PROJECT_FILES.fullmatch(name) for name in names):
        return False
    endings = {name.lstrip(".").rpartition(".")[::2] for name in names}
    # Without an ending, or with one that only says where it is used: "secrets", "secrets.prod".
    bare = any(not stem or re.fullmatch(STAGE, ending) for stem, ending in endings)
    if any(DOCUMENT.fullmatch(ending) for _, ending in endings):
        # Many documents are about secrets. A list of them has no other word in its name.
        return (not DOCUMENTATION.search(_plain("/".join(parts)))
                and bool(ONLY_SECRETS.fullmatch(_words(parts[-1].rpartition(".")[0]))))
    if not bare and not any(re.fullmatch(DATA, ending) for _, ending in endings):
        return False
    if any(ONLY_SECRETS.fullmatch(_words(folder)) for folder in parts[:-1]):
        return True
    words = _words(parts[-1])
    if ABOUT.search(words):
        return False
    if SECRET_WORDS.search(words):
        return True
    subject = re.sub(rf"( ({DATA}|{STAGE}|bak|old|backup|copy))+$", "", words)
    is_text = bare or any(ending in ("txt", "text") for _, ending in endings)
    return bool((TOKENS_AS_TEXT if is_text else TOKEN).fullmatch(subject))


def _reason(relative: str, is_folder: bool) -> Optional[str]:
    parts = [_plain(part) for part in relative.split("/")]
    place = "/".join(parts) + ("/" if is_folder else "")
    for reason, pattern in PLACES:
        if pattern.search(place):
            return reason
    if is_folder:
        return None
    names = set(_names(parts[-1]))
    for name in names:
        for reason, pattern in FILES:
            may_be_template = reason in ("environment settings", "credentials")
            if pattern.fullmatch(name) and not (may_be_template and TEMPLATE.fullmatch(name)):
                return reason
    if not TEMPLATE.fullmatch(parts[-1]) and _named_after_secrets(relative.split("/"), names):
        return "credentials"
    return None


def _steps(path: Path) -> Iterator[Path]:
    """The path as given, each link it leads through, and where it ends."""
    step = Path(os.path.normpath(path))
    yield step
    for _ in range(40):
        try:
            step = Path(os.path.normpath(step.parent / os.readlink(step)))
        except OSError:
            break  # Not a link.
        yield step
    yield path.resolve()


def private_reason(path: Path, root: Path) -> Optional[str]:
    """Say what a private file or folder normally holds. None if it is not private."""
    is_folder = path.is_dir()
    for step in _steps(path):
        relative = step.relative_to(root).as_posix() if step.is_relative_to(root) else step.name
        if relative != "." and (reason := _reason(relative, is_folder)):
            return reason
    return None


def _stored_name(handle: BinaryIO, path: Path) -> Path:
    """The path as the disk has it. Only a Mac needs this: it opens Secrets.txt as secrets.txt,
    and resolve() keeps the letters that were asked for. Windows resolves them."""
    if sys.platform != "darwin":
        return path
    import fcntl
    try:
        return Path(os.fsdecode(fcntl.fcntl(handle, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0")))
    except OSError:
        return path


def _holds_key_or_database(start: bytes) -> bool:
    if start.startswith(b"SQLite format 3\0"):
        return True
    # Without zero bytes and byte order marks, UTF-16 reads like plain text.
    return bool(KEY.match(re.sub(rb"^(\xef\xbb\xbf|\xff\xfe|\xfe\xff)+", b"", start.replace(b"\0", b""))))


def _is_text(start: bytes) -> bool:
    is_utf16 = start.startswith((b"\xff\xfe", b"\xfe\xff"))
    return is_utf16 or not (b"\0" in start or PACKED.match(start))


class ReadableFiles:
    """Opens files of the workspace for the model, and refuses private ones."""

    def __init__(self, root: Path):
        self._root = root
        self._private: Optional[set[tuple[int, int]]] = None
        self._complete = True

    def open(self, path: Path) -> BinaryIO:
        # Open first and check what was opened: a name can lead to another file a moment later.
        handle = path.open("rb")
        try:
            found = os.fstat(handle.fileno())
            place = path.resolve()
            if not place.is_relative_to(self._root) or not os.path.samestat(found, os.lstat(place)):
                raise OSError("It was replaced while it was being opened")
            below = place.relative_to(self._root).parts
            stored = "/".join(_stored_name(handle, place).parts[-len(below):])
            if reason := (_reason("/".join(below), False) or _reason(stored, False)
                          or private_reason(path, self._root)):
                raise PrivateFile(reason)
            if found.st_nlink > 1:
                self._check_other_names((found.st_dev, found.st_ino))
            start = handle.read(CHECKED_START)
            if _holds_key_or_database(start):
                raise PrivateFile("a private key or a database")
            if not _is_text(start):
                raise OSError("It is not a text file")
            handle.seek(0)
        except BaseException:
            handle.close()
            raise
        return handle

    def _check_other_names(self, file: tuple[int, int]) -> None:
        if self._private is None:
            self._private = set(self._find_private())
        if file in self._private:
            raise PrivateFile("the same content as a private file")
        if not self._complete:
            raise PrivateFile("content shared with another file, which could not be checked")

    def _find_private(self) -> Iterator[tuple[int, int]]:
        folders, visited = [self._root], 0
        while folders:
            try:
                entries = list(os.scandir(folders.pop()))
            except OSError:
                continue
            for entry in entries:
                visited += 1
                if visited > MAX_ENTRIES:
                    self._complete = False
                    return
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in NOT_SCANNED:
                            folders.append(Path(entry.path))
                    elif _reason(Path(entry.path).relative_to(self._root).as_posix(), False):
                        found = os.stat(entry.path)
                        yield found.st_dev, found.st_ino
                except OSError:
                    continue  # A link that leads nowhere, or a file that has just gone.
