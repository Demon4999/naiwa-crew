from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PRESET = ROOT / "presets" / "naiwa-crew"
sys.path.insert(0, str(ROOT / "scripts"))
import build_preset as bp  # noqa: E402


def load_migrate():
    spec = importlib.util.spec_from_file_location("naiwa_migrate", PRESET / "migrate.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


migrate_mod = load_migrate()


def normalize_plugins(rows):
    """Drop the persona config and turn expressions into comparable tuples."""
    result = []
    for row in rows:
        if isinstance(row, dict):
            result.append(
                {
                    key: normalize_plugins(value)
                    for key, value in row.items()
                    if not (row.get("id") == "persona" and key == "config")
                }
            )
        elif isinstance(row, list):
            result.append(normalize_plugins(row))
        elif isinstance(row, bp.JsExpr):
            result.append(("js", row.expr))
        else:
            result.append(row)
    return result


class BundlePatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "cordis.patch.yml").read_text(encoding="utf-8")
        cls.doc = yaml.load(cls.text, Loader=bp.PresetLoader)

    def test_committed_patch_matches_generator(self):
        self.assertEqual(self.text, bp.build_patch())
        self.assertEqual(bp.main(["--check"]), 0)

    def test_single_preset_row(self):
        self.assertIsInstance(self.doc, list)
        self.assertEqual(len(self.doc), 1)
        self.assertIn("insert", self.doc[0])
        rows = self.doc[0]["insert"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], "preset-naiwa-crew")
        self.assertEqual(row["name"], "@deepseek-ai/dsh-agent-preset")
        config = row["config"]
        self.assertEqual(config["id"], "naiwa-crew")
        self.assertEqual(config["name"], "奶娃搬砖队")
        self.assertEqual(config["order"], 10)
        self.assertIn("先读后改", config["description"])
        self.assertIsInstance(config["plugins"], list)

    def test_persona_uses_prefix_with_full_source(self):
        plugins = self.doc[0]["insert"][0]["config"]["plugins"]
        persona_rows = [row for row in plugins if row.get("id") == "persona"]
        self.assertEqual(len(persona_rows), 1)
        persona = persona_rows[0]
        self.assertEqual(persona["name"], "@deepseek-ai/dsh-persona")
        self.assertEqual(set(persona["config"]), {"prefix"})
        expected = (PRESET / "persona.md").read_text(encoding="utf-8").rstrip() + "\n"
        self.assertEqual(persona["config"]["prefix"], expected)

    def test_plugin_ids_are_unique(self):
        plugins = self.doc[0]["insert"][0]["config"]["plugins"]
        ids = [row["id"] for row in plugins]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("tool-fs", ids)
        self.assertIn("tool-subagent", ids)
        self.assertIn("tool-web", ids)
        self.assertIn("planning", ids)
        self.assertIn("compaction", ids)

    def test_no_legacy_or_missing_plugin_packages(self):
        plugins = self.doc[0]["insert"][0]["config"]["plugins"]
        names = set()
        for row in plugins:
            names.add(row["name"])
            for child in row.get("config", []) if isinstance(row.get("config"), list) else []:
                names.add(child["name"])
        for banned in (
            "@deepseek-ai/dsh-workflow-worker-thread",
            "@deepseek-ai/dsh-tool-workflow",
            "@deepseek-ai/dsh-tool-ralph",
        ):
            self.assertNotIn(banned, names)
        for name in names:
            self.assertTrue(
                name == "cordis:group"
                or name == "naiwa-crew"
                or name.startswith("@deepseek-ai/dsh-"),
                f"unexpected plugin name {name}",
            )

    def test_platform_disabled_expressions_preserved(self):
        plugins = self.doc[0]["insert"][0]["config"]["plugins"]
        by_id = {row["id"]: row for row in plugins}
        shell_group = by_id["persistent-shell"]
        self.assertTrue(shell_group["group"])
        self.assertEqual(shell_group["isolate"], {"terminals": True})
        children = {row["id"]: row for row in shell_group["config"]}
        for shell_id in ("terminal-bash", "persistent-bash"):
            self.assertIsInstance(children[shell_id]["disabled"], bp.JsExpr)
            self.assertEqual(children[shell_id]["disabled"].expr, "process.platform === 'win32'")
        for shell_id in ("terminal-pwsh", "persistent-pwsh"):
            self.assertIsInstance(children[shell_id]["disabled"], bp.JsExpr)
            self.assertEqual(children[shell_id]["disabled"].expr, "process.platform !== 'win32'")
        self.assertEqual(children["terminal-pwsh"]["config"]["shellDialect"], "pwsh")
        skill_dirs = by_id["skill-filesystem"]["config"]["customSkillDirs"]
        self.assertIsInstance(skill_dirs[0], bp.JsExpr)
        self.assertIn("@deepseek-ai/dsh-agent-preset/package.json", skill_dirs[0].expr)
        self.assertEqual(len(skill_dirs), 2)
        self.assertIsInstance(skill_dirs[1], bp.JsExpr)
        self.assertIn("naiwa-crew/package.json", skill_dirs[1].expr)
        self.assertEqual(by_id["tool-scope"]["name"], "naiwa-crew")

    def test_group_children_are_preserved(self):
        plugins = self.doc[0]["insert"][0]["config"]["plugins"]
        by_id = {row["id"]: row for row in plugins}
        planning = by_id["planning"]
        self.assertTrue(planning["group"])
        self.assertEqual(planning["isolate"], {"planMode": True})
        self.assertEqual([child["id"] for child in planning["config"]], ["plan-mode"])
        compaction = by_id["compaction"]
        self.assertEqual(
            compaction["isolate"], {"compaction": True, "toolResultPruner": True}
        )
        self.assertEqual(
            [child["id"] for child in compaction["config"]],
            ["compaction-basic", "command-compact", "tool-result-pruner"],
        )
        basic = next(child for child in compaction["config"] if child["id"] == "compaction-basic")
        self.assertEqual(basic["config"]["thresholdRatio"], 0.8)
        self.assertEqual(basic["config"]["compactionRetries"], 0)
        self.assertLess(basic["config"]["retainRatio"], basic["config"]["thresholdRatio"])

    def test_matches_shipped_standard_mode_when_dsh_is_available(self):
        install_dir = os.environ.get("DSH_INSTALL_DIR")
        if not install_dir:
            self.skipTest("DSH_INSTALL_DIR not set; running outside a DSH installation")
        base = Path(install_dir)
        candidates = [
            base.parent / "dsh-web-app" / "presets" / "standard.patch.yml",
            base / "node_modules" / "@deepseek-ai" / "dsh-web-app" / "presets" / "standard.patch.yml",
        ]
        standard = next((path for path in candidates if path.is_file()), None)
        if standard is None:
            self.skipTest(f"shipped standard preset not found under {base}")
        std_doc = yaml.load(standard.read_text(encoding="utf-8"), Loader=bp.PresetLoader)
        std_plugins = std_doc[0]["insert"][0]["config"]["plugins"]
        our_plugins = self.doc[0]["insert"][0]["config"]["plugins"]

        def comparable(rows, exclude=()):
            kept = [row for row in rows if row.get("id") not in exclude]
            return normalize_plugins(kept)

        # The mode keeps the shipped standard chain, then adds its own prompt
        # pack and tool layer. Skill roots are deployment-specific by design.
        extra = {"tool-scope", "skill-filesystem"}
        self.assertEqual(
            comparable(our_plugins, extra),
            comparable(std_plugins, {"skill-filesystem"}),
        )


