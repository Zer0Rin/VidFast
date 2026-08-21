#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for the versioned endpoint capability cache."""

import json
import tempfile
import unittest
from pathlib import Path

from vidfast_capabilities import CapabilityStore


class CapabilityStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "capabilities.json"
        self.store = CapabilityStore(self.path, clock=lambda: 1000)

    def test_records_are_isolated_by_normalized_full_key(self):
        self.store.put("https://a.example/v1/", "seedance-2.0",
                       "multipart", "image", 5000000, 4000000)
        self.assertEqual(
            self.store.get("https://a.example/v1", "seedance-2.0",
                           "multipart", "image")["safe_bytes"], 4000000)
        self.assertIsNone(self.store.get(
            "https://b.example/v1", "seedance-2.0", "multipart", "image"))
        self.assertIsNone(self.store.get(
            "https://a.example/v1", "minimax-h3", "multipart", "image"))
        self.assertIsNone(self.store.get(
            "https://a.example/v1", "seedance-2.0", "url", "image"))
        self.assertIsNone(self.store.get(
            "https://a.example/v1", "seedance-2.0", "multipart", "video"))

    def test_file_is_atomic_owner_only_and_contains_only_public_record_fields(self):
        self.store.put("https://a.example/v1", "seedance-2.0",
                       "multipart", "image", 5000000, 4000000)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(Path(str(self.path) + ".tmp").exists())
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["records"], [{
            "base_url": "https://a.example/v1",
            "model": "seedance-2.0", "transport": "multipart",
            "kind": "image", "observed_bytes": 5000000,
            "safe_bytes": 4000000, "checked_at": 1000,
            "source": "manual_probe", "probe_version": 1,
        }])
        text = self.path.read_text(encoding="utf-8").lower()
        self.assertNotIn("api_key", text)
        self.assertNotIn("authorization", text)

    def test_corrupt_file_is_backed_up_and_reports_warning(self):
        self.path.write_text("not-json", encoding="utf-8")
        store = CapabilityStore(self.path, clock=lambda: 1234)
        self.assertEqual(store.list(), [])
        self.assertIn("损坏", store.load_warning)
        backups = list(self.path.parent.glob("capabilities.corrupt-1234.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "not-json")
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)

    def test_invalid_result_does_not_replace_last_valid_record(self):
        self.store.put("https://a.example/v1", "seedance-2.0",
                       "multipart", "image", 5000000, 4000000)
        with self.assertRaises(ValueError):
            self.store.put("https://a.example/v1", "seedance-2.0",
                           "multipart", "image", 0, 0)
        with self.assertRaises(ValueError):
            self.store.put("https://a.example/v1", "seedance-2.0",
                           "multipart", "image", 4000000, 5000000)
        self.assertEqual(self.store.get(
            "https://a.example/v1", "seedance-2.0",
            "multipart", "image")["observed_bytes"], 5000000)

    def test_clear_removes_only_the_matching_record(self):
        self.store.put("https://a.example/v1", "seedance-2.0",
                       "multipart", "image", 5000000, 4000000)
        self.store.put("https://a.example/v1", "seedance-2.0",
                       "url", "image", 30000000, 25000000)
        self.assertTrue(self.store.clear(
            "https://a.example/v1", "seedance-2.0", "multipart", "image"))
        self.assertIsNone(self.store.get(
            "https://a.example/v1", "seedance-2.0", "multipart", "image"))
        self.assertIsNotNone(self.store.get(
            "https://a.example/v1", "seedance-2.0", "url", "image"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
