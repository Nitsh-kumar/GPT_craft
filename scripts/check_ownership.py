"""Fail when a branch changes files outside the paths its work package owns.

The owned paths come from one of:
  --issue N          a GitHub issue that uses the work package template (needs gh)
  --body-file FILE   the text of such an issue
  --owned-file FILE  JSON: {"owned": ["scripts/"], "tests": ["test_example.py"]}

Test files named under Owned paths or Acceptance count as owned.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from _repo import FAILED, NOT_RUN, PASSED, ROOT, git, use_utf8_output

TEST_FILE = re.compile(r"(?<![\w./-])(?:[\w.-]+/)*(?:test_\w+\.py|[\w-]+\.(?:spec|test)\.tsx?)(?![\w/])")
# Where a test file that is named without a folder may live.
TEST_FOLDERS = ("backend/tests/", "frontend/e2e/", "frontend/tests/", "frontend/src/", "scripts/tests/")


def parse_body(body):
    """Return (owned patterns, named test files) from an issue body."""
    sections, title = {}, None
    for line in re.sub(r"<!--.*?-->", "", body, flags=re.S).splitlines():
        if heading := re.match(r"#{1,6}\s+(.*?)\s*#*$", line):
            title = heading[1].lower()
        elif title:
            sections.setdefault(title, []).append(line)
    owned = []
    for line in sections.get("owned paths", []):
        line = re.sub(r"^\s*[-*+]\s+(?:\[[ xX]\]\s*)?", "", line).strip()
        if line and not line.startswith(("<", "```")):
            owned += re.findall(r"`([^`]+)`", line) or [line]
    text = "\n".join(sections.get("owned paths", []) + sections.get("acceptance", []))
    return owned, [name.removeprefix("./") for name in TEST_FILE.findall(text)]


def pattern_matches(pattern, path):
    """`*` stays inside one folder, `**` crosses folders, a folder owns all it contains."""
    pattern = pattern.strip().replace("\\", "/").removeprefix("./").rstrip("/")
    expression, index = "", 0
    while index < len(pattern):
        for token, meaning in (("**/", "(?:[^/]+/)*"), ("**", ".*"), ("*", "[^/]*"), ("?", "[^/]")):
            if pattern.startswith(token, index):
                expression += meaning
                index += len(token)
                break
        else:
            expression += re.escape(pattern[index])
            index += 1
    # A pattern ending in a wildcard names files, anything else may also be a folder.
    inside = "" if pattern.endswith("*") else "(?:/.*)?"
    return bool(pattern) and re.fullmatch(expression + inside, path, flags=re.S) is not None


def is_owned(path, owned, tests):
    if any(pattern_matches(pattern, path) for pattern in owned):
        return True
    for test in tests:
        if "/" in test:
            # Commands are often written relative to backend/ or frontend/.
            if path in (test, f"backend/{test}", f"frontend/{test}"):
                return True
        elif path.rsplit("/", 1)[-1] == test and path.startswith(TEST_FOLDERS):
            return True
    return False


def changed_files(base, root=ROOT):
    """Committed, uncommitted and new files that differ from where the branch left the base."""
    start = git("merge-base", base, "HEAD", root=root).strip()
    names = git("diff", "--name-only", "--no-renames", "-z", start, "HEAD", root=root)
    names += git("diff", "--name-only", "--no-renames", "-z", "HEAD", root=root)
    names += git("ls-files", "-z", "--others", "--exclude-standard", root=root)
    return sorted({name for name in names.split("\0") if name})


def read_issue(number):
    try:
        result = subprocess.run(["gh", "issue", "view", str(number), "--json", "body"],
                                cwd=ROOT, capture_output=True)
    except FileNotFoundError:
        raise RuntimeError("gh is not installed. Use --body-file instead.") from None
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip() or "gh failed")
    return json.loads(result.stdout)["body"]


def main():
    use_utf8_output()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--issue", type=int)
    source.add_argument("--body-file", type=Path)
    source.add_argument("--owned-file", type=Path)
    parser.add_argument("--base", default="origin/staging")
    args = parser.parse_args()
    try:
        if args.owned_file:
            data = json.loads(args.owned_file.read_text("utf-8"))
            owned, tests = data["owned"], data.get("tests", [])
            if not all(isinstance(value, list) for value in (owned, tests)):
                raise ValueError("owned and tests must be lists")
        else:
            owned, tests = parse_body(args.body_file.read_text("utf-8") if args.body_file
                                      else read_issue(args.issue))
        if not owned:
            raise ValueError("no owned paths were found")
        changed = changed_files(args.base)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not check ownership: {error}")
        return NOT_RUN
    outside = [path for path in changed if not is_owned(path, owned, tests)]
    for path in outside:
        print(f"Not owned: {path}")
    print(f"{len(changed)} changed files, {len(outside)} outside the owned paths (compared with {args.base}).")
    return FAILED if outside else PASSED


if __name__ == "__main__":
    sys.exit(main())
