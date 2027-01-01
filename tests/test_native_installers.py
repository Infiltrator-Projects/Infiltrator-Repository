#!/usr/bin/env python3
"""Validate OFS/exFAT release admission and three backward-compatible snapshot views."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("publisher", ROOT / "scripts/publish-native-installers.py")
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class NativeInstallers(unittest.TestCase):
    """Qualify the real published artifact contract without weakening integrity."""

    def release(self, repository="Filesystem-OFS", version="0.1.18", extras=(), *, stem=None, package=None):
        name = stem or repository.lower()
        package = package or name
        names = [
            f"{name}-{version}-native-installer.run",
            f"{package}_{version}_amd64.deb",
            *extras,
        ]
        prefix = f"https://github.com/Infiltrator-Projects/{repository}/releases/download/v{version}/"
        return {
            "tag_name": "v" + version,
            "draft": False,
            "prerelease": False,
            "target_commitish": "a" * 40,
            "assets": [
                {"name": asset, "browser_download_url": prefix + asset,
                 "digest": "sha256:" + "c" * 64, "size": 100}
                for asset in names
            ],
        }

    def test_all_temporal_providers_use_their_standalone_names(self):
        entries = json.loads((ROOT / "catalogue/apps-source.json").read_text())
        providers = [e for e in entries if e["repo"].startswith(("Calendar-", "Clock-"))]
        self.assertEqual(len(providers), 54)
        for item in providers:
            repo, version = item["repo"], item["minimum_version"]
            with self.subTest(repository=repo):
                self.assertEqual(item["id"], repo.lower())
                publisher.verify(repo, item, self.release(repo, version))
                with self.assertRaises(ValueError):
                    publisher.verify(repo, item, self.release(repo, version, package="infiltrator-" + item["id"]))

    def test_ntfs_and_ufs1_use_the_unprefixed_name_throughout(self):
        entries = json.loads((ROOT / "catalogue/apps-source.json").read_text())
        for repository in ("Filesystem-NTFS", "Filesystem-UFS1"):
            item, = [e for e in entries if e["repo"] == repository]
            package = repository.lower()
            self.assertEqual(item["id"], package)
            release = self.release(repository, item["minimum_version"], package=package)
            filename = release["assets"][1]["name"]
            self.assertRegex(filename, item["deb_regex"])
            self.assertNotRegex("infiltrator-" + filename, item["deb_regex"])
            self.assertRegex(package, item["expected_package_regex"])
            self.assertNotRegex("infiltrator-" + package, item["expected_package_regex"])
            self.assertEqual(publisher.verify(repository, item, release)["assets"], release["assets"])
            with self.assertRaises(ValueError):
                publisher.verify(repository, dict(item, id="infiltrator-" + package), release)
            with self.assertRaises(ValueError):
                publisher.verify(repository, item, self.release(repository, item["minimum_version"], package="infiltrator-" + package))

    def test_filesystem_pair_uses_package_id_but_keeps_the_repository_origin(self):
        catalogue = json.loads((ROOT / "catalogue/apps-source.json").read_text())
        entries = {item["repo"]: item for item in catalogue}
        for repo, stem in (("Filesystem-XFS5", "filesystem-xfs"),
                           ("Filesystem-Swap1", "filesystem-swap"),
                           ("Filesystem-FOS", "filesystem-fosfat"),
                           ("Filesystem-SysV-R4", "filesystem-sysv")):
            with self.subTest(repository=repo):
                item = entries[repo]
                release = self.release(repo, "1.2.3", stem=stem)
                self.assertEqual(publisher.verify(repo, item, release)["assets"], release["assets"])
                with self.assertRaisesRegex(ValueError, "missing native RUN"):
                    publisher.verify(repo, item, self.release(repo, "1.2.3"))
                with self.assertRaisesRegex(ValueError, "invalid asset identity"):
                    publisher.verify(repo, item, self.release("Filesystem-OFS", "1.2.3", stem=stem))
                with self.assertRaisesRegex(ValueError, "disagrees with catalogue"):
                    publisher.verify(repo, dict(item, id="infiltrator-filesystem-other"), release)

    def test_manual_only_pair_stays_below_native_release_floor(self):
        repo = "Filesystem-VMFS6"
        entry, = [r for r in json.loads((ROOT / "catalogue/apps-source.json").read_text()) if r["repo"] == repo]
        with self.assertRaisesRegex(ValueError, "below the catalogue minimum"):
            publisher.verify(repo, entry, self.release(repo, "0.0.1"))
        self.assertEqual(publisher.verify(repo, entry, self.release(repo, "0.1.0"))["tag_name"],
                         "v0.1.0")

    def test_all_five_filesystems_accept_current_two_asset_release_contract(self):
        versions = {
            "Filesystem-FAT12": "0.1.30",
            "Filesystem-FAT16": "0.1.22",
            "Filesystem-FAT32": "0.1.18",
            "Filesystem-OFS": "0.1.18",
            "Filesystem-exFAT": "0.1.17",
        }
        for repository, version in versions.items():
            with self.subTest(repository=repository):
                release = self.release(repository, version)
                result = publisher.verify(repository, {}, release)
                self.assertEqual(result["tag_name"], "v" + version)
                self.assertEqual(result["target_commitish"], "a" * 40)
                self.assertEqual(
                    {asset["name"] for asset in result["assets"]},
                    {asset["name"] for asset in release["assets"]},
                )
                for manifest in ("SHA256SUMS", "SHA256SUMS.txt"):
                    with self.subTest(repository=repository, manifest=manifest):
                        with_manifest = self.release(repository, version, (manifest,))
                        publisher.verify(repository, {}, with_manifest)

    def test_filesystem_release_rejects_missing_or_unexpected_assets(self):
        release = self.release("Filesystem-FAT16", "0.1.22")
        for missing in release["assets"]:
            bad = copy.deepcopy(release)
            bad["assets"].remove(missing)
            with self.subTest(missing=missing["name"]), self.assertRaises(ValueError):
                publisher.verify("Filesystem-FAT16", {}, bad)

        for unexpected in ("FAT16.efi", "fat16-linux-6.12.107.ko",
                           "FAT16.so", "unrelated-package.deb"):
            bad = self.release("Filesystem-FAT16", "0.1.22", (unexpected,))
            with self.subTest(extra=unexpected), self.assertRaisesRegex(ValueError, "expected one native RUN"):
                publisher.verify("Filesystem-FAT16", {}, bad)

        bad = self.release("Filesystem-exFAT", "0.1.17",
                           ("SHA256SUMS", "SHA256SUMS.txt"))
        with self.assertRaises(ValueError):
            publisher.verify("Filesystem-exFAT", {}, bad)

    def test_filesystem_release_verifies_checksum_origin_size_and_revision(self):
        release = self.release()
        publisher.verify("Filesystem-OFS", {}, release)
        for revision in (None, "main", "a" * 12):
            with self.subTest(revision=revision), self.assertRaisesRegex(ValueError, "not pinned"):
                publisher.verify("Filesystem-OFS", {}, dict(release, target_commitish=revision))
        for field, value in (
            ("digest", None),
            ("digest", "sha256:" + "0" * 63),
            ("size", 0),
            ("browser_download_url", "https://example.invalid/replaced"),
        ):
            bad = copy.deepcopy(release)
            bad["assets"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                publisher.verify("Filesystem-OFS", {}, bad)
        duplicate = copy.deepcopy(release)
        duplicate["assets"].append(copy.deepcopy(duplicate["assets"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            publisher.verify("Filesystem-OFS", {}, duplicate)

    def test_temporal_release_accepts_two_assets_and_immutable_legacy_zip(self):
        for repository in ("Calendar-Gregorian", "Clock-Decimal"):
            version = "1.0.7"
            with self.subTest(repository=repository):
                base = self.release(repository, version)
                self.assertEqual(publisher.verify(repository, {}, base)["tag_name"], "v" + version)
                legacy = self.release(repository, version,
                                      (f"{repository.lower()}-{version}-source.zip",))
                publisher.verify(repository, {}, legacy)
                for missing in base["assets"]:
                    bad = copy.deepcopy(base)
                    bad["assets"].remove(missing)
                    with self.assertRaises(ValueError):
                        publisher.verify(repository, {}, bad)
                bad = self.release(repository, version, ("unrelated.zip",))
                with self.assertRaisesRegex(ValueError, "incomplete independent temporal"):
                    publisher.verify(repository, {}, bad)
                bad = copy.deepcopy(legacy)
                bad["assets"][-1]["digest"] = None
                with self.assertRaises(ValueError):
                    publisher.verify(repository, {}, bad)

    def test_full_catalogue_includes_new_optional_filesystem_and_rejects_duplicates(self):
        source = ROOT / "catalogue/apps-source.json"
        items = json.loads(source.read_text())
        self.assertIn("Filesystem-BFS", {item["repo"] for item in items})
        additional = {"repo": "Filesystem-Additional"}
        with tempfile.TemporaryDirectory() as tmp:
            catalogue = Path(tmp) / "catalogue.json"
            catalogue.write_text(json.dumps(items + [additional]))
            required = set(publisher.discover(catalogue)) | {"Boot", "Calendar"}
            def fetch(repo):
                if repo == "Filesystem-Additional":
                    raise RuntimeError("not independently released")
                return self.release(repo)
            with patch.object(publisher, "fetch", side_effect=fetch), patch.object(
                    publisher, "verify", side_effect=lambda repo, item, raw: raw):
                result = publisher.build_full(catalogue)
            self.assertIn("Filesystem-BFS", result["releases"])
            self.assertIn("Filesystem-Additional", result["pending"])
            self.assertTrue(required <= result["releases"].keys())
            manuals = {item["repo"] for item in items if item.get("documentation_only")}
            self.assertTrue(manuals)
            self.assertFalse(manuals & (result["releases"].keys() | result["pending"].keys()))
            self.assertFalse(result["releases"].keys() & result["pending"].keys())
            catalogue.write_text(json.dumps(items + [additional, additional]))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                publisher.build_full(catalogue)

    def test_default_output_is_v3(self):
        with patch.object(publisher, "build", return_value={"releases": {}}), patch.object(
                publisher, "write_snapshot") as write, patch("sys.argv", ["publisher"]):
            publisher.main()
        self.assertEqual(write.call_args.args[0], Path("public/catalogue/native-installers-v3.json"))

    def test_new_and_legacy_snapshots_share_exact_release_records(self):
        entries = publisher.discover(ROOT / "catalogue/apps-source.json")
        self.assertEqual(len(entries), 63)
        snapshot = {"schema": 1, "releases": {name: self.release() for name in entries}}
        with tempfile.TemporaryDirectory() as tmp:
            new, middle, old = [Path(tmp) / f"v{n}.json" for n in (3, 2, 1)]
            with patch.object(publisher, "build", return_value=snapshot), patch(
                    "sys.argv", ["publisher", "--output", str(new),
                                 "--v2-output", str(middle), "--legacy-output", str(old)]):
                publisher.main()
            modern, v2, legacy = [json.loads(p.read_text()) for p in (new, middle, old)]
            self.assertEqual(len(modern["releases"]), 63)
            self.assertEqual(len(v2["releases"]), 62)
            self.assertEqual(len(legacy["releases"]), 61)
            self.assertEqual(modern, snapshot)
            self.assertNotIn("Filesystem-exFAT", v2["releases"])
            self.assertNotIn("Filesystem-OFS", legacy["releases"])
            for name, release in v2["releases"].items():
                self.assertEqual(release, modern["releases"][name])
            for name, release in legacy["releases"].items():
                self.assertEqual(release, v2["releases"][name])


if __name__ == "__main__":
    unittest.main()
