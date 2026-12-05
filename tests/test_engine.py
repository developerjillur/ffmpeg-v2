from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

from ffv2 import engine
from ffv2.config import Settings
from ffv2.errors import FFV2Error
from ffv2.io import digest, fingerprint, same_identity, sha256_file, write_json
from test_safety import Workspace


class EngineTests(Workspace):
    def setUp(self):
        super().setUp()
        active_patch = patch("ffv2.engine.ACTIVE", self.root / "active-engine.json")
        active_patch.start()
        self.addCleanup(active_patch.stop)

    def selected(self):
        binary = self.root / "ffmpeg"
        binary.write_bytes(b"local binary integrity fixture")
        value = {"schema_version": 1, "install_prefix": str(self.root),
                 "binaries": {"ffmpeg": str(binary), "ffprobe": str(binary)},
                 "files": {str(binary): {"identity": fingerprint(binary), "sha256": sha256_file(binary)}}}
        value["selection_id"] = digest(value)
        write_json(engine.ACTIVE, value)
        return value, binary

    def test_changed_binary_or_manifest_invalidates_selection(self):
        value, binary = self.selected()
        self.assertEqual(engine.selection(verify_hashes=True), value)
        engine.assert_selection(value["selection_id"])
        with self.assertRaises(FFV2Error):
            engine.assert_selection("different-selected-engine")
        binary.write_bytes(b"changed fixture")
        with self.assertRaises(FFV2Error) as error:
            engine.selection()
        self.assertEqual(error.exception.code, "engine_changed")
        value["profile"] = "tampered"
        write_json(engine.ACTIVE, value)
        with self.assertRaises(FFV2Error) as error:
            engine.selection()
        self.assertEqual(error.exception.code, "engine_manifest_invalid")

    def test_optional_ffplay_does_not_relax_required_programs(self):
        value, binary = self.selected()
        value["binaries"]["ffplay"] = str(binary)
        value["selection_id"] = digest({k:v for k,v in value.items() if k != "selection_id"})
        write_json(engine.ACTIVE, value)
        self.assertEqual(engine.selection(), value)
        value["binaries"].pop("ffprobe")
        value["selection_id"] = digest({k:v for k,v in value.items() if k != "selection_id"})
        write_json(engine.ACTIVE, value)
        with self.assertRaises(FFV2Error):
            engine.selection()

    def test_extended_gate_binds_real_reports_and_rejects_wrong_candidate_or_fabricated_index(self):
        tests = {name:{"status":"pass"} for name in engine.PHASE2_REQUIRED}
        proof = self.root / "proof.json"
        index = self.root / "index.json"
        report = {"status":"completed", "install_prefix":str(self.root), "binary_version":"fixture", "tests":tests}
        write_json(proof, report)
        extended = {**report, "reports":[{"path":str(proof), "sha256":sha256_file(proof)}]}
        def save():
            write_json(index, extended)
            return {"binary_version":"fixture", "phase2_acceptance":{"path":str(index), "sha256":sha256_file(index)}}
        engine.verify_extended(save(), self.root)
        with self.assertRaises(FFV2Error):
            engine.verify_extended(save(), self.root / "another-candidate")
        extended["tests"] = {**tests,"vfr":{"status":"pass","frames":999}}
        with self.assertRaises(FFV2Error):
            engine.verify_extended(save(), self.root)
        extended["tests"] = tests
        verified = save()
        proof.write_text("changed after acceptance")
        with self.assertRaises(FFV2Error) as caught:
            engine.verify_extended(verified, self.root)
        self.assertEqual(caught.exception.code, "engine_extended_changed")

    def test_deactivation_retains_exact_previous_selection_and_env_wins(self):
        value, _ = self.selected()
        with patch.dict(os.environ, {"FFV2_FFMPEG": "/explicit/ffmpeg", "FFV2_FFPROBE": "/explicit/ffprobe"}):
            self.assertEqual(Settings.load().ffmpeg, "/explicit/ffmpeg")
        with patch('ffv2.config.Settings.load',return_value=self.settings), patch('ffv2.releases.PROJECT',self.root):
            result = engine.deactivate()
        self.assertEqual(json.loads(Path(result["retained_selection"]).read_text()), value)
        self.assertIsNone(engine.selection())

    def test_library_closure_rejects_unresolved_runtime_paths(self):
        binary = self.root / "binary"
        binary.write_bytes(b"library fixture")
        with patch("ffv2.engine.capture", return_value=(0, "binary:\n\t@rpath/libmissing.dylib (compatibility version 1.0.0)\n", "")):
            with self.assertRaises(FFV2Error) as error:
                engine.library_closure([binary])
        self.assertEqual(error.exception.code, "engine_library_unresolved")

    def test_retargeted_library_symlink_invalidates_selection_even_if_old_file_is_kept(self):
        value, binary = self.selected()
        alias = self.root / "lib-current"
        alias.symlink_to(binary)
        value["files"][str(binary)]["load_paths"] = [str(alias)]
        value["selection_id"] = digest({k: v for k, v in value.items() if k != "selection_id"})
        write_json(engine.ACTIVE, value)
        self.assertEqual(engine.selection(), value)
        other = self.root / "updated-library"
        other.write_bytes(binary.read_bytes())
        alias.unlink()
        alias.symlink_to(other)
        with self.assertRaises(FFV2Error) as error:
            engine.selection()
        self.assertEqual(error.exception.code, "engine_changed")


