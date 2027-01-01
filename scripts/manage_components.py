"""Pin, restore and verify the source releases vendored by Ppaaaaa."""

import argparse
import hashlib
import http.client
import json
import re
import stat
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
NAMES = ("AnimateFX", "Panetix")
MAX_ARCHIVE = 32 * 1024 * 1024
MAX_ENTRIES = 2000
TAG = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
HEX = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
PART = re.compile(r"[A-Za-z0-9_.-]+")


class ComponentError(ValueError):
    pass


def repo_url(name):
    return f"https://github.com/Animatic-Labs/{name}.git"


def archive_url(name, commit):
    return f"https://github.com/Animatic-Labs/{name}/archive/{commit}.zip"


def safe_part(part):
    # Portable path names; no device names, reserved Git paths or alternate
    # streams.
    return (
        PART.fullmatch(part)
        and part not in (".", "..")
        and part.lower() != ".git"
        and not part.endswith(".")
        and not re.fullmatch(
            r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", part.split(".")[0]
        )
    )


def link(path):
    # Production still supports Python 3.10 (Path.is_junction arrived in 3.12).
    if path.is_symlink():
        return True
    try:
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
    except FileNotFoundError:
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def extract_archive(archive, target):
    """Extract a bounded source ZIP with exactly one enclosing directory."""
    if archive.stat().st_size > MAX_ARCHIVE:
        raise ComponentError("Archive too large")
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if not entries or len(entries) > MAX_ENTRIES:
            raise ComponentError("Invalid entry count")
        roots, seen, files = set(), set(), set()
        total = 0
        for info in entries:
            raw = info.orig_filename.rstrip("/")
            parts = raw.split("/")
            if not all(safe_part(part) for part in parts):
                raise ComponentError(f"Unsafe archive path: {raw!r}")
            roots.add(parts[0])
            key = raw.casefold()
            if key in seen or len(roots) != 1:
                raise ComponentError(
                    "Duplicate entry or multiple archive roots"
                )
            seen.add(key)
            kind = stat.S_IFMT(info.external_attr >> 16)
            if (
                kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                or (kind == stat.S_IFDIR and not info.is_dir())
                or (kind == stat.S_IFREG and info.is_dir())
                or info.flag_bits & 1
            ):
                raise ComponentError("Unsupported archive entry")
            total += info.file_size
            if total > MAX_ARCHIVE or (info.is_dir() and info.file_size):
                raise ComponentError("Archive expansion limit exceeded")
            if len(parts) == 1:
                if not info.is_dir():
                    raise ComponentError("Missing enclosing directory")
                continue
            relative = PurePosixPath(*parts[1:])
            # Reject differently cased implicit directories too.
            for parent in relative.parents:
                if parent != PurePosixPath("."):
                    if any(
                        str(parent).casefold() == item.casefold()
                        and str(parent) != item
                        for item in files
                    ):
                        raise ComponentError("Case collision")
                    files.add(str(parent))
            if any(
                str(relative).casefold() == item.casefold()
                and str(relative) != item
                for item in files
            ):
                raise ComponentError("Case collision")
            files.add(str(relative))
            destination = target.joinpath(*relative.parts)
            if info.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("xb") as output:
                    output.write(source.read(info))
    if not (target / "web" / "index.html").is_file():
        raise ComponentError("Missing standalone application")


