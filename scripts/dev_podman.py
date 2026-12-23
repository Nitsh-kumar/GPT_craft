"""Run the web app, its backend and PostgreSQL in podman for development.

  python scripts/dev_podman.py up       build and start everything, then print the addresses
  python scripts/dev_podman.py status   show what is running
  python scripts/dev_podman.py open     open the web app signed in to a throwaway account
  python scripts/dev_podman.py down     remove the containers, their data and the images built here
                                        (--keep-images makes the next start faster)

Use a model server on this computer (LM Studio, Ollama, llama-server, oMLX):
  python scripts/dev_podman.py up --llm-url http://127.0.0.1:1234/v1 --llm-model <name>

Free ports are chosen each time and are reachable from this computer only. Every
checkout gets its own set, and only containers this script created are touched.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from urllib.parse import urlsplit, urlunsplit

from _repo import ROOT, find_podman, use_utf8_output

LABEL = "in.gptcraft.dev-podman"
FILES = ROOT / "scripts" / "podman"
HOST = "host.containers.internal"
DEFAULT_NAME = "gptcraft-local-" + hashlib.sha256(str(ROOT).encode()).hexdigest()[:6]
# Never send requests for our own containers through a proxy.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# The web app does not start without these. Both are invented, and .invalid never leads anywhere.
WEB_SETTINGS = {"VITE_SUPABASE_URL": "https://supabase.invalid",
                "VITE_SUPABASE_ANON_KEY": "development-only-not-a-real-key"}


class Problem(Exception):
    """A message for the user."""


class Podman:
    def __init__(self, name):
        self.program = find_podman()
        if not self.program:
            raise Problem("Install podman first: https://podman.io")
        self.name = name
        if self.run("info", check=False).returncode:
            raise Problem("Podman is not running. On Mac and Windows run `podman machine start`.")

    def run(self, *args, check=True, env=None, show=False):
        result = subprocess.run([self.program, *args], env={**os.environ, **(env or {})},
                                stdin=subprocess.DEVNULL, stdout=None if show else subprocess.PIPE,
                                stderr=None if show else subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace")
        if check and result.returncode:
            raise Problem(f"podman {args[0]} failed. {(result.stderr or '').strip()}")
        return result

    def containers(self):
        """The containers of this set, found by our label and never by name alone."""
        found = json.loads(self.run("ps", "-a", "--filter", f"label={LABEL}={self.name}",
                                    "--format", "json").stdout or "[]")
        return [item for item in found if (item.get("Labels") or {}).get(LABEL) == self.name]

    def networks(self):
        found = json.loads(self.run("network", "ls", "--filter", f"label={LABEL}={self.name}",
                                    "--format", "json").stdout or "[]")
        return [item["name"] for item in found if (item.get("labels") or {}).get(LABEL) == self.name]

    def images(self):
        """The images built for this set. Downloaded base images never carry our label."""
        found = json.loads(self.run("images", "--filter", f"label={LABEL}={self.name}",
                                    "--format", "json").stdout or "[]")
        return [item for item in found if (item.get("Labels") or {}).get(LABEL) == self.name]

    def remove_images(self):
        """Remove our images. Returns (number removed, messages about those that are still needed)."""
        removed, messages, seen = 0, [], set()
        for item in self.images():
            if item["Id"] in seen:
                continue
            seen.add(item["Id"])
            names = item.get("Names") or []
            own = [name for name in names if name.startswith(f"localhost/{self.name}-")]
            # Somebody may have given the image a second name. Then only our name goes.
            for target in own if len(own) < len(names) else [item["Id"]]:
                result = self.run("rmi", target, check=False)
                if result.returncode:
                    messages.append(f"Kept image {target[:80]}: {(result.stderr or '').strip()}")
                else:
                    removed += 1
        return removed, messages

    def remove(self):
        """Remove the containers of this set, by id, together with their data."""
        ids = [item["Id"] for item in self.containers()]
        if ids:
            self.run("rm", "-f", "-v", *ids)
        for network in self.networks():
            self.run("network", "rm", network)
        return len(ids)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def address_for_container(url):
    """Inside a container, this computer has another name than localhost."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Problem("--llm-url must be a full address, such as http://127.0.0.1:1234/v1")
    if parts.username or parts.password:
        raise Problem("Pass a key with --llm-key-env, not inside the address.")
    if parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        return url
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit((parts.scheme, HOST + port, parts.path, parts.query, ""))


def answers(url):
    try:
        with OPENER.open(url, timeout=3) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def fetch(url):
    """Return (content type, text)."""
    with OPENER.open(url, timeout=30) as response:
        return response.headers.get_content_type(), response.read().decode("utf-8", "replace")


