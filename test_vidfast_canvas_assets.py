#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VidFast 画布托管素材仓库的离线安全测试。"""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import vidfast_canvas_assets
from vidfast_canvas_assets import (
    CanvasAssetError,
    CanvasAssetStore,
)
from vidfast_canvas_store import CanvasStore


PNG_BYTES = b"\x89PNG\r\n\x1a\nmanaged-image-content"


class CanvasAssetStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = 1000
        canvas_ids = iter(("canvas-1", "canvas-2"))
        self.canvases = CanvasStore(
            self.root / "canvas-data",
            clock=lambda: self.now,
            id_factory=lambda: next(canvas_ids),
        )
        asset_ids = iter(("asset-1", "asset-2", "asset-3", "asset-4"))
        self.probed_mime = "image/png"
        self.assets = CanvasAssetStore(
            self.root / "asset-data",
            self.canvases,
            clock=lambda: self.now,
            id_factory=lambda: next(asset_ids),
            mime_probe=lambda _path: self.probed_mime,
        )

    def _import_png(self, filename="face.png", data=PNG_BYTES):
        return self.assets.import_bytes(
            "default", filename, "image/png", data)

    def _save_canvas_with_asset(self, asset_id):
        canvas = self.canvases.create_canvas("default", "C")
        return self.canvases.save_canvas(canvas["id"], 0, {
            "title": "C",
            "nodes": [{
                "id": "node-1", "type": "asset",
                "position": {"x": 0, "y": 0},
                "data": {"asset_id": asset_id},
            }],
            "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })

    def test_import_uses_managed_id_and_never_persists_original_path(self):
        item = self._import_png("/Users/alice/secret/face.png")

        self.assertEqual(item["display_name"], "face.png")
        self.assertEqual(item["stored_name"], "asset-1.png")
        self.assertNotIn("/Users/alice", json.dumps(item))
        path, mime = self.assets.resolve_content(item["id"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_bytes(), PNG_BYTES)
        self.assertEqual(mime, "image/png")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(
            (self.root / "asset-data" / "assets.json").stat().st_mode & 0o777,
            0o600,
        )

    def test_mismatched_real_mime_is_rejected_without_leaving_files(self):
        self.probed_mime = "text/plain"

        with self.assertRaisesRegex(CanvasAssetError, "真实类型"):
            self.assets.import_bytes(
                "default", "fake.png", "image/png", b"not-an-image")

        self.assertEqual(self.assets.list(), [])
        self.assertEqual(
            list((self.root / "asset-data" / "assets").rglob("*")), [])

    def test_extension_declared_type_size_and_empty_content_are_validated(self):
        cases = (
            ("bad.exe", "image/png", PNG_BYTES, "扩展名"),
            ("face.png", "video/mp4", PNG_BYTES, "声明类型"),
            ("empty.png", "image/png", b"", "空文件"),
        )
        for filename, content_type, data, message in cases:
            with self.subTest(filename=filename):
                with self.assertRaisesRegex(CanvasAssetError, message):
                    self.assets.import_bytes(
                        "default", filename, content_type, data)
        with mock.patch.object(vidfast_canvas_assets, "MAX_IMPORT_BYTES", 4):
            with self.assertRaisesRegex(CanvasAssetError, "200 MB"):
                self.assets.import_bytes(
                    "default", "huge.png", "image/png", b"12345")

    def test_traversal_name_is_reduced_to_basename_and_hash_is_stable(self):
        first = self._import_png("../../secret.png")
        second = self._import_png("duplicate.png")

        expected = hashlib.sha256(PNG_BYTES).hexdigest()
        self.assertEqual(first["display_name"], "secret.png")
        self.assertEqual(first["sha256"], expected)
        self.assertEqual(second["sha256"], expected)
        self.assertNotEqual(first["id"], second["id"])
        rendered = (self.root / "asset-data" / "assets.json").read_text(
            encoding="utf-8")
        self.assertNotIn("..", rendered)

    def test_unknown_id_and_tampered_stored_name_are_rejected(self):
        item = self._import_png()
        with self.assertRaises(CanvasAssetError) as caught:
            self.assets.resolve_content("missing")
        self.assertEqual(caught.exception.code, "asset_not_found")

        metadata_path = self.root / "asset-data" / "assets.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["assets"][0]["stored_name"] = "../secret.png"
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        reloaded = CanvasAssetStore(
            self.root / "asset-data", self.canvases,
            mime_probe=lambda _path: "image/png",
        )
        with self.assertRaises(CanvasAssetError) as caught:
            reloaded.resolve_content(item["id"])
        self.assertEqual(caught.exception.code, "unsafe_asset_path")

    def test_symlink_replacing_registered_file_is_rejected(self):
        item = self._import_png()
        path, _mime = self.assets.resolve_content(item["id"])
        outside = self.root / "outside.png"
        outside.write_bytes(b"outside-secret")
        path.unlink()
        path.symlink_to(outside)

        with self.assertRaises(CanvasAssetError) as caught:
            self.assets.resolve_content(item["id"])

        self.assertEqual(caught.exception.code, "unsafe_asset_path")

    def test_trash_restore_and_final_purge_round_trip(self):
        item = self._import_png()
        trashed = self.assets.trash(item["id"])
        self.assertEqual(trashed["deleted_at"], 1000)
        self.assertEqual(self.assets.list(), [])
        self.assertEqual(self.assets.list(deleted=True)[0]["id"], item["id"])
        with self.assertRaises(CanvasAssetError):
            self.assets.resolve_content(item["id"])
        restored = self.assets.restore(item["id"])
        self.assertIsNone(restored["deleted_at"])
        self.assertEqual(self.assets.resolve_content(item["id"])[0].read_bytes(), PNG_BYTES)
        self.assets.trash(item["id"])
        self.assets.purge(item["id"])
        with self.assertRaises(CanvasAssetError) as caught:
            self.assets.get(item["id"], deleted=True)
        self.assertEqual(caught.exception.code, "asset_not_found")

    def test_referenced_asset_cannot_be_purged_until_reference_is_removed(self):
        item = self._import_png()
        canvas = self._save_canvas_with_asset(item["id"])
        self.assets.trash(item["id"])

        with self.assertRaisesRegex(CanvasAssetError, "仍被画布引用"):
            self.assets.purge(item["id"])

        self.canvases.save_canvas(canvas["id"], canvas["revision"], {
            "title": "C", "nodes": [], "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        })
        self.assets.purge(item["id"])
        self.assertEqual(self.assets.list(deleted=True), [])

    def test_project_filter_and_project_membership_are_enforced(self):
        project = self.canvases.create_project("P")
        self.probed_mime = "video/mp4"
        item = self.assets.import_bytes(
            project["id"], "clip.mp4", "video/mp4", b"video")
        self.assertEqual(item["kind"], "video")
        self.assertEqual(self.assets.list(project_id=project["id"]), [item])
        self.assertEqual(self.assets.list(project_id="default"), [])
        with self.assertRaises(CanvasAssetError) as caught:
            self.assets.import_bytes("missing", "x.png", "image/png", PNG_BYTES)
        self.assertEqual(caught.exception.code, "project_not_found")

    def test_long_lived_store_observes_asset_imported_by_another_process(self):
        other = CanvasAssetStore(
            self.root / "asset-data", self.canvases,
            clock=lambda: 1001, id_factory=lambda: "external-asset",
            mime_probe=lambda _path: "image/png")
        imported = other.import_bytes(
            "default", "mcp.png", "image/png", PNG_BYTES)

        self.assertEqual(self.assets.get(imported["id"])["display_name"], "mcp.png")
        self.assertEqual(self.assets.resolve_content(imported["id"])[0].read_bytes(),
                         PNG_BYTES)

    def test_rename_and_move_unreferenced_asset_preserve_managed_content(self):
        project = self.canvases.create_project("P")
        item = self._import_png()

        renamed = self.assets.rename(item["id"], "角色参考.png")
        moved = self.assets.move(item["id"], project["id"])

        self.assertEqual(renamed["display_name"], "角色参考.png")
        self.assertEqual(moved["project_id"], project["id"])
        path, mime = self.assets.resolve_content(item["id"])
        self.assertEqual(path.read_bytes(), PNG_BYTES)
        self.assertEqual(path.parent.name, project["id"])
        self.assertEqual(mime, "image/png")

    def test_referenced_asset_cannot_move_to_another_project(self):
        project = self.canvases.create_project("P")
        item = self._import_png()
        self._save_canvas_with_asset(item["id"])

        with self.assertRaises(CanvasAssetError) as caught:
            self.assets.move(item["id"], project["id"])

        self.assertEqual(caught.exception.code, "asset_referenced")
        self.assertEqual(self.assets.get(item["id"])["project_id"], "default")


if __name__ == "__main__":
    unittest.main()