def tree_digest(directory):
    """Hash sorted relative paths and file SHA-256 digests."""
    if link(directory) or not directory.is_dir():
        raise ComponentError(f"Missing or linked directory: {directory}")
    entries = []
    total = 0
    for path in directory.rglob("*"):
        if link(path):
            raise ComponentError(f"Linked path: {path}")
        relative = path.relative_to(directory).as_posix()
        if not all(safe_part(part) for part in relative.split("/")):
            raise ComponentError(f"Unsafe path: {relative}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ComponentError(f"Unexpected file: {path}")
        total += path.stat().st_size
        if total > MAX_ARCHIVE or len(entries) >= MAX_ENTRIES:
            raise ComponentError("Component size limit exceeded")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                digest.update(chunk)
        entries.append((relative, digest.hexdigest()))
    if not entries:
        raise ComponentError("Empty component")
    data = json.dumps(
        sorted(entries), separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    return hashlib.sha256(data).hexdigest()


def read_lock(root):
    lock = json.loads((root / "components.json").read_text(encoding="utf-8"))
    if not isinstance(lock, dict) or not isinstance(
        lock.get("components"), dict
    ):
        raise ComponentError("Invalid components.json")
    if lock.get("schema") != 1 or set(lock.get("components", {})) != set(
        NAMES
    ):
        raise ComponentError("Invalid components.json schema")
    for name, entry in lock["components"].items():
        if (
            not TAG.fullmatch(entry["tag"])
            or not COMMIT.fullmatch(entry["commit"])
            or not HEX.fullmatch(entry["tree_sha256"])
            or entry["repository"] != repo_url(name)
            or entry["archive"] != archive_url(name, entry["commit"])
        ):
            raise ComponentError(f"Invalid lock entry: {name}")
    return lock


# Site requirements are independent of release tags and supplier versions.
API = {
    "AnimateFX": ("animate-fx.js", "1.2"),
    "Panetix": ("panetix-player.js", "1.0"),
}
FLAGS = dict(zip(("afx", "px"), NAMES))
LEGACY = {
    "AnimateFX": (
        "v1.0.2",
        "5b7b98895616f4348278e60835b8580926a4411686ef1f181cd5833d4d163de7",
        "95613816ca86ad97fbaa1d5129ed93585c2f2a123516c6fe03c385d5bc643b02",
    ),
    "Panetix": (
        "v1.0.4",
        "c11b71d6fc069676c8d8bd118bb4d15d51e7ae08675071b9e2ebc9a5a440c239",
        "69b205d6e80a024032bae6138a5ee956e3ce24dc5e4d87d6a7c98a735276a7b6",
    ),
}
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
GETTER = re.compile(
    r"""(?m)^[ \t]*get\s+apiVersion\s*\(\s*\)\s*\{\s*return[ \t]+"""
    r"""(["'])([^"'\n]*)\1\s*;?\s*\}[ \t]*$"""
)


def check_api(name, web, entry=None):
    """Read the literal getter without executing supplier JavaScript."""
    script, required = API[name]
    if (
        entry
        and tuple(entry[k] for k in ("tag", "commit", "tree_sha256"))
        == LEGACY[name]
    ):
        # Only pass entries after verifying the actual tree.
        return "legacy"
    path = web / script
    values = []
    if (
        path.is_file()
        and not link(path)
        and path.stat().st_size <= MAX_ARCHIVE
    ):
        values = [
            m[1] for m in GETTER.findall(path.read_text(encoding="utf-8"))
        ]
    actual = values[0] if len(values) == 1 else "missing or ambiguous"
    supplied = VERSION.fullmatch(actual)
    major, minor = required.split(".")
    if (
        not supplied
        or supplied[1] != major
        or (len(supplied[2]), supplied[2]) < (len(minor), minor)
    ):
        raise ComponentError(
            f"{name}: required API {required}, found {actual}"
        )
    return actual


def check_pair(paths, lock):
    for name in NAMES:
        check_api(name, paths[name] / "web", lock["components"][name])
    if (
        len(
            {(path / "web/ppaaaaa.js").read_bytes() for path in paths.values()}
        )
        != 1
    ):
        tags = ", ".join(
            f"{n} {e['tag']}" for n, e in lock["components"].items()
        )
        raise ComponentError(
            f"Different codecs in {tags}."
            " Select matching tags with update --afx TAG --px TAG"
        )


def check_tree(path, name, entry):
    if tree_digest(path) != entry["tree_sha256"]:
        raise ComponentError(f"{name}: local copy differs from locked release")


def verify(root, lock, *, missing_ok=False):
    base = root / "components"
    if link(base):
        raise ComponentError("Linked components directory")
    for name, entry in lock["components"].items():
        path = base / name
        if missing_ok and not path.exists() and not link(path):
            continue
        check_tree(path, name, entry)
    if not missing_ok:
        check_pair({name: base / name for name in NAMES}, lock)


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True
    ).strip()


def local_archive(local_root, name, tag, archive, expected=None):
    repo = local_root / name
    if git(repo, "remote", "get-url", "origin") != repo_url(name):
        raise ComponentError(f"{name}: unexpected Git remote")
    commit = git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if not COMMIT.fullmatch(commit) or (
        expected is not None and commit != expected
    ):
        raise ComponentError(f"{name}: tag does not match the locked commit")
    # Archive from immutable Git objects, never from a potentially dirty
    # working tree. Keep stored bytes: ignore core.autocrlf from the clone.
    git(
        repo,
        "-c",
        "core.autocrlf=false",
        "archive",
        "--format=zip",
        f"--prefix={name}/",
        f"--output={archive}",
        commit,
    )
    return commit


def download_archive(url, archive):
    request = urllib.request.Request(
        url, headers={"User-Agent": "Ppaaaaa-component-manager/1"}
    )
    with (
        urllib.request.urlopen(request, timeout=30) as response,
        archive.open("xb") as output,
    ):
        final = urlparse(response.geturl())
        if final.scheme != "https" or final.hostname not in (
            "github.com",
            "codeload.github.com",
        ):
            raise ComponentError("Unexpected archive host")
        total = 0
        while chunk := response.read(64 * 1024):
            total += len(chunk)
            if total > MAX_ARCHIVE:
                raise ComponentError("Download size limit exceeded")
            output.write(chunk)


def install(root, stage, lock=None, names=NAMES):
    """Replace complete validated trees; roll back if a rename fails."""
    base = root / "components"
    if link(base):
        raise ComponentError("Linked components directory")
    base.mkdir(exist_ok=True)
    moved = []
    installed = []
    try:
        for name in names:
            target = base / name
            if link(target):
                raise ComponentError(f"Linked component: {name}")
            if target.exists():
                target.rename(stage / f"{name}.previous")
                moved.append(name)
            (stage / name).rename(target)
            installed.append(name)
        if lock is not None:
            pending = stage / "components.json"
            pending.write_text(
                json.dumps(lock, indent=2) + "\n", encoding="utf-8"
            )
            pending.replace(root / "components.json")
    except Exception:
        for name in reversed(installed):
            (base / name).rename(stage / name)
        for name in reversed(moved):
            (stage / f"{name}.previous").rename(base / name)
        raise


def github(name, endpoint):
    url = f"https://api.github.com/repos/Animatic-Labs/{name}/{endpoint}"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            if response.geturl() != url:
                raise ComponentError(f"{name}: unexpected GitHub redirect")
            data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise ComponentError(f"{name}: oversized GitHub response")
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ValueError("invalid GitHub response")
            return result
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ComponentError(
            f"Release check incomplete: {name} {endpoint}: {exc}"
        ) from exc


def check_release(root, lock):
    errors = []
    static = root / "static"
    for name, entry in lock["components"].items():
        tag = entry["tag"]
        try:
            if link(static) or tree_digest(
                static / name.lower()
            ) != tree_digest(root / "components" / name / "web"):
                raise ComponentError(
                    f"{name}: collected static files differ from lock"
                )
        except (ComponentError, OSError) as exc:
            errors.append(str(exc))
        try:
            obj = github(name, f"git/ref/tags/{tag}")["object"]
            if obj["type"] == "tag" and COMMIT.fullmatch(obj["sha"]):
                obj = github(name, "git/tags/" + obj["sha"])["object"]
            if obj["type"] != "commit" or obj["sha"] != entry["commit"]:
                raise ComponentError(
                    f"{name}: remote {tag} does not match locked commit"
                )
        except (ComponentError, KeyError, TypeError) as exc:
            errors.append(f"{name} tag: {exc}")
        try:
            release = github(name, f"releases/tags/{tag}")
            if (
                release["tag_name"] != tag
                or release["draft"] is not False
                or release["prerelease"] is not False
            ):
                raise ComponentError(f"Missing stable release {tag}")
        except (ComponentError, KeyError, TypeError) as exc:
            errors.append(f"{name} GitHub Release: {exc}")
    if errors:
        raise ComponentError("Release not verified:\n" + "\n".join(errors))


def status(root, lock):
    print("Local only. Remote tags and GitHub Releases not checked.")
    for name, entry in lock["components"].items():
        print(
            f"{name} {entry['tag']} {entry['commit']} required API {
                API[name][1]
            }"
        )
        repo = root.parent / name
        try:
            if (
                link(repo)
                or link(repo / "web")
                or not (repo / ".git").exists()
            ):
                raise ComponentError("no local checkout")
            state = "dirty" if git(repo, "status", "--porcelain") else "clean"
            print(
                f"  sibling {git(repo, 'rev-parse', 'HEAD')} {state}, API {
                    check_api(name, repo / 'web')
                }"
            )
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"  sibling: {exc}")
    verify(root, lock)
    for name, entry in lock["components"].items():
        print(
            f"{name} pinned API {
                check_api(name, root / 'components' / name / 'web', entry)
            }"
        )
    print("Pinned integrity and compatibility OK")


