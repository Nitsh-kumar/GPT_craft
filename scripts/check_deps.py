"""Fail when a locked Python dependency has no ready-made build for a supported system.

Reads every uv.lock file in the repository. It needs no network and installs nothing.
"""
import argparse
import ast
import re
import sys
import tomllib

from _repo import FAILED, NOT_RUN, PASSED, ROOT, repo_files, use_utf8_output

PYTHON = (3, 14)
# The oldest macOS release that a build may require.
MACOS = 14

TARGETS = {
    "macos-arm64": {"sys_platform": "darwin", "platform_system": "Darwin", "os_name": "posix",
                    "platform_machine": "arm64"},
    "windows-x64": {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt",
                    "platform_machine": "AMD64"},
    "windows-arm64": {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt",
                      "platform_machine": "ARM64"},
}

# The only accepted gaps: (lock file, package, target) -> reason.
# Only the hosted product may have entries. The desktop app may not.
EXCEPTIONS = {
    ("backend/uv.lock", "psycopg2-binary", "windows-arm64"):
        "PostgreSQL is used by the hosted app only, which does not run on Windows ARM.",
}


def marker_applies(marker, target, extra=""):
    """Evaluate an environment marker. Unknown syntax raises ValueError, it is never ignored."""
    version = ".".join(map(str, PYTHON))
    values = {"python_version": version, "python_full_version": f"{version}.0",
              "implementation_name": "cpython", "platform_python_implementation": "CPython",
              "extra": extra, **TARGETS[target]}

    def number(text):
        return tuple(int(part) for part in text.removesuffix(".*").split("."))

    def compare(left, operator, right, is_version):
        if isinstance(operator, ast.In):
            return left in right
        if isinstance(operator, ast.NotIn):
            return left not in right
        if is_version:
            wildcard = left.endswith(".*") or right.endswith(".*")
            left, right = number(left), number(right)
            size = min(len(left), len(right)) if wildcard else max(len(left), len(right))
            left, right = ((part + (0,) * size)[:size] for part in (left, right))
        operations = {ast.Eq: lambda: left == right, ast.NotEq: lambda: left != right,
                      ast.Lt: lambda: left < right, ast.LtE: lambda: left <= right,
                      ast.Gt: lambda: left > right, ast.GtE: lambda: left >= right}
        return operations[type(operator)]()

    def evaluate(node):
        if isinstance(node, ast.BoolOp):
            results = [evaluate(value) for value in node.values]
            return all(results) if isinstance(node.op, ast.And) else any(results)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            sides = [node.left, node.comparators[0]]
            texts = [values[s.id] if isinstance(s, ast.Name) else ast.literal_eval(s) for s in sides]
            is_version = any(isinstance(s, ast.Name) and s.id.startswith("python_") for s in sides)
            return compare(texts[0], node.ops[0], texts[1], is_version)
        raise ValueError(marker)

    try:
        return evaluate(ast.parse(marker, mode="eval").body)
    except (SyntaxError, KeyError, ValueError, TypeError, AttributeError):
        raise ValueError(f"cannot read the environment marker {marker!r}") from None


def python_fits(pythons, abis):
    for tag in pythons:
        match = re.fullmatch(r"(cp|py)3(\d*)", tag)
        if not match:
            continue
        minor = int(match[2] or 0)
        if match[1] == "py" and minor <= PYTHON[1] and "none" in abis:
            return True
        if match[1] == "cp" and minor == PYTHON[1] and {f"cp3{minor}", "none"} & set(abis):
            return True
        if match[1] == "cp" and minor <= PYTHON[1] and "abi3" in abis:
            return True
    return False


def platform_fits(platforms, target):
    if "any" in platforms:
        return True
    if target == "macos-arm64":
        matches = (re.fullmatch(r"macosx_(\d+)_\d+_(?:arm64|universal2)", tag) for tag in platforms)
        return any(match and int(match[1]) <= MACOS for match in matches)
    return {"windows-x64": "win_amd64", "windows-arm64": "win_arm64"}[target] in platforms


def wheel_fits(filename, target):
    """Whether a wheel file can be installed on the target with our Python version."""
    parts = filename.removesuffix(".whl").split("-")
    if not filename.endswith(".whl") or len(parts) not in (5, 6):
        return False
    pythons, abis, platforms = (part.split(".") for part in parts[-3:])
    return python_fits(pythons, abis) and platform_fits(platforms, target)


def packages_for(lock, target):
    """Every locked package that would be installed on the target, with all extras and groups."""
    packages = lock.get("package", [])
    local = [p for p in packages if {"virtual", "editable", "directory"} & set(p["source"])]
    if not local:
        raise ValueError("the lock file names no project of ours")
    waiting = []

    def follow(dependencies, extra=""):
        for dependency in dependencies:
            if "marker" in dependency and not marker_applies(dependency["marker"], target, extra):
                continue
            matches = [p for p in packages if p["name"] == dependency["name"]
                       and dependency.get("version", p.get("version")) == p.get("version")]
            if not matches:
                raise ValueError(f"{dependency['name']} is not in the lock file")
            waiting.extend((package, tuple(dependency.get("extra", []))) for package in matches)

    for package in local:
        follow(package.get("dependencies", []))
        for table in ("optional-dependencies", "dev-dependencies"):
            for name, group in package.get(table, {}).items():
                follow(group, name)
    found, done = {}, set()
    while waiting:
        package, extras = waiting.pop()
        key = (package["name"], package.get("version", ""))
        if (key, extras) in done:
            continue
        done.add((key, extras))
        if package not in local:
            found[key] = package
        follow(package.get("dependencies", []))
        for extra in extras:
            follow(package.get("optional-dependencies", {}).get(extra, []), extra)
    return [found[key] for key in sorted(found)]


def missing_builds(lock_name, lock):
    """Return (problems, notes) for one lock file."""
    problems, notes, used = [], [], set()
    for target in TARGETS:
        for package in packages_for(lock, target):
            wheels = [w.get("filename") or w.get("url", w.get("path", "")).rsplit("/", 1)[-1]
                      for w in package.get("wheels", [])]
            if any(wheel_fits(wheel, target) for wheel in wheels):
                continue
            key = (lock_name, package["name"], target)
            if key in EXCEPTIONS:
                used.add(key)
                notes.append(f"{lock_name}: {package['name']} on {target} is allowed: {EXCEPTIONS[key]}")
            else:
                problems.append(f"{lock_name}: {package['name']} {package.get('version', '')} "
                                f"has no ready-made build for {target}")
    notes += [f"{key[0]}: the exception for {key[1]} on {key[2]} is no longer needed"
              for key in EXCEPTIONS if key[0] == lock_name and key not in used]
    return problems, notes


def main():
    use_utf8_output()
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        locks = [name for name in repo_files() if name.rsplit("/", 1)[-1] == "uv.lock"]
    except RuntimeError as error:
        print(f"Could not check the dependencies: {error}")
        return NOT_RUN
    if not locks:
        print("No uv.lock file was found.")
        return FAILED
    failed = False
    for name in locks:
        try:
            problems, notes = missing_builds(name, tomllib.loads((ROOT / name).read_text("utf-8")))
        except (ValueError, KeyError) as error:
            problems, notes = [f"{name}: {error}"], []
        print("\n".join(problems + notes + ([] if problems else [f"{name}: nothing else is missing a build."])))
        failed |= bool(problems)
    return FAILED if failed else PASSED


if __name__ == "__main__":
    sys.exit(main())
