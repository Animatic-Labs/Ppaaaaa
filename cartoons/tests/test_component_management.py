import json
import shutil
import stat
import tempfile
import unittest
import zipfile
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from scripts import manage_components as manager


class ComponentManagementTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / "component.zip"
        self.target = self.root / "target"

    def make_archive(self, extras=()):
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("release/web/index.html", b"<html>\n")
            for script, version in manager.API.values():
                archive.writestr(
                    "release/web/" + script,
                    'get apiVersion() { return "' + version + '"; }',
                )
            for name, data in extras:
                archive.writestr(name, data)

    def test_local_archive_disables_line_ending_conversion(self):
        calls = []

        def fake_git(repo, *args):
            calls.append(args)
            if args[:2] == ("remote", "get-url"):
                return manager.repo_url("AnimateFX")
            if args[:2] == ("rev-parse", "--verify"):
                return "a" * 40
            if "archive" in args:
                return ""
            self.fail(args)

        with patch.object(manager, "git", side_effect=fake_git):
            commit = manager.local_archive(
                self.root, "AnimateFX", "v1.0.0", self.archive
            )
        self.assertEqual(commit, "a" * 40)
        archive_args = next(args for args in calls if "archive" in args)
        self.assertEqual(
            archive_args[:3], ("-c", "core.autocrlf=false", "archive")
        )

    def test_digest_preserves_raw_content_and_detects_changes(self):
        self.make_archive([("release/README.md", b"hello\n")])
        manager.extract_archive(self.archive, self.target)
        digest = manager.tree_digest(self.target)
        self.assertEqual((self.target / "README.md").read_bytes(), b"hello\n")
        (self.target / "README.md").write_bytes(b"hello\r\n")
        self.assertNotEqual(manager.tree_digest(self.target), digest)

    def test_digest_independent_of_archive_order_and_root(self):
        self.make_archive([("release/README.md", b"hello")])
        manager.extract_archive(self.archive, self.target)
        with zipfile.ZipFile(
            self.archive, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for script, version in manager.API.values():
                archive.writestr(
                    "other/web/" + script,
                    'get apiVersion() { return "' + version + '"; }',
                )
            archive.writestr("other/README.md", b"hello")
            archive.writestr("other/web/index.html", b"<html>\n")
        other = self.root / "other"
        manager.extract_archive(self.archive, other)
        self.assertEqual(
            manager.tree_digest(self.target), manager.tree_digest(other)
        )

    def test_unsafe_archives_are_rejected(self):
        symlink = zipfile.ZipInfo("release/link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = [
            ("../outside", b"x"),
            ("release/../outside", b"x"),
            ("release/.git/config", b"x"),
            ("release/CON.txt", b"x"),
            ("release/web/INDEX.HTML", b"x"),
            ("release/Web/other", b"x"),
            ("other/file", b"x"),
            ("release/a:stream", b"x"),
            (symlink, b"/tmp"),
        ]
        for index, extra in enumerate(cases):
            with self.subTest(extra=extra[0]):
                self.make_archive([extra])
                with self.assertRaises(manager.ComponentError):
                    manager.extract_archive(
                        self.archive, self.root / f"bad-{index}"
                    )
        self.assertFalse((self.root / "outside").exists())

    def test_archive_size_bound(self):
        self.make_archive()
        with patch.object(manager, "MAX_ARCHIVE", 1):
            with self.assertRaises(manager.ComponentError):
                manager.extract_archive(self.archive, self.target)

    def test_lock_verification_and_modified_tree_rejected(self):
        components = {}
        for name in manager.NAMES:
            target = self.root / "components" / name
            self.make_archive([("release/web/ppaaaaa.js", b"codec")])
            manager.extract_archive(self.archive, target)
            commit = "a" * 64
            components[name] = {
                "tag": "v1.0.0",
                "commit": commit,
                "repository": manager.repo_url(name),
                "archive": manager.archive_url(name, commit),
                "tree_sha256": manager.tree_digest(target),
            }
        lock_path = self.root / "components.json"
        lock_path.write_text(
            json.dumps({"schema": 1, "components": components}),
            encoding="utf-8",
        )
        lock = manager.read_lock(self.root)
        manager.verify(self.root, lock)
        (self.root / "components/AnimateFX/web/extra.js").write_bytes(
            b"changed"
        )
        with self.assertRaisesRegex(manager.ComponentError, "differs"):
            manager.verify(self.root, lock, missing_ok=True)
        components["AnimateFX"]["archive"] = "https://example.com/archive.zip"
        lock_path.write_text(
            json.dumps({"schema": 1, "components": components}),
            encoding="utf-8",
        )
        with self.assertRaises(manager.ComponentError):
            manager.read_lock(self.root)

    def test_committed_release_copies_match_manifest(self):
        manager.verify(manager.ROOT, manager.read_lock(manager.ROOT))

    def test_sync_download_verifies_both_before_installing(self):
        self.make_archive([("release/web/ppaaaaa.js", b"codec")])
        manager.extract_archive(self.archive, self.target)
        source = self.archive.read_bytes()
        components = {}
        for name in manager.NAMES:
            commit = "a" * 64
            components[name] = {
                "tag": "v1.0.0",
                "commit": commit,
                "repository": manager.repo_url(name),
                "archive": manager.archive_url(name, commit),
                "tree_sha256": manager.tree_digest(self.target),
            }
        lock_path = self.root / "components.json"
        lock_path.write_text(
            json.dumps({"schema": 1, "components": components}),
            encoding="utf-8",
        )
        arguments = Namespace(command="sync", local_root=None)
        urls = []

        def fake_download(url, path):
            urls.append(url)
            path.write_bytes(source)

        with patch.object(
            manager, "download_archive", side_effect=fake_download
        ):
            manager.run(arguments, self.root)
        self.assertEqual(
            urls, [entry["archive"] for entry in components.values()]
        )
        manager.verify(self.root, manager.read_lock(self.root))

        def bad_second_download(url, path):
            if "/Panetix/" in url:
                self.make_archive([("release/web/ppaaaaa.js", b"bad codec")])
                path.write_bytes(self.archive.read_bytes())
            else:
                path.write_bytes(source)

        with patch.object(
            manager, "download_archive", side_effect=bad_second_download
        ):
            with self.assertRaisesRegex(
                manager.ComponentError, "checksum mismatch"
            ):
                manager.run(arguments, self.root)
        manager.verify(self.root, manager.read_lock(self.root))

    def fake_archive(self, root, name, tag, archive, expected=None):
        script, version = manager.API[name]
        with zipfile.ZipFile(archive, "w") as out:
            out.writestr("release/web/index.html", tag)
            out.writestr("release/web/ppaaaaa.js", self.codec)
            out.writestr(
                "release/web/" + script,
                'get apiVersion() { return "'
                + self.versions.get(name, version)
                + '"; }',
            )
        return tag[-1] * 40

    def pin(self):
        self.codec, self.versions = b"codec", {}
        mock = patch.object(
            manager, "local_archive", side_effect=self.fake_archive
        )
        self.addCleanup(mock.stop)
        self.archive_mock = mock.start()
        manager.run(
            Namespace(
                command="pin",
                local_root=self.root,
                animatefx="v1.0.1",
                panetix="v1.0.1",
            ),
            self.root,
        )
        return manager.read_lock(self.root)

    def update(self, component=None, tag=None, afx=None, px=None):
        manager.run(
            Namespace(
                command="update",
                component=component,
                tag=tag,
                afx=afx,
                px=px,
                local_root=self.root,
            ),
            self.root,
        )

    def test_update_one_or_pair(self):
        first = self.pin()
        self.archive_mock.reset_mock()
        self.update("afx", "v1.0.2")
        self.assertEqual(self.archive_mock.call_count, 1)
        second = manager.read_lock(self.root)
        self.assertEqual(
            first["components"]["Panetix"], second["components"]["Panetix"]
        )
        self.assertEqual(second["components"]["AnimateFX"]["tag"], "v1.0.2")
        self.codec = b"new"
        with self.assertRaisesRegex(
            manager.ComponentError, "Different codecs"
        ):
            self.update("px", "v1.0.3")
        manager.verify(self.root, second)
        self.update(afx="v1.0.4", px="v1.0.3")
        self.assertEqual(
            manager.read_lock(self.root)["components"]["Panetix"]["tag"],
            "v1.0.3",
        )

    def test_api_matrix_and_missing_tag(self):
        original = self.pin()
        for flag, name in manager.FLAGS.items():
            for value in ["", "0.9", "2.0", "1.01", "1.2.3"] + (
                ["1.0"] if flag == "afx" else []
            ):
                self.versions[name] = value
                with self.assertRaisesRegex(
                    manager.ComponentError, "required API"
                ):
                    self.update(flag, "v1.0.2")
                manager.verify(self.root, original)
            self.versions[name] = "1.10"
        self.update(afx="v1.0.2", px="v1.0.2")
        self.archive_mock.side_effect = manager.subprocess.CalledProcessError(
            1, "git"
        )
        with self.assertRaises(manager.subprocess.CalledProcessError):
            self.update("px", "v1.0.9")
        self.archive_mock.side_effect = lambda *args: args[3].write_bytes(
            b"bad"
        )
        with self.assertRaises(zipfile.BadZipFile):
            self.update("afx", "v1.0.9")
        manager.verify(self.root, manager.read_lock(self.root))

    def test_rollback_and_manual_changes(self):
        original = self.pin()
        with patch.object(Path, "replace", side_effect=OSError("locked")):
            with self.assertRaisesRegex(OSError, "locked"):
                self.update(afx="v1.0.3", px="v1.0.2")
        self.assertEqual(original, manager.read_lock(self.root))
        manager.verify(self.root, original)
        extra = self.root / "components/Panetix/web/local.js"
        extra.write_bytes(b"manual")
        with self.assertRaisesRegex(manager.ComponentError, "differs"):
            self.update("px", "v1.0.3")
        self.assertEqual(extra.read_bytes(), b"manual")

    def test_release_checks(self):
        lock = self.pin()
        for name in manager.NAMES:
            shutil.copytree(
                self.root / "components" / name / "web",
                self.root / "static" / name.lower(),
            )

        def remote(name, endpoint):
            if endpoint.startswith("git/ref"):
                return {"object": {"type": "tag", "sha": "2" * 40}}
            if endpoint.startswith("git/tags"):
                return {"object": {"type": "commit", "sha": "1" * 40}}
            return {"tag_name": "v1.0.1", "draft": False, "prerelease": False}

        with patch.object(manager, "github", side_effect=remote):
            manager.check_release(self.root, lock)
            (self.root / "static/panetix/extra.js").touch()
            with self.assertRaisesRegex(
                manager.ComponentError, "collected static"
            ):
                manager.check_release(self.root, lock)
        with patch.object(
            manager.urllib.request, "urlopen", side_effect=TimeoutError()
        ):
            with self.assertRaisesRegex(manager.ComponentError, "incomplete"):
                manager.check_release(self.root, lock)
        with patch.object(
            manager,
            "github",
            return_value={"object": {"type": "commit", "sha": "9" * 40}},
        ):
            with self.assertRaisesRegex(
                manager.ComponentError, "does not match"
            ) as err:
                manager.check_release(self.root, lock)
            self.assertIn("GitHub Release", str(err.exception))

    def test_api_missing_even_with_correct_hash(self):
        lock = self.pin()
        web = self.root / "components/AnimateFX/web"
        (web / "animate-fx.js").unlink()
        lock["components"]["AnimateFX"]["tree_sha256"] = manager.tree_digest(
            web.parent
        )
        with self.assertRaisesRegex(
            manager.ComponentError,
            "required API 1.2",
        ):
            manager.verify(self.root, lock)

    def test_pin_incompatible_keeps_old_pair(self):
        lock = self.pin()
        self.versions["Panetix"] = "2.0"
        with self.assertRaisesRegex(
            manager.ComponentError, "Panetix: required API"
        ):
            manager.run(
                Namespace(
                    command="pin",
                    local_root=self.root,
                    animatefx="v1.0.2",
                    panetix="v1.0.2",
                ),
                self.root,
            )
        self.assertEqual(lock, manager.read_lock(self.root))
        manager.verify(self.root, lock)
