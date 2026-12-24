"""Which files the automatic tools keep from the model.

The read tools run without approval, and what they return goes to the model. A document may
contain instructions aimed at the model, so files that normally hold secrets must not be
within its reach unless the user decides so. This is the only place with that rule.

Names decide, because a secret cannot be recognised reliably by its content. Source files
that are merely about secrets, such as credentials.py, stay readable. A hard link from
outside the workspace cannot be traced to its other name.
"""
import os
import re
import unicodedata
from pathlib import Path
from typing import BinaryIO, Iterator, Optional

DATA = r"(json|ya?ml|toml|ini|cfg|conf|properties|xml|csv|txt)"

# (what it is, names), compared with the whole file name in lower case.
FILES = [(reason, re.compile(pattern)) for reason, pattern in (
    ("environment settings", r"\.env(\d*|[._ -].*)|.*\.env|\.envrc(\..*)?|\.flaskenv|\.dev\.vars(\..*)?"),
    ("a private key or certificate",
     r".*\.(pem|key|p8|p12|pfx|pkcs12|p7b|p7c|der|crt|cer|jks|jceks|keystore|truststore|bks|ppk|kdbx?|keytab|ovpn"
     r"|gpg|pgp|mobileprovision|keychain(-db)?)|id_(rsa|dsa|ecdsa|ed25519)[\w-]*|ssh_host_\w+_key"),
    ("credentials",
     rf"(.*[._-])?credentials?(\.[\w-]+)*\.{DATA}|(.*[._-])?credentials?|\.?secrets?((\.[\w-]+)*\.{DATA})?"
     r"|[._]netrc|\.npmrc|\.pypirc|\.pgpass|pgpass\.conf|\.my\.cnf|\.mylogin\.cnf|\.htpasswd|\.dockercfg"
     r"|\.dockerconfigjson|\.s3cfg|\.boto|\.terraformrc|terraform\.rc|credentials\.tfrc\.json|\.vault-token"
     r"|\.vault[_-]pass(word)?(\.txt)?|(.*\.)?kubeconfig|rclone\.conf|local\.settings\.json|wp-config\.php"
     r"|.*\.tfstate|.*\.tfvars(\.json)?|client_?secrets?([._-].*)?\.json|token\.(json|pickle)"
     r"|(.*[._-])?service[_-]?account([_-]?keys?)?([._-].*)?\.json|.*firebase-adminsdk.*\.json"
     r"|msal_token_cache\.\w+|accesstokens\.json|\..+_history"),
    ("a database",
     r".*\.(db|db3|sqlite|sqlite3|sqlitedb|s3db|sl3|duckdb|mdb|accdb|mdf|ldf|rdb|realm|ibd|myd)"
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
     r"|\.bundle/config$|\.(composer|codex)/auth\.json$)|^auth\.json$"),
)]

# The name says that it is a template: .env.example, example.env, credentials.sample.json.
EXAMPLE = r"(example|sample|template|tmpl|tpl|dist)"
TEMPLATE = re.compile(rf"(.*[._-])?{EXAMPLE}(\.(env|tfvars|{DATA}))?")

KEY_OR_DATABASE = re.compile(rb"\s*-----BEGIN [A-Z0-9 ]*PRIVATE KEY|SQLite format 3\0")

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
    if swap := re.fullmatch(r"\.(.+)\.sw[a-p]", name):
        yield swap[1]
    copied = r"([._ -](bak|backup|old|orig|save|copy|tmp)| copy \d+| \(\d+\)|\.\d+)"
    yield re.sub(rf"^\.?#|(~|#|{copied})+$", "", name)
    yield re.sub(rf"{copied}+(?=\.\w+$)", "", name)


def _reason(relative: str, is_folder: bool) -> Optional[str]:
    parts = [_plain(part) for part in relative.split("/")]
    place = "/".join(parts) + ("/" if is_folder else "")
    for reason, pattern in PLACES:
        if pattern.search(place):
            return reason
    if is_folder:
        return None
    for name in _names(parts[-1]):
        for reason, pattern in FILES:
            may_be_template = reason in ("environment settings", "credentials")
            if pattern.fullmatch(name) and not (may_be_template and TEMPLATE.fullmatch(name)):
                return reason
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


class ReadableFiles:
    """Opens files of the workspace for the model, and refuses private ones."""

    def __init__(self, root: Path):
        self._root = root
        self._private: Optional[set[tuple[int, int]]] = None
        self._complete = True

    def open(self, path: Path) -> BinaryIO:
        if reason := private_reason(path, self._root):
            raise PrivateFile(reason)
        handle = path.resolve().open("rb")
        try:
            # Ask the open file, so that the answer is about what will be read.
            found = os.fstat(handle.fileno())
            if found.st_nlink > 1:
                self._check_other_names((found.st_dev, found.st_ino))
            if KEY_OR_DATABASE.match(handle.read(100)):
                raise PrivateFile("a private key or a database")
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
