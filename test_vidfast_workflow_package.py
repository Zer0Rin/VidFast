#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import base64
import io
import json
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

from vidfast_canvas_assets import CanvasAssetStore
from vidfast_canvas_store import CanvasStore
from vidfast_workflow_package import WorkflowPackageError, WorkflowPackageService


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMA"
    "ASsJTYQAAAAASUVORK5CYII=")


class WorkflowPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        ids = iter(("project1", "canvas1"))
        self.store = CanvasStore(self.root, id_factory=ids.__next__)
        self.project = self.store.create_project("工作流项目")
        asset_ids = iter(("asset1", "asset2", "asset3"))
        self.assets = CanvasAssetStore(
            self.root, self.store, id_factory=asset_ids.__next__,
            mime_probe=lambda _path: "image/png")
        self.asset = self.assets.import_bytes(
            "project1", "参考.png", "image/png", PNG)
        self.service = WorkflowPackageService(self.store, self.assets)
        self.workflow = {
            "schema_version": 1, "title": "可移植工作流",
            "nodes": [
                {"id": "asset-node", "type": "asset", "position": {"x": 0, "y": 0},
                 "data": {"asset_id": "asset1", "display_name": "参考.png", "kind": "image"}},
                {"id": "prompt-node", "type": "prompt", "position": {"x": 200, "y": 0},
                 "data": {"text": "纸船"}},
            ],
            "edges": [{"id": "edge1", "source": "asset-node", "target": "prompt-node"}],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        }

    def test_export_then_import_registers_asset_and_remaps_reference(self):
        archive = self.service.export_zip("project1", self.workflow)
        with zipfile.ZipFile(io.BytesIO(archive)) as package:
            self.assertEqual(set(package.namelist()), {
                "workflow.json", "assets.json", "assets/asset1.png",
            })
        imported = self.service.import_zip("project1", archive)
        asset_node = imported["nodes"][0]
        self.assertEqual(asset_node["data"]["asset_id"], "asset2")
        self.assertEqual(len(self.assets.list(project_id="project1")), 2)
        self.assertEqual(self.assets.resolve_content("asset2")[0].read_bytes(), PNG)

    def test_import_rejects_duplicate_traversal_symlink_and_bad_digest(self):
        cases = {}
        for label, name, external_attr in (
                ("duplicate", "workflow.json", 0),
                ("traversal", "../escape.png", 0),
                ("symlink", "assets/link.png", 0o120777 << 16)):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as package:
                package.writestr("workflow.json", json.dumps(self.workflow))
                package.writestr("assets.json", json.dumps({
                    "schema_version": 1, "assets": [],
                }))
                info = zipfile.ZipInfo(name)
                info.external_attr = external_attr
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    package.writestr(info, b"x")
            cases[label] = buffer.getvalue()
        for label, archive in cases.items():
            with self.subTest(label=label), self.assertRaises(WorkflowPackageError):
                self.service.import_zip("project1", archive)

        archive = self.service.export_zip("project1", self.workflow)
        source = zipfile.ZipFile(io.BytesIO(archive))
        buffer = io.BytesIO()
        with source, zipfile.ZipFile(buffer, "w") as target:
            for info in source.infolist():
                data = source.read(info.filename)
                target.writestr(info.filename, b"changed" if info.filename.startswith("assets/") else data)
        with self.assertRaises(WorkflowPackageError) as caught:
            self.service.import_zip("project1", buffer.getvalue())
        self.assertEqual(caught.exception.code, "asset_digest_mismatch")


if __name__ == "__main__":
    unittest.main()
