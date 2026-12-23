"""`down` removes only what this tool built, and a page that cannot work is reported."""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dev_podman

LABEL, NAME = dev_podman.LABEL, "sample-set"


def image(identity, label, *names):
    return {"Id": identity, "Labels": {LABEL: label} if label else None, "Names": list(names) or None}


class FakePodman(dev_podman.Podman):
    def __init__(self, containers=(), images=()):
        self.name, self.found, self.calls = NAME, {"ps": containers, "images": images, "network": []}, []
        self.refused = ()

    def run(self, *args, check=True, **_):
        self.calls.append(args)
        output = json.dumps(list(self.found.get(args[0], []))) if "--format" in args else ""
        return SimpleNamespace(returncode=int(args[-1] in self.refused), stdout=output, stderr="in use")

    def changes(self):
        return [call for call in self.calls if "--format" not in call]


class Down(unittest.TestCase):
    def down(self, podman, keep_images=False):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            dev_podman.down(podman, SimpleNamespace(keep_images=keep_images))
        return output.getvalue()

    # The label filter is podman's work. These lists also hold foreign entries, in case it ever returns too much.
    IMAGES = (image("a1", NAME, f"localhost/{NAME}-api:latest"), image("a2", NAME),
              image("b1", "other-set", "localhost/other-set-api:latest"),
              image("c1", None, "docker.io/library/postgres:16-alpine"),
              image("d1", NAME, f"localhost/{NAME}-web:latest", "localhost/kept-by-someone:latest"))

    def test_only_own_images_go(self):
        podman = FakePodman([{"Id": "x1", "Labels": {LABEL: NAME}}, {"Id": "x2", "Labels": {}}], self.IMAGES)
        self.down(podman)
        self.assertEqual([("rm", "-f", "-v", "x1"), ("rmi", "a1"), ("rmi", "a2"),
                          ("rmi", f"localhost/{NAME}-web:latest")], podman.changes())

    def test_images_go_without_containers_too(self):
        podman = FakePodman(images=self.IMAGES[:1])
        self.assertIn("1 image", self.down(podman))
        self.assertEqual([("rmi", "a1")], podman.changes())

    def test_images_can_be_kept(self):
        podman = FakePodman(images=self.IMAGES)
        self.down(podman, keep_images=True)
        self.assertEqual([], podman.changes())

    def test_an_image_in_use_elsewhere_is_reported(self):
        podman = FakePodman(images=self.IMAGES[:2])
        podman.refused = ("a1",)
        self.assertIn("in use", self.down(podman))
        self.assertIn(("rmi", "a2"), podman.changes())


class Page(unittest.TestCase):
    """A page that answers is not yet a page that can be drawn."""
    ADDRESS = "http://127.0.0.1:1234"
    SETTINGS = {"VITE_API_BASE_URL": "http://127.0.0.1:1", **dev_podman.WEB_SETTINGS}

    def problems(self, settings=None, **replaced):
        env = "import.meta.env = " + json.dumps(self.SETTINGS if settings is None else settings) + ";"
        files = {
            "/": ("text/html", '<div id="root"></div><script type="module" src="/src/main.tsx"></script>'),
            "/src/main.tsx": ("text/javascript", 'import React from "/node_modules/react.js"; import "/src/a.css";\n'
                              'import { client } from "/src/client.ts"; const P = lazy(() => import("/src/late.tsx"));'),
            "/src/a.css": ("text/javascript", ""), "/src/late.tsx": ("text/javascript", 'import "/src/main.tsx";'),
            "/src/client.ts": ("text/javascript", env + "create(import.meta.env.VITE_SUPABASE_URL, "
                               "import.meta.env.VITE_SUPABASE_ANON_KEY, import.meta.env.VITE_API_BASE_URL)")}
        files.update({f"/src/{name}": value for name, value in replaced.items()})

        def fetch(url):
            path = url.removeprefix(self.ADDRESS)
            self.assertNotIn("node_modules", path)
            if files.get(path) is None:
                raise OSError("HTTP Error 500")
            return files[path]

        return dev_podman.page_problems(self.ADDRESS, fetch)

    def test_complete_page(self):
        self.assertEqual([], self.problems())

    def test_missing_or_unusable_settings(self):
        for name, value in (("VITE_SUPABASE_URL", ""), ("VITE_SUPABASE_ANON_KEY", ""), ("VITE_API_BASE_URL", ""),
                            ("VITE_SUPABASE_URL", "https://<your-project-ref>.example.com"),
                            ("VITE_SUPABASE_URL", "supabase.invalid")):
            problems = self.problems({**self.SETTINGS, name: value})
            self.assertEqual(1, len(problems), (name, value))
            self.assertIn(name, problems[0])
        self.assertEqual(3, len(self.problems({})))

    def test_a_file_that_does_not_load(self):
        self.assertIn("/src/late.tsx", self.problems(**{"late.tsx": None})[0])
        # Vite answers with the start page when a file does not exist.
        self.assertIn("/src/late.tsx", self.problems(**{"late.tsx": ("text/html", "<html>")})[0])

    def test_status_fails_when_the_page_cannot_work(self):
        podman = FakePodman([{"Id": part, "Names": [f"{NAME}-{part}"], "State": "running",
                              "Labels": {LABEL: NAME, f"{LABEL}.url": "" if part == "db" else self.ADDRESS}}
                             for part in ("db", "api", "web")])
        for problems, code in (([], 0), (["VITE_SUPABASE_URL is not set"], 1)):
            with (mock.patch.object(dev_podman, "answers", return_value=True),
                  mock.patch.object(dev_podman, "page_problems", return_value=problems),
                  contextlib.redirect_stdout(io.StringIO()) as output):
                self.assertEqual(code, dev_podman.status(podman, None))
            self.assertIn("not opened in a browser" if code == 0 else "VITE_SUPABASE_URL", output.getvalue())

    def test_example_settings_are_usable(self):
        text = (dev_podman.ROOT / "frontend" / ".env.example").read_text("utf-8")
        settings = dict(line.split("=", 1) for line in text.splitlines() if line.startswith("VITE_"))
        self.assertEqual([], self.problems(settings))


if __name__ == "__main__":
    unittest.main()