def is_address(value):
    try:
        parts = urlsplit(value)
        return parts.scheme in ("http", "https") and re.fullmatch(r"[\w.-]+", parts.hostname or "") is not None
    except ValueError:
        return False


def page_problems(url, get=fetch):
    """What can be known without a browser: our source files load, and the settings they use are present.

    The development server sends each source file separately, with the settings at the top.
    """
    problems, used, settings = [], set(), {}
    try:
        waiting = re.findall(r'<script[^>]*\ssrc="(/src/[^"]+)"', get(url + "/")[1])
    except (OSError, ValueError) as error:
        return [f"the page does not load ({error})"]
    if not waiting:
        return ["the page does not load the app"]
    seen = set(waiting)
    while waiting:
        path = waiting.pop()
        try:
            kind, text = get(url + path)
        except (OSError, ValueError) as error:
            problems.append(f"{path} does not load ({error})")
            continue
        if "javascript" not in kind:
            problems.append(f"{path} does not exist")
            continue
        used.update(re.findall(r"import\.meta\.env\.(VITE_\w+)", text))
        if served := re.search(r"import\.meta\.env = (?=\{)", text):
            settings.update(json.JSONDecoder().raw_decode(text, served.end())[0])
        new = set(re.findall(r'(?:\bfrom|\bimport)\s*\(?\s*"(/src/[^"]+)"', text)) - seen
        seen |= new
        waiting += sorted(new)
    for name in sorted(used):
        if not settings.get(name):
            problems.append(f"the setting {name} is missing")
        elif name.endswith("_URL") and not is_address(settings[name]):
            problems.append(f"the setting {name} is not a valid address")
    return problems


def wait_for(podman, what, ready, seconds, container):
    deadline = time.monotonic() + seconds
    while not ready():
        state = podman.run("inspect", "--format", "{{.State.Running}}", container, check=False).stdout.strip()
        if state != "true" or time.monotonic() > deadline:
            log = podman.run("logs", "--tail", "30", container, check=False)
            raise Problem(f"{what} did not start.\n{(log.stdout + log.stderr).strip()}")
        time.sleep(1)


def up(podman, args):
    name = podman.name
    if podman.containers():
        raise Problem(f"{name} already exists. Use `status` or `open`, or `down` first.")
    parts = {part: f"{name}-{part}" for part in ("db", "api", "web")}
    for container in parts.values():
        if podman.run("container", "exists", container, check=False).returncode == 0:
            raise Problem(f"A container named {container} exists and was not created by this script. Use --name.")
    if podman.run("network", "exists", name, check=False).returncode == 0 and name not in podman.networks():
        raise Problem(f"A network named {name} exists and was not created by this script. Use --name.")

    model = {}
    if args.llm_url:
        model = {"LOCAL_LLM_URL": address_for_container(args.llm_url), "LOCAL_LLM_MODEL": args.llm_model}
        if args.llm_key_env:
            if not os.environ.get(args.llm_key_env):
                raise Problem(f"The environment variable {args.llm_key_env} is not set.")
            model["LOCAL_LLM_KEY"] = os.environ[args.llm_key_env]

    print("Building. The first time takes a few minutes.", flush=True)
    images = {part: f"localhost/{name}-{part}" for part in ("api", "web")}
    common = ("build", "-q", "--ignorefile", str(FILES / "ignore"), "--label", f"{LABEL}={name}")
    podman.run(*common, "-f", str(FILES / "Api.Containerfile"), "--target", "local-model" if model else "api",
               "--build-context", f"scripts={FILES}", "-t", images["api"], str(ROOT / "backend"))
    podman.run(*common, "-f", str(FILES / "Web.Containerfile"), "-t", images["web"], str(ROOT / "frontend"))

    api_port, web_port = free_port(), free_port()
    while web_port == api_port:
        web_port = free_port()
    api_url, web_url = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{web_port}"
    password = secrets.token_hex(24)

    def start(part, image, environment, *options, command=()):
        # Values are passed by name, so they never appear in a command line.
        flags = [flag for key in environment for flag in ("--env", key)]
        podman.run("run", "-d", "--name", parts[part], "--network", name, "--network-alias", part,
                   "--label", f"{LABEL}={name}", *options, *flags, image, *command, env=environment)

    try:
        podman.run("network", "create", "--label", f"{LABEL}={name}", name)
        start("db", "docker.io/library/postgres:16-alpine",
              {"POSTGRES_USER": "gptcraft", "POSTGRES_PASSWORD": password, "POSTGRES_DB": "gptcraft"},
              "--memory", "384m")
        wait_for(podman, "PostgreSQL", lambda: podman.run(
            "exec", parts["db"], "pg_isready", "-q", "-h", "127.0.0.1", "-U", "gptcraft",
            check=False).returncode == 0, 90, parts["db"])
        start("api", images["api"],
              {"DATABASE_URL": f"postgresql://gptcraft:{password}@db:5432/gptcraft",
               "SECRET_KEY": secrets.token_hex(32), "FRONTEND_URL": web_url, **model},
              "--memory", "1g", "--publish", f"127.0.0.1:{api_port}:8000", "--label", f"{LABEL}.url={api_url}")
        start("web", images["web"], {"VITE_API_BASE_URL": api_url, "DISABLE_HMR": "true", **WEB_SETTINGS},
              "--memory", "1g", "--publish", f"127.0.0.1:{web_port}:3000", "--label", f"{LABEL}.url={web_url}")
        wait_for(podman, "The backend", lambda: answers(f"{api_url}/health"), 120, parts["api"])
        wait_for(podman, "The web app", lambda: answers(web_url), 120, parts["web"])
        if problems := page_problems(web_url):
            raise Problem("The web app answers but cannot work: " + "; ".join(problems))
    except BaseException:
        podman.remove()
        raise
    print(f"Web app: {web_url}\nBackend: {api_url}/health")
    if not model:
        print("No model is connected, so chat will report that. Add --llm-url to use one on this computer.")
    print("Checked: all parts answer, and the page's files and settings load. Not checked: the page in a browser.")
    print("Next: `open` signs you in with a throwaway account, `down` removes everything.")
    print("The sign-in and sign-up forms need Supabase, which is not part of this. Use `open` instead.")


