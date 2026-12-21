#!/usr/bin/env python3
"""Check that local files cannot leak into the wheel, the sdist or the Docker image.

`docker build` sends the whole directory and setuptools' package-data globs match
whatever is on disk, so gitignored files (private testbed configs, deploy-time
output, core dumps, agent notes) ship unless `.dockerignore` and
`[tool.setuptools.exclude-package-data]` keep them out. A clean CI checkout has
no such files, so this script plants them first, in a throwaway copy of the
tracked files, and then checks what really gets built:

  * the wheel and sdist from `python -m build`,
  * the Docker build context, exported through the real `.dockerignore`.

Each must contain none of the planted files, nothing else that git does not
track, and the files that are meant to ship.

Usage: python3 .github/scripts/check_no_local_files.py [--skip-docker]
Needs Python 3.11+, the `build` package, git, and Docker with BuildKit.
"""
import argparse
import fnmatch
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Files that must never ship. All are untracked; most sit where a package-data
# glob or an allowed Docker directory would otherwise pick them up.
PLANTED = [
    "openoptics/backends/tofino/secrets.local.toml",
    "openoptics/backends/tofino/config_x.local.toml",
    "openoptics/backends/tofino/openoptics-tofino.toml",
    "openoptics/backends/tofino/openoptics-tor/openoptics_config.json",
    "openoptics/backends/tofino/openoptics-tor/tor_entries_tor0.json",
    "openoptics/backends/tofino/emulated-ocs/ocs_entries.json",
    "openoptics/backends/tofino/emulated-ocs/schedule.txt",
    "openoptics/dashboard/media/topos/graph_slices_x.png",
    "tutorials/core",
    "examples/out.csv",
    # Where openoptics-gen-config writes when run next to the examples.
    "examples/openoptics-tofino.toml",
    "tutorials/openoptics-tofino.toml",
    "tutorials/solutions/openoptics-tofino.toml",
    # Inside a tree that a catch-all package-data glob and the Docker
    # allowlist both cover, so only the specific ignore rules stop them.
    "openoptics/backends/tofino/openoptics-tor/core",
    "openoptics/backends/tofino/openoptics-tor/core.1234",
    "openoptics/backends/tofino/openoptics-tor/debug.log",
    "openoptics/backends/tofino/openoptics-tor/capture.pcap",
    "openoptics/backends/tofino/openoptics-tor/capture.pcapng",
    "openoptics/backends/tofino/openoptics-tor/nohup.out",
    "openoptics/backends/tofino/openoptics-tor/p4src/openoptics-tofino.toml",
    "openoptics/backends/tofino/openoptics-tor/id_rsa",
    "openoptics/backends/tofino/openoptics-tor/server.pem",
    "openoptics/backends/tofino/openoptics-tor/.env",
    "openoptics/backends/tofino/openoptics-tor/CLAUDE.md",
    "openoptics/backends/tofino/openoptics-tor/openoptics_tor",
    "openoptics/backends/tofino/emulated-ocs/ocs",
    "CLAUDE.md",
    ".env",
    "stray_local_file.txt",
]

# Glob patterns (fnmatch: `*` also crosses `/`); each must match at least one file.
WHEEL_REQUIRED = [
    "openoptics/Toolbox.py",
    "openoptics/backends/mininet/p4src/*.p4",
    "openoptics/backends/mininet/p4src/*.json",
    "openoptics/backends/tofino/config_4tor.toml",
    "openoptics/backends/tofino/openoptics-tor/*.p4",
    "openoptics/backends/ns3/src/CMakeLists.txt",
    "openoptics/backends/ns3/src/*.cc",
    "openoptics/backends/ns3/src/*.h",
    "openoptics/dashboard/storage/schema.sql",
    "openoptics/dashboard/web/templates/*.html",
    "openoptics/dashboard/web/static/*.js",
    "openoptics/dashboard/web/static/*.css",
    "examples/*.py",
    "tutorials/*.py",
]
SDIST_REQUIRED = WHEEL_REQUIRED + ["pyproject.toml", "README.md", "LICENSE.md"]
DOCKER_REQUIRED = [
    # The Dockerfile copies these into the BMv2 tree.
    "openoptics/backends/mininet/targets/tor_switch/*",
    "openoptics/backends/mininet/targets/optical_switch/*",
    "openoptics/backends/mininet/targets/configure.ac",
    "openoptics/backends/mininet/targets/Makefile.am",
    "openoptics/Toolbox.py",
    "pyproject.toml",
]


def run(cmd, **kwargs):
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, **kwargs)
    if proc.returncode != 0:
        sys.exit(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stdout}")
    return proc.stdout


def tracked_files():
    out = run(["git", "-C", ROOT, "ls-files", "-z"])
    return {p for p in out.split("\0") if p and os.path.lexists(os.path.join(ROOT, p))}


