"""Tests for the check scripts. Run with: python -m unittest discover -s scripts/tests"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import check_deps
import check_docs
import check_ownership
import check_secrets
import verify


class TemporaryRepository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    def write(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class Docs(TemporaryRepository):
    def problems(self, text):
        self.write("docs/a file.md")
        self.write("README.md")
        self.write("docs/page.md", text)
        return check_docs.broken_links(self.root)

    def test_working_links(self):
        self.assertEqual([], self.problems(
            "[a](../README.md#part) [b](<a file.md>) [c](a%20file.md) [d](/README.md) [e](.) [f](#here)\n"
            "[g](https://example.com/x) [h](mailto:a@example.com) `[i](gone.md)`\n```\n[j](gone.md)\n```\n"))

    def test_broken_links(self):
        problems = self.problems("ok\n[a](gone.md)\n[b]: ../gone.md\n![c](gone.png \"title\")\n[d](../../outside.md)")
        self.assertEqual(["2", "3", "4", "5"], [problem.split(":")[1] for problem in problems])

    def test_wrong_case_is_broken_on_every_system(self):
        self.assertEqual(1, len(self.problems("[a](../readme.md)")))


def lock(*packages, dependencies=None):
    root = {"name": "app", "version": "1", "source": {"virtual": "."},
            "dependencies": dependencies or [{"name": p["name"]} for p in packages]}
    return {"package": [root, *packages]}


def package(name, *wheels, **more):
    return {"name": name, "version": "1.0", "source": {"registry": "x"},
            "wheels": [{"url": f"https://files.example/{name}-1.0-{wheel}.whl"} for wheel in wheels], **more}


EVERYWHERE = ("cp314-cp314-macosx_11_0_arm64", "cp314-cp314-win_amd64", "cp314-cp314-win_arm64")


class Deps(unittest.TestCase):
    def problems(self, *args, **kwargs):
        return check_deps.missing_builds("desktop/uv.lock", lock(*args, **kwargs))[0]

    def test_complete_packages(self):
        self.assertEqual([], self.problems(
            package("pure", "py3-none-any"), package("old", "py2.py3-none-any"), package("native", *EVERYWHERE),
            package("stable", "cp310-abi3-macosx_10_12_universal2", "cp39-abi3-win_amd64", "cp311-abi3-win_arm64")))

    def test_missing_windows_build(self):
        problems = self.problems(package("native", *EVERYWHERE[:1]))
        self.assertEqual(2, len(problems))
        self.assertIn("windows-x64", problems[0])

    def test_unusable_builds(self):
        for wheel in ("cp313-cp313-win_arm64", "cp314-cp314t-win_arm64", "cp315-abi3-win_arm64", "py3-none-win32"):
            self.assertEqual(1, len(self.problems(package("native", *EVERYWHERE[:2], wheel))), wheel)
        self.assertEqual(3, len(self.problems(package("source-only"))))

    def test_build_that_needs_a_newer_mac(self):
        self.assertEqual(1, len(self.problems(package("native", "cp314-cp314-macosx_26_0_arm64", *EVERYWHERE[1:]))))

    def test_markers_choose_the_packages(self):
        windows_only = [{"name": "native", "marker": "sys_platform == 'win32' and python_full_version >= '3.9'"}]
        self.assertEqual(2, len(self.problems(package("native"), dependencies=windows_only)))
        with self.assertRaises(ValueError):
            self.problems(package("native"), dependencies=[{"name": "native", "marker": "unknown == '1'"}])

    def test_indirect_and_extra_dependencies(self):
        parent = package("parent", "py3-none-any", **{"optional-dependencies": {"more": [{"name": "native"}]}})
        native = package("native")
        self.assertEqual([], self.problems(parent, native, dependencies=[{"name": "parent"}]))
        self.assertEqual(3, len(self.problems(parent, native, dependencies=[{"name": "parent", "extra": ["more"]}])))

    def test_exceptions_belong_to_one_lock_file(self):
        data = lock(package("psycopg2-binary", *EVERYWHERE[:2]))
        self.assertEqual([], check_deps.missing_builds("backend/uv.lock", data)[0])
        self.assertEqual(1, len(check_deps.missing_builds("desktop/uv.lock", data)[0]))


BODY = """## Goal
Change `backend/other.py`.
## Owned paths
<Globs, one per line. Nothing else may change.>
- `backend/app/tools/`
docs/*.md
desktop/**/*.rs
## Acceptance
- [ ] From backend/: `python -m pytest -q tests/platform/test_tree.py` passes
- [ ] `host.spec.ts` passes
## Out of scope
test_other.py
"""


class Ownership(TemporaryRepository):
    def test_body(self):
        owned, tests = check_ownership.parse_body(BODY)
        self.assertEqual(["backend/app/tools/", "docs/*.md", "desktop/**/*.rs"], owned)
        self.assertEqual(["tests/platform/test_tree.py", "host.spec.ts"], tests)

    def test_owned(self):
        rules = check_ownership.parse_body(BODY)
        for path in ("backend/app/tools/a/b.py", "docs/A.md", "desktop/a.rs", "desktop/x/y/a.rs",
                     "backend/tests/platform/test_tree.py", "frontend/e2e/host.spec.ts"):
            self.assertTrue(check_ownership.is_owned(path, *rules), path)
        for path in ("backend/app/tools2/a.py", "docs/adr/A.md", "backend/other.py", "backend/tests/test_other.py",
                     "scripts/host.spec.ts", "backend/tests/test_tree.py"):
            self.assertFalse(check_ownership.is_owned(path, *rules), path)

    def test_every_kind_of_change_is_seen(self):
        for name in ("deleted", "moved", "edited", "same"):
            self.write(name, name * 20)
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "work")
        self.git("mv", "moved", "new-name")
        self.git("rm", "-q", "deleted")
        self.git("commit", "-qm", "work")
        self.write("edited", "different")
        self.write("untracked file")
        self.assertEqual(["deleted", "edited", "moved", "new-name", "untracked file"],
                         check_ownership.changed_files("main", self.root))


class Secrets(unittest.TestCase):
    # Built from pieces, so that this file does not trigger the check itself.
    RANDOM = "q7Zt2LmX9vRb4KpW" + "c8Nd3HsJ6yFg5TaE" + "u1Vo0QiB"

    def test_found(self):
        for text in (f"postgresql://admin:{self.RANDOM}@" + "db.example-host.net:5432/x",
                     "postgres://admin:odd/p" + "@ss#word@db.example-host.net/x",
                     "https://me:hunter22" + "@git.example-host.net/repo", "gsk_" + self.RANDOM,
                     "sk-proj-" + self.RANDOM, "ghp_" + self.RANDOM, "sk-ant-" + self.RANDOM):
            self.assertEqual(1, len({line for line, _ in check_secrets.findings(f"\nkey = '{text}'\n")}), text[:12])
            self.assertEqual(2, check_secrets.findings(f"\nkey = '{text}'\n")[0][0])

    def test_placeholders_and_local_values(self):
        for text in ("postgresql://gptcraft:YOUR_PASSWORD" + "@db.example-host.net/x",
                     "postgresql://u:$password" + "@$endpoint/$db", "postgresql://u:{password}" + "@{host}/x",
                     f"postgresql://u:{self.RANDOM}" + "@127.0.0.1:5432/x_test",
                     f"postgresql://u:{self.RANDOM}" + "@db.invalid/x", "https://<ref>.example-host.net",
                     "gsk_" + "x" * 40, "sk-" + "your_key_here" * 3, "http://localhost:3000/a@b"):
            self.assertEqual([], check_secrets.findings(text), text[:30])

    def test_a_familiar_start_does_not_excuse_a_url_password(self):
        for start in ("my_", "your_", "replace-", "insert_"):
            text = f"postgresql://admin:{start}{self.RANDOM[:12]}" + "@db.example-host.net/x"
            self.assertEqual([(1, "URL with a password")], check_secrets.findings(text), start)

    def test_literal_assignments(self):
        value = self.RANDOM[:14]
        for name, text in (("a.py", 'DB_PASSWORD = "{}"'), ("a.py", 'secret_key: str = "{}"'),
                           ("a.py", 'connect(password="{}")'), ("a.py", 'os.environ["API_TOKEN"] = "{}"'),
                           ("a.py", 'os.getenv("API_TOKEN", "{}")'), ("a.ts", "const apiKey = '{}';"),
                           ("a.json", '{{"client-secret": "{}"}}'), (".env.example", "GROQ_API_KEY={}"),
                           ("a.yml", "  password: {}"), ("a.sh", "export ACCESS_TOKEN={}"),
                           ("a.ps1", "$password = '{}'"), ("a.toml", 'api_key = "{}"')):
            self.assertEqual([(1, "password, secret, token or key")],
                             check_secrets.findings(text.format(value), name), text)

    def test_values_that_are_not_credentials(self):
        for name, text in (("a.py", 'token_type = "bearer-kind"'), ("a.py", 'tokenUrl="auth/login"'),
                           ("a.py", "password = read_password(source)"), ("a.py", 'secret = os.environ["SECRET_KEY"]'),
                           ("a.py", 'password == "different-value"'), ("a.py", 'token = f"Bearer {value}"'),
                           ("a.py", 'password = ""'), ("a.sh", 'PGPASSWORD="$DB_PASSWORD"'),
                           ("a.yml", "TOKEN: ${{ secrets.SOME_TOKEN }}"), ("a.yml", "id-token: write"),
                           ("a.yml", ': "${API_TOKEN:?Missing API_TOKEN}"'), ("a.ts", "{ token: 'a piece of a reply' }"),
                           ("a.env", "MAX_OUTPUT_TOKENS=123456"), ("a.env", "API_KEY=  # set this"),
                           ("a.md", f'password = "{self.RANDOM}"')):
            self.assertEqual([], check_secrets.findings(text, name), text)

    def test_allowed_values_belong_to_their_files(self):
        value = self.RANDOM[:14]
        with mock.patch.dict(check_secrets.TEST_VALUES, {("backend/tests/*", value): "invented"}, clear=True):
            line = f'password = "{value}"'
            self.assertEqual([], check_secrets.findings(line, "backend/tests/test_a.py"))
            self.assertEqual(1, len(check_secrets.findings(line, "backend/app/a.py")))

    def test_every_allowed_value_has_a_reason(self):
        for reason in check_secrets.TEST_VALUES.values():
            self.assertGreater(len(reason), 10)

    def test_text_encodings(self):
        text = f"first\nurl = postgresql://admin:{self.RANDOM}" + "@db.example-host.net/x\n"
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
            found = check_secrets.findings(check_secrets.decode(text.encode(encoding)))
            self.assertEqual([(2, "URL with a password")], found, encoding)
        self.assertIsNone(check_secrets.decode(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\1\2\3\xff\xfe" * 9))


class Verify(unittest.TestCase):
    def run_checks(self, *functions, required=True):
        with mock.patch("builtins.print"):
            return verify.overall([verify.execute(f"check {i}", required, function, None)
                                   for i, function in enumerate(functions)])

    def test_outcomes(self):
        good, bad, absent = (lambda: (0, "")), (lambda: (3, "")), verify.cannot("missing tool")

        def broken():
            raise OSError("broken")

        self.assertEqual(("passed", 0), self.run_checks(good))
        self.assertEqual(("failed", 1), self.run_checks(good, bad, absent))
        self.assertEqual(("failed", 1), self.run_checks(good, broken))
        self.assertEqual(("incomplete", 2), self.run_checks(good, absent))
        self.assertEqual(("passed", 0), self.run_checks(good, absent, required=False))
        self.assertEqual(("incomplete", 2), self.run_checks(absent, required=False))

    def test_evals_run_when_their_folder_exists(self):
        def names(arguments):
            args = verify.parse(arguments)
            return [name for name, *_ in verify.plan(args.parts or verify.PARTS, args, False)]

        with mock.patch.object(verify, "EVALS", SCRIPTS / "no-such-folder"):
            self.assertNotIn("evals", names([]))
            self.assertEqual(["evals"], names(["--only", "evals"]))
            self.assertEqual(("incomplete", 2), self.run_checks(verify.evals_tests))
        with mock.patch.object(verify, "EVALS", SCRIPTS):
            self.assertIn("evals", names([]))

    def test_unavailable_check_is_not_run(self):
        with mock.patch("builtins.print"):
            result = verify.execute("x", True, lambda: verify.run(["no-such-program-here"]), None)
        self.assertEqual("not run", result["status"])

    def test_timeout_stops_the_command(self):
        code, output = verify.run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=1)
        self.assertEqual(1, code)
        self.assertIn("Stopped after 1 seconds", output)

    def test_passwords_are_hidden(self):
        self.assertEqual("postgresql://u:***" + "@h/x", verify.without_passwords("postgresql://u:abc" + "@h/x"))


if __name__ == "__main__":
    unittest.main()