def urls(podman):
    found = {}
    for item in podman.containers():
        part = item["Names"][0].rsplit("-", 1)[-1]
        found[part] = (item["State"], (item.get("Labels") or {}).get(f"{LABEL}.url", ""))
    return found


def status(podman, _):
    found = urls(podman)
    if not found:
        print(f"{podman.name} is not running.")
        return 1
    healthy = set(found) == {"db", "api", "web"}
    for part, (state, url) in sorted(found.items()):
        if state == "running" and url and not answers(f"{url}/health" if part == "api" else url):
            state = "running, but not answering"
        elif state == "running" and part == "web" and (problems := page_problems(url)):
            state = f"running, but cannot work: {'; '.join(problems)}"
        healthy &= state == "running"
        print(f"{part:4} {state:10} {url}".rstrip())
    if healthy:
        print("The page's files and settings load. It was not opened in a browser.")
    return 0 if healthy else 1


def open_app(podman, args):
    found = urls(podman)
    if not {"api", "web"} <= set(found):
        raise Problem("Start it first with `up`.")
    body = json.dumps({"name": "Tester", "email": f"tester-{secrets.token_hex(6)}@example.com",
                       "password": secrets.token_urlsafe(18)}).encode()
    request = urllib.request.Request(f"{found['api'][1]}/auth/register", body, {"Content-Type": "application/json"})
    try:
        with OPENER.open(request, timeout=20) as response:
            token = json.load(response)["accessToken"]
    except (OSError, ValueError, KeyError) as error:
        raise Problem(f"Could not create a throwaway account: {error}") from None
    link = f"{found['web'][1]}/auth-success#token={token}"
    if args.print or not webbrowser.open(link):
        print(link)


def down(podman, args):
    count = podman.remove()
    print(f"Removed {count} containers and their data." if count else f"{podman.name} is not running.")
    if not args.keep_images:
        removed, messages = podman.remove_images()
        print("\n".join([f"Removed {removed} image{'' if removed == 1 else 's'} built here.", *messages]))


def main():
    use_utf8_output()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", default=DEFAULT_NAME, help="name of this set (default: one per checkout)")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("up", help="build and start everything")
    start.add_argument("--llm-url", help="address of an OpenAI-compatible server on this computer")
    start.add_argument("--llm-model", default="local", help="model name to ask that server for")
    start.add_argument("--llm-key-env", metavar="NAME", help="environment variable that holds its key")
    commands.add_parser("status", help="show what is running")
    commands.add_parser("open", help="open the web app signed in").add_argument(
        "--print", action="store_true", help="only print the link")
    commands.add_parser("down", help="remove the containers, their data and the images built here").add_argument(
        "--keep-images", action="store_true", help="keep the images, so that the next start is faster")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,40}", args.name):
        parser.error("--name may contain lowercase letters, digits and hyphens")
    try:
        return {"up": up, "status": status, "open": open_app, "down": down}[args.command](Podman(args.name), args)
    except Problem as problem:
        print(problem, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