def update_tags(args):
    if args.component or args.tag:
        if not args.component or not args.tag or args.afx or args.px:
            raise ComponentError(
                "Use update afx TAG,"
                " update px TAG or update --afx TAG --px TAG"
            )
        return {FLAGS[args.component]: args.tag}
    if not args.afx or not args.px:
        raise ComponentError("Both --afx and --px are required for a pair")
    return dict(zip(NAMES, (args.afx, args.px)))


def run(args, root=ROOT):
    if args.command == "status":
        return status(root, read_lock(root))
    if args.command == "verify":
        lock = read_lock(root)
        verify(root, lock)
        if getattr(args, "release", False):
            check_release(root, lock)
            print(
                "Remote tags, GitHub Releases"
                " and collected static files verified"
            )
        print("Component releases verified")
        return
    lock_path = root / "components.json"
    if link(lock_path):
        raise ComponentError("Linked components.json")
    original = lock_path.read_bytes() if lock_path.exists() else None
    pinning = args.command == "pin"
    names = NAMES
    if args.command == "update":
        tags = update_tags(args)
        names = tuple(tags)
        pinning = True
        lock = read_lock(root)
        verify(root, lock)
    elif pinning:
        if lock_path.exists():
            verify(root, read_lock(root))
        elif any((root / "components" / name).exists() for name in NAMES):
            raise ComponentError("Refusing to overwrite an unlocked component")
        lock = {"schema": 1, "components": {}}
        tags = dict(zip(NAMES, (args.animatefx, args.panetix)))
    else:
        lock = read_lock(root)
        verify(root, lock, missing_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".component-stage-", dir=root
    ) as temporary:
        stage = Path(temporary)
        for name in names:
            archive = stage / f"{name}.zip"
            target = stage / name
            if pinning:
                tag = tags[name]
                if not TAG.fullmatch(tag):
                    raise ComponentError(f"Invalid tag: {tag}")
                commit = local_archive(args.local_root, name, tag, archive)
                extract_archive(archive, target)
                lock["components"][name] = {
                    "tag": tag,
                    "commit": commit,
                    "repository": repo_url(name),
                    "archive": archive_url(name, commit),
                    "tree_sha256": tree_digest(target),
                }
            else:
                entry = lock["components"][name]
                if args.local_root:
                    local_archive(
                        args.local_root,
                        name,
                        entry["tag"],
                        archive,
                        entry["commit"],
                    )
                else:
                    download_archive(entry["archive"], archive)
                extract_archive(archive, target)
                if tree_digest(target) != entry["tree_sha256"]:
                    raise ComponentError(
                        f"{name}: archive content checksum mismatch"
                    )
        paths = {
            name: (stage if name in names else root / "components") / name
            for name in NAMES
        }
        check_pair(paths, lock)
        if (
            link(lock_path)
            or (lock_path.read_bytes() if lock_path.exists() else None)
            != original
        ):
            raise ComponentError("components.json changed during preparation")
        if original is not None:
            verify(root, read_lock(root), missing_ok=not pinning)
        elif any((root / "components" / n).exists() for n in NAMES):
            raise ComponentError(
                "Unlocked component appeared during preparation"
            )
        install(root, stage, lock if pinning else None, names)
    verify(root, lock)
    for name, entry in lock["components"].items():
        print(f"{name} {entry['tag']}: {entry['commit']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "status", help="inspect pinned and sibling copies offline"
    )
    check = commands.add_parser(
        "verify", help="verify the committed copies offline"
    )
    check.add_argument(
        "--release",
        action="store_true",
        help="also check static files and GitHub",
    )
    update = commands.add_parser(
        "update", help="update one or both local release tags"
    )
    update.add_argument("component", nargs="?", choices=FLAGS)
    update.add_argument("tag", nargs="?")
    update.add_argument("--afx")
    update.add_argument("--px")
    update.add_argument("--local-root", type=Path, default=ROOT.parent)
    sync = commands.add_parser("sync", help="restore the pinned releases")
    sync.add_argument(
        "--local-root",
        type=Path,
        help="use local Git archives instead of GitHub",
    )
    pin = commands.add_parser(
        "pin", help="pin new release tags from trusted local repositories"
    )
    pin.add_argument("--local-root", type=Path, required=True)
    pin.add_argument("--animatefx", required=True)
    pin.add_argument("--panetix", required=True)
    try:
        run(parser.parse_args())
    except (
        ComponentError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        http.client.HTTPException,
        zipfile.BadZipFile,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