class SystemEngineTests(Workspace):
    def setUp(self):
        super().setUp()
        active_patch = patch("ffv2.engine.ACTIVE", self.root / "active-engine.json")
        active_patch.start()
        self.addCleanup(active_patch.stop)
        self.prefix = self.root / "prefix"
        (self.prefix / "bin").mkdir(parents=True)
        for name in ("ffmpeg", "ffprobe"):
            path = self.prefix / "bin" / name
            path.write_text("#!/bin/sh\necho 'ffmpeg version 9.0.2 Copyright'\n")
            path.chmod(0o755)

    def report(self, **changes):
        files = {str(p): {"identity": fingerprint(p), "sha256": sha256_file(p), "load_paths": [str(p)]}
                 for p in sorted((self.prefix / "bin").iterdir())}
        value = {"status": "completed", "engine_kind": "system", "install_prefix": str(self.prefix),
                 "binary_version": "9.0.2", "verified_files": files,
                 "tests": {name: {"status": "pass"} for name in engine.SYSTEM_EXPECTED}}
        value.update(changes)
        path = self.root / "report.json"
        write_json(path, value)
        return path

    def test_system_engine_needs_its_own_completed_verification(self):
        closure = lambda programs: {str(Path(p)): {"identity": fingerprint(Path(p)), "sha256": sha256_file(Path(p)),
                                                   "load_paths": [str(p)]} for p in programs}
        with patch("ffv2.engine.library_closure", closure), patch("ffv2.engine._write_selection", lambda value: value):
            for bad in ({"engine_kind": "native"}, {"binary_version": "8.1"}, {"status": "failed"},
                        {"tests": {"fixture": {"status": "pass"}}}):
                with self.assertRaises(FFV2Error):
                    engine.activate_system(self.report(**bad), prefix=self.prefix)
            value = engine.activate_system(self.report(), prefix=self.prefix)
        self.assertEqual(value["kind"], "system")
        self.assertEqual(set(value["binaries"]), {"ffmpeg", "ffprobe"})
        self.assertEqual(value["selection_id"], digest({k: v for k, v in value.items() if k != "selection_id"}))

    def test_system_release_requires_its_own_gate_set(self):
        from ffv2.releases import REQUIRED, REQUIRED_SYSTEM, required_gates
        self.assertEqual(required_gates({"kind": "system"}), REQUIRED_SYSTEM)
        self.assertEqual(required_gates({}), REQUIRED)
        self.assertIn("workflow_media", REQUIRED_SYSTEM)