class BundleManifestTest(unittest.TestCase):
    def setUp(self):
        self.package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))

    def test_bundle_fields(self):
        self.assertEqual(self.package["name"], "naiwa-crew")
        self.assertEqual(self.package["engines"]["dsh"], "^0.4.0-rc.1")
        self.assertEqual(self.package["dsh"]["bundle"]["patch"], "./cordis.patch.yml")
        self.assertTrue((ROOT / "cordis.patch.yml").is_file())
        self.assertIn("cordis.patch.yml", self.package["files"])
        for entry in ("locale/*.json", "icon.svg", "docs", "presets/naiwa-crew"):
            self.assertIn(entry, self.package["files"])

    def test_exports_resolve_to_files(self):
        exports = self.package["exports"]
        self.assertIn("./package.json", exports)
        self.assertEqual(exports["./icon"], "./icon.svg")
        self.assertTrue((ROOT / exports["./icon"]).is_file())
        self.assertTrue((ROOT / "package.json").is_file())
        locales = sorted((ROOT / "locale").glob("*.json"))
        self.assertGreaterEqual({path.name for path in locales}, {"zh.json", "en.json"})
        for path in locales:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(data["meta"]["title"].strip())
            self.assertTrue(data["meta"]["description"].strip())
            self.assertLess(len(path.read_bytes()), 256 * 1024)

    def test_icon_is_small_svg(self):
        icon = (ROOT / "icon.svg").read_bytes()
        self.assertLess(len(icon), 256 * 1024)
        self.assertIn(b"<svg", icon)

    def test_docs_and_source_files_present(self):
        for relative in (
            "docs/DETAIL.md",
            "presets/naiwa-crew/persona.md",
            "presets/naiwa-crew/preset.yml",
            "presets/naiwa-crew/plugins.yml",
            "presets/naiwa-crew/migrate.py",
            "scripts/build_preset.py",
            ".github/workflows/ci.yml",
        ):
            self.assertTrue((ROOT / relative).is_file(), relative)
        for removed in (
            "presets/naiwa-crew/install.py",
            "presets/naiwa-crew/diagnose.py",
            "presets/naiwa-crew/apply_persona.py",
            "presets/naiwa-crew/composition.yml",
        ):
            self.assertFalse((ROOT / removed).exists(), removed)

    def test_plugin_manifest_has_no_stale_installer_refs(self):
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        preset = manifest["presets"]["naiwa-crew"]
        self.assertEqual(preset["dsh_bundle_patch"], "cordis.patch.yml")
        self.assertEqual(preset["migrate"], "presets/naiwa-crew/migrate.py")
        self.assertFalse(preset["requires_runtime"])
        for value in preset.values():
            if isinstance(value, str) and "/" in value:
                self.assertTrue((ROOT / value).is_file(), value)