def make_planted_copy(tracked, dest):
    for rel in tracked:
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), target, follow_symlinks=False)
    for rel in PLANTED:
        if rel in tracked:
            sys.exit(f"{rel} is tracked by git; it cannot serve as a planted file.")
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w") as f:
            f.write("planted by check_no_local_files.py; must never ship\n")


def wheel_sources(path, package_dir):
    """Files in the wheel, as the source paths they were built from."""
    prefixes = sorted(
        ((pkg.replace(".", "/") + "/", src.rstrip("/") + "/")
         for pkg, src in package_dir.items()),
        key=lambda item: -len(item[0]),
    )
    sources = set()
    with zipfile.ZipFile(path) as wheel:
        for name in wheel.namelist():
            if name.endswith("/") or name.split("/")[0].endswith(".dist-info"):
                continue
            for prefix, src in prefixes:
                if name.startswith(prefix):
                    name = src + name[len(prefix):]
                    break
            sources.add(name)
    return sources


def sdist_sources(path):
    sources = set()
    with tarfile.open(path) as sdist:
        for member in sdist.getmembers():
            if member.isdir():
                continue
            name = member.name.split("/", 1)[1]
            # Written by setuptools, not taken from the tree.
            if name in ("PKG-INFO", "setup.cfg") or name.split("/")[0].endswith(".egg-info"):
                continue
            sources.add(name)
    return sources


def docker_context(copy, work):
    """Files `docker build` would send from `copy`, honouring its .dockerignore."""
    dockerfile = os.path.join(work, "Dockerfile.context")
    with open(dockerfile, "w") as f:
        f.write("FROM scratch\nCOPY . /ctx/\n")
    out = os.path.join(work, "context")
    run(["docker", "build", "--quiet", "-f", dockerfile,
         "--output", f"type=local,dest={out}", copy],
        env={**os.environ, "DOCKER_BUILDKIT": "1"})
    base = os.path.join(out, "ctx")
    return {
        os.path.relpath(os.path.join(dirpath, name), base)
        for dirpath, _, names in os.walk(base) for name in names
    }


def dockerignore_allowed(tracked):
    """Tracked files under the paths that .dockerignore's allowlist names."""
    with open(os.path.join(ROOT, ".dockerignore")) as f:
        roots = [line.strip()[1:].strip("/") for line in f if line.startswith("!")]
    if not roots:
        sys.exit(".dockerignore has no `!` allowlist entries; this check expects an allowlist.")
    return {p for p in tracked if any(p == r or p.startswith(r + "/") for r in roots)}


def check(label, found, tracked, required, expected=None):
    """Return a list of problems with the file set `found`."""
    problems = []
    for rel in sorted(found & set(PLANTED)):
        problems.append(f"{label}: contains planted file {rel}")
    for rel in sorted(found - tracked - set(PLANTED)):
        problems.append(f"{label}: contains {rel}, which git does not track")
    for pattern in required:
        if not fnmatch.filter(found, pattern):
            problems.append(f"{label}: nothing matches {pattern}, which should ship")
    if expected is not None:
        for rel in sorted(expected - found):
            problems.append(f"{label}: tracked file {rel} is missing")
        for rel in sorted((found & tracked) - expected):
            problems.append(f"{label}: contains {rel}, which is outside the allowlist")
    print(f"{label}: {len(found)} files, {'FAIL' if problems else 'ok'}")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--skip-docker", action="store_true",
                        help="check only the wheel and sdist")
    args = parser.parse_args()

    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
        package_dir = tomllib.load(f)["tool"]["setuptools"].get("package-dir", {})
    tracked = tracked_files()
    problems = []

    with tempfile.TemporaryDirectory(prefix="openoptics-leakcheck-") as work:
        copy = os.path.join(work, "src")
        make_planted_copy(tracked, copy)

        dist = os.path.join(work, "dist")
        run([sys.executable, "-m", "build", "--outdir", dist, copy])
        wheels = [n for n in os.listdir(dist) if n.endswith(".whl")]
        sdists = [n for n in os.listdir(dist) if n.endswith(".tar.gz")]
        if len(wheels) != 1 or len(sdists) != 1:
            sys.exit(f"Expected one wheel and one sdist, got {sorted(os.listdir(dist))}")
        problems += check("wheel", wheel_sources(os.path.join(dist, wheels[0]), package_dir),
                          tracked, WHEEL_REQUIRED)
        problems += check("sdist", sdist_sources(os.path.join(dist, sdists[0])),
                          tracked, SDIST_REQUIRED)

        if args.skip_docker:
            print("docker context: SKIPPED (--skip-docker)")
        else:
            problems += check("docker context", docker_context(copy, work), tracked,
                              DOCKER_REQUIRED, expected=dockerignore_allowed(tracked))

    if problems:
        sys.stdout.flush()
        print(f"\n{len(problems)} problem(s):", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        sys.exit(1)
    print(f"OK: none of the {len(PLANTED)} planted files shipped.")


if __name__ == "__main__":
    main()
