"""Fail when a Markdown file links to a repository path that does not exist."""
import argparse
import posixpath
import re
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from _repo import FAILED, NOT_RUN, PASSED, ROOT, repo_files, use_utf8_output

FENCE = re.compile(r"^\s{0,3}(?:>\s?)*(`{3,}|~{3,})(.*)$")
CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
INLINE = re.compile(r"\]\(\s*(<[^>\n]*>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
REFERENCE = re.compile(r"^\s{0,3}\[(?!\^)[^\]]+\]:\s*(<[^>\n]*>|\S+)")
SCHEME = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")


def links(text):
    """Yield (line number, target) for each link outside code."""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = None
            continue
        if match:
            fence = match[1]
            continue
        line = CODE.sub("x", line)
        targets = [m[1] for m in INLINE.finditer(line)]
        if reference := REFERENCE.match(line):
            targets.append(reference[1])
        for target in targets:
            yield number, target.strip("<>").strip()


def broken_links(root=ROOT):
    files = repo_files(root)
    # Comparing with Git's names catches wrong upper and lower case on Mac and Windows too.
    known = set(files) | {str(parent) for name in files for parent in PurePosixPath(name).parents}
    problems = []
    for name in files:
        if not name.lower().endswith(".md"):
            continue
        text = (Path(root) / name).read_text(encoding="utf-8", errors="replace")
        for number, target in links(text):
            path = unquote(re.split(r"[#?]", target, maxsplit=1)[0])
            if not path or SCHEME.match(target):
                continue
            base = "" if path.startswith("/") else posixpath.dirname(name)
            resolved = posixpath.normpath(posixpath.join(base, path.lstrip("/")))
            if resolved not in known:
                problems.append(f"{name}:{number}: broken link to {target}")
    return problems


def main():
    use_utf8_output()
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        problems = broken_links()
    except RuntimeError as error:
        print(f"Could not check the documents: {error}")
        return NOT_RUN
    print("\n".join(problems) or "All relative links work.")
    return FAILED if problems else PASSED


if __name__ == "__main__":
    sys.exit(main())