SAMPLE_PROFILE = """\
# profile patch
- insert:
    - id: preset-standard
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: standard
        plugins:
          - id: tool-bash
            disabled: !!js process.platform === 'win32'

- id: preset-naiwa-crew
  name: '@deepseek-ai/dsh-agent-preset'
  config:
    id: naiwa-crew
    plugins:
      - id: persona
        config:
          text: |
            legacy persona
      - id: tool-ralph

- id: preset-other
  name: example
"""


class MigrateTest(unittest.TestCase):
    def test_removes_only_legacy_row(self):
        updated, removed = migrate_mod.remove_legacy_row(SAMPLE_PROFILE)
        self.assertTrue(removed)
        self.assertNotIn("preset-naiwa-crew", updated)
        self.assertNotIn("legacy persona", updated)
        self.assertIn("preset-standard", updated)
        self.assertIn("preset-other", updated)
        head, rest = SAMPLE_PROFILE.split("\n- id: preset-naiwa-crew", 1)
        tail = rest.split("- id: preset-other", 1)[1]
        self.assertEqual(updated, head + "\n- id: preset-other" + tail)

    def test_preserves_crlf_and_other_rows(self):
        text = SAMPLE_PROFILE.replace("\n", "\r\n")
        updated, removed = migrate_mod.remove_legacy_row(text)
        self.assertTrue(removed)
        self.assertNotIn("- id: preset-naiwa-crew", updated)
        self.assertNotIn("legacy persona", updated)
        self.assertIn("preset-standard", updated)
        self.assertIn("preset-other", updated)
        self.assertNotIn("\n", updated.replace("\r\n", ""))
        self.assertNotIn("\r", updated.replace("\r\n", ""))
        head, rest = text.split("\r\n- id: preset-naiwa-crew", 1)
        tail = rest.split("- id: preset-other", 1)[1]
        self.assertEqual(updated, head + "\r\n- id: preset-other" + tail)

    def test_no_legacy_row_is_noop(self):
        text = "- id: preset-standard\n  name: example\n"
        self.assertEqual(migrate_mod.remove_legacy_row(text), (text, False))

    def test_profile_without_trailing_newline(self):
        text = "- id: preset-naiwa-crew\n  name: old\n- id: keep\n"
        updated, removed = migrate_mod.remove_legacy_row(text)
        self.assertTrue(removed)
        self.assertEqual(updated, "- id: keep\n")

    def test_migrate_backs_up_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            patch = tmp_path / "cordis.patch.yml"
            patch.write_text(SAMPLE_PROFILE, encoding="utf-8", newline="")
            backup_dir = tmp_path / "backups"
            result = migrate_mod.migrate(patch, backup_dir=backup_dir)
            self.assertTrue(result["removed"])
            backup = Path(result["backup"])
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_text(encoding="utf-8"), SAMPLE_PROFILE)
            self.assertNotIn("preset-naiwa-crew", patch.read_text(encoding="utf-8"))

            backups_before = list(backup_dir.iterdir())
            second = migrate_mod.migrate(patch, backup_dir=backup_dir)
            self.assertFalse(second["removed"])
            self.assertIsNone(second["backup"])
            self.assertEqual(list(backup_dir.iterdir()), backups_before)

    def test_finds_profile_with_legacy_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            desktop = home / "profiles" / "desktop"
            other = home / "profiles" / "other"
            desktop.mkdir(parents=True)
            other.mkdir(parents=True)
            (desktop / "cordis.patch.yml").write_text(SAMPLE_PROFILE, encoding="utf-8")
            (other / "cordis.patch.yml").write_text("- id: keep\n", encoding="utf-8")
            found = migrate_mod.find_profile_patch(home=home)
            self.assertEqual(found, desktop / "cordis.patch.yml")

    def test_multiple_legacy_profiles_require_explicit_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for name in ("a", "b"):
                profile = home / "profiles" / name
                profile.mkdir(parents=True)
                (profile / "cordis.patch.yml").write_text(SAMPLE_PROFILE, encoding="utf-8")
            with self.assertRaises(RuntimeError):
                migrate_mod.find_profile_patch(home=home)
            self.assertEqual(
                migrate_mod.find_profile_patch(profile="a", home=home),
                home / "profiles" / "a" / "cordis.patch.yml",
            )

    def test_cli_on_explicit_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            patch = tmp_path / "cordis.patch.yml"
            patch.write_text(SAMPLE_PROFILE, encoding="utf-8")
            code = migrate_mod.main(
                ["--patch", str(patch), "--backup-dir", str(tmp_path / "bak")]
            )
            self.assertEqual(code, 0)
            self.assertNotIn("preset-naiwa-crew", patch.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