class RestartIdentityTests(Workspace):
    """2026-12-05: at the owner's restart macOS gave the data volume a new device number (16777229 -> 16777230) and every
    stored identity of an unchanged file stopped matching, so the launcher refused its own engine (engine_changed). A
    stored identity is what survives a restart: inode, size and times, with the content checked by sha256."""

    def shifted(self):
        original = Path.stat

        class Shifted:
            def __init__(self, value):
                self._value = value

            def __getattr__(self, name):
                value = getattr(self._value, name)
                return value + 1 if name == "st_dev" else value

        def stat(path, *args, **kwargs):
            return Shifted(original(path, *args, **kwargs))
        return patch.object(Path, "stat", stat)

    def pinned(self, extra=None):
        prefix = self.root / "prefix"
        (prefix / "bin").mkdir(parents=True, exist_ok=True)
        files = {}
        for name in ("ffmpeg", "ffprobe"):
            path = prefix / "bin" / name
            path.write_text("#!/bin/sh\n")
            files[str(path)] = {"identity": {**fingerprint(path), **(extra or {})}, "sha256": sha256_file(path),
                                "load_paths": [str(path)]}
        value = {"schema_version": 1, "kind": "system", "install_prefix": str(prefix),
                 "binaries": {name: str(prefix / "bin" / name) for name in ("ffmpeg", "ffprobe")}, "files": files}
        value["selection_id"] = digest(value)
        manifest = self.root / "engine.json"
        write_json(manifest, value)
        return manifest, value

    def test_a_new_device_number_keeps_the_engine(self):
        manifest, value = self.pinned()
        with self.shifted(), patch("ffv2.engine.check_mounts", lambda path: None):
            self.assertEqual(engine.selection(path=manifest, verify_hashes=True)["selection_id"], value["selection_id"])

    def test_an_engine_pinned_before_0_7_2_still_matches_after_the_upgrade(self):
        # The owner's engine was pinned by 0.7.1, whose identities hold "device": with 0.7.2's fingerprint the
        # verification that would re-pin it refused itself (supervisor engine_changed, 2026-12-06 01:00).
        manifest, value = self.pinned({"device": 16777229})
        with self.shifted(), patch("ffv2.engine.check_mounts", lambda path: None):
            self.assertEqual(engine.selection(path=manifest, verify_hashes=True)["selection_id"], value["selection_id"])
        Path(value["binaries"]["ffmpeg"]).write_text("#!/bin/sh\nexit 1\n")
        with patch("ffv2.engine.check_mounts", lambda path: None), self.assertRaises(FFV2Error) as caught:
            engine.selection(path=manifest)
        self.assertEqual(caught.exception.code, "engine_changed")

    def test_a_legacy_device_is_ignored_and_nothing_else(self):
        current = {"inode": 7, "size": 3, "mtime_ns": 11}
        self.assertTrue(same_identity({**current, "device": 16777229}, current))
        self.assertTrue(same_identity(dict(current), current))
        self.assertFalse(same_identity({**current, "size": 4, "device": 16777229}, current))
        self.assertFalse(same_identity({**current, "ctime_ns": 5}, current))
        self.assertFalse(same_identity(None, current))

    def test_a_plan_source_recorded_before_0_7_2_still_matches(self):
        from ffv2.bindings import assert_sources, strong_identity
        path = self.root / "source.mov"
        path.write_bytes(b"media")
        source = {"path": str(path), "fingerprint": {**fingerprint(path), "device": 16777229},
                  "strong_identity": {**strong_identity(path), "device": 16777229}}
        with self.shifted(), patch("ffv2.config.check_mounts", lambda path: None):
            assert_sources({"source": source})

    def test_identities_survive_a_new_device_number_but_not_a_new_file(self):
        from ffv2.bindings import strong_identity
        path = self.root / "file.bin"
        path.write_bytes(b"one")
        before, strong = fingerprint(path), strong_identity(path)
        with self.shifted():
            self.assertEqual(fingerprint(path), before)
            self.assertEqual(strong_identity(path), strong)
        path.unlink()
        path.write_bytes(b"two")
        self.assertNotEqual(fingerprint(path), before)
