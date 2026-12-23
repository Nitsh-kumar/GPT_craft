"""`down` removes what this tool built and nothing else."""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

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


if __name__ == "__main__":
    unittest.main()
