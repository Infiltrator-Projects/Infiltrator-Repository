#!/usr/bin/env python3
"""Regression checks for complete DEB coverage and a bounded OS installer set."""
import importlib.util
import json
import re
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


coverage = load("deb_coverage", ROOT / "tests/test_latest_release_deb_coverage.py")
publisher = load("native_publisher", ROOT / "scripts/publish-native-installers.py")


def entry(number):
    return {"owner": {"login": coverage.ORG}, "name": f"Repository-{number:03d}"}


class CatalogueCoverage(unittest.TestCase):
    def test_provider_package_and_filename_match_their_repository(self):
        aliases = {"Filesystem-Swap1": "filesystem-swap", "Filesystem-XFS5": "filesystem-xfs",
                   "Filesystem-FOS": "filesystem-fosfat", "Filesystem-SysV-R4": "filesystem-sysv"}
        entries = json.loads((ROOT / "catalogue/apps-source.json").read_text())
        selected = [e for e in entries if e["repo"].startswith(
            ("Calendar-", "Clock-", "Filesystem-", "Image-", "Audio-", "Video-", "Archive-", "Document-"))
            and e["repo"] not in {"Image-Viewer", "Filesystem-EXT"} and not e["id"].startswith("infiltrator-manual-")]
        self.assertEqual(len(selected), 127)
        for item in selected:
            repo = item["repo"]
            with self.subTest(repository=repo):
                name = aliases.get(repo, repo.lower())
                self.assertEqual(item["id"], name)
                filename = name + "_1.0.0_amd64.deb"
                for key, value in (("deb_regex", filename), ("expected_package_regex", name)):
                    self.assertRegex(value, item[key])
                    self.assertNotRegex("infiltrator-" + value, item[key])
                    self.assertNotRegex("sample-" + value, item[key])

    def test_storage_libraries_have_distinct_packages_and_paths(self):
        entries = json.loads((ROOT / "catalogue/apps-source.json").read_text())
        for repo in ("Expansion", "Filesystem", "DOS"):
            with self.subTest(repository=repo):
                item, = [e for e in entries if e["repo"] == repo]
                name = repo.lower()
                self.assertEqual(item["id"], name)
                self.assertEqual(item["installed_path"], f"/System/Libraries/{repo}.so")
                self.assertEqual(item["expected_architecture"], "amd64")
                self.assertFalse(item.get("optional_until_release"))
                asset = f"{name}_0.1.0_amd64.deb"
                self.assertEqual([e["id"] for e in entries
                                  if re.fullmatch(e.get("deb_regex", "(?!)"), asset)], [name])
                self.assertEqual([e["id"] for e in entries
                                  if re.fullmatch(e["expected_package_regex"], name)], [name])

    def test_xfs_and_swap_variants_have_distinct_required_packages(self):
        entries = json.loads((ROOT / "catalogue/apps-source.json").read_text())
        for variant, stem in (("XFS4", "xfs4"), ("XFS5", "xfs"),
                              ("Swap0", "swap0"), ("Swap1", "swap")):
            with self.subTest(variant=variant):
                repo = "Filesystem-" + variant
                package = "filesystem-" + stem
                item, = [e for e in entries if e["repo"] == repo]
                self.assertEqual(item["id"], package)
                self.assertEqual(item["name"], variant)
                self.assertEqual(item["category"], "Filesystems")
                self.assertEqual(item["expected_architecture"], "amd64")
                self.assertFalse(item.get("optional_until_release"))
                asset = f"{package}_{item['minimum_version']}_amd64.deb"
                self.assertEqual([e["id"] for e in entries
                                  if re.fullmatch(e.get("deb_regex", "(?!)"), asset)], [package])
                self.assertEqual([e["id"] for e in entries
                                  if re.fullmatch(e["expected_package_regex"], package)], [package])
                self.assertNotRegex(asset.replace("_amd64.", "_arm64."), item["deb_regex"])

    def test_vmfs6_runtime_required_in_apt_and_full_catalogue(self):
        catalogue = ROOT / "catalogue/apps-source.json"
        item, = [x for x in json.loads(catalogue.read_text()) if x["repo"] == "Filesystem-VMFS6"]
        self.assertEqual(item["id"], "filesystem-vmfs6")
        self.assertEqual(item["minimum_version"], "0.1.0")
        self.assertGreaterEqual(tuple(map(int, item["minimum_version"].split("."))), (0, 1, 0))
        self.assertFalse(item.get("optional_until_release"))
        self.assertEqual(item["name"], "VMFS6")
        self.assertIn("offline", item["description"].lower())
        self.assertRegex("filesystem-vmfs6_0.1.0_amd64.deb", item["deb_regex"])
        self.assertNotIn(item["repo"], publisher.discover(catalogue))

    def test_inventory_fetches_next_page_when_first_is_full(self):
        calls = []
        def fake_api(path):
            calls.append(path)
            return [entry(i) for i in range(100)] if path.endswith("&page=1") else [entry(100), entry(101)]
        with patch.object(coverage, "api_json", side_effect=fake_api):
            repos = coverage.org_repositories()
        self.assertEqual(len(repos), 102)
        self.assertEqual(len(calls), 2)
        self.assertIn("page=2", calls[1])

    def test_exactly_100_still_fetches_terminal_empty_page(self):
        with patch.object(coverage, "api_json", side_effect=[[entry(i) for i in range(100)], []]) as api:
            self.assertEqual(len(coverage.org_repositories()), 100)
        self.assertEqual(api.call_count, 2)

    def test_repeating_page_is_not_accepted_as_complete(self):
        pages = [[entry(i) for i in range(100)]] * 2
        with patch.object(coverage, "api_json", side_effect=pages):
            with self.assertRaisesRegex(ValueError, "duplicate"):
                coverage.org_repositories()

    def test_exfat_has_exactly_one_deb_rule_but_is_not_an_os_installer(self):
        entries = json.loads((ROOT / "catalogue/apps-source.json").read_text())
        exfat = [x for x in entries if x["repo"] == "Filesystem-exFAT"]
        self.assertEqual(len(exfat), 1)
        item = exfat[0]
        self.assertEqual(item["id"], "filesystem-exfat")
        self.assertEqual(item["minimum_version"], "0.1.0")
        self.assertGreaterEqual(tuple(map(int, item["minimum_version"].split("."))), (0, 1, 0))
        errors = []
        regex = coverage.compile_regex(item["deb_regex"], "exFAT", errors)
        coverage.validate_assets(coverage.ORG, item["repo"],
            ["filesystem-exfat_0.1.0_amd64.deb"], [(item["id"], regex)], errors)
        self.assertEqual(errors, [])
        os_entries = publisher.discover(ROOT / "catalogue/apps-source.json")
        self.assertEqual(len(os_entries), 63)
        self.assertIn("Filesystem-exFAT", os_entries)
        self.assertIn("Filesystem-exFAT", os_entries)
        self.assertIn("Filesystem-OFS", os_entries)


if __name__ == "__main__":
    unittest.main()
