import struct
import socket
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path

import vidfast_probe as probe_module
from vidfast_adapters import AdapterError, UploadTooLarge
from vidfast_probe import (
    ProbeAuthenticationError,
    ProbeCancelled,
    ProbeInconclusive,
    ProbeNetworkError,
    ProbeProviderRejected,
    UploadCapabilityProbe,
    make_probe_bmp,
)


MIB = 1024 * 1024


class FakeAdapter:
    supports_probe = True

    def __init__(self, limit, upload_error=None, cleanup_error=None,
                 group_id="group-probe-1", create_error=None):
        self.limit = limit
        self.upload_error = upload_error
        self.cleanup_error = cleanup_error
        self.group_id = group_id
        self.create_error = create_error
        self.group_ids = []
        self.deleted = []
        self.uploaded_sizes = []

    def create_asset_group(self, name):
        if self.create_error is not None:
            raise self.create_error
        self.group_ids.append(self.group_id)
        return self.group_id

    def upload_local_asset(self, group_id, path, parts=None):
        size = Path(path).stat().st_size
        self.uploaded_sizes.append(size)
        if self.upload_error is not None:
            raise self.upload_error
        if size > self.limit:
            raise UploadTooLarge("field file: file size exceeds limit")
        return f"asset-{size}"

    def delete_asset_group(self, group_id):
        self.deleted.append(group_id)
        if self.cleanup_error is not None:
            raise self.cleanup_error


class ProbeFileTests(unittest.TestCase):
    def test_bmp_is_valid_empty_image_near_target_with_legal_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "probe.bmp"
            actual = make_probe_bmp(path, MIB, min_edge=300, max_edge=6000)
            data = path.read_bytes()[:54]

        signature, declared_size, _, _, pixel_offset = struct.unpack(
            "<2sIHHI", data[:14])
        (dib_size, width, height, planes, bits_per_pixel, compression,
         image_bytes, _, _, _, _) = struct.unpack("<IIIHHIIIIII", data[14:54])
        self.assertEqual(signature, b"BM")
        self.assertEqual(declared_size, actual)
        self.assertEqual(pixel_offset, 54)
        self.assertEqual(dib_size, 40)
        self.assertTrue(300 <= width <= 6000)
        self.assertTrue(300 <= height <= 6000)
        self.assertEqual(planes, 1)
        self.assertEqual(bits_per_pixel, 24)
        self.assertEqual(compression, 0)
        self.assertEqual(image_bytes + 54, actual)
        self.assertLessEqual(actual, MIB)
        self.assertGreater(actual, MIB - 16 * 1024)


class ProbeTests(unittest.TestCase):
    def make_probe(self, adapter, directory):
        return UploadCapabilityProbe(
            adapter, Path(directory), max_bytes=32 * MIB,
            precision_bytes=512 * 1024, safe_ratio=0.8,
            min_edge=300, max_edge=6000)

    def run_failure(self, adapter):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(Exception) as caught:
                self.make_probe(adapter, directory).run(
                    threading.Event(), lambda stage, data: None)
        return caught.exception

    def test_terminal_failure_types_expose_stable_codes(self):
        expected = {
            "ProbeCancelled": "cancelled",
            "ProbeAuthenticationError": "authentication_failed",
            "ProbeNetworkError": "network_failed",
            "ProbeProviderRejected": "provider_rejected",
            "ProbeInconclusive": "inconclusive",
            "ProbeCacheError": "cache_failed",
        }
        base = getattr(probe_module, "ProbeError", None)
        self.assertIsNotNone(base)
        for name, code in expected.items():
            with self.subTest(name=name):
                error_type = getattr(probe_module, name, None)
                self.assertIsNotNone(error_type)
                self.assertTrue(issubclass(error_type, base))
                error = error_type()
                self.assertEqual(error.code, code)
                self.assertIsNone(error.cleanup_warning)

    def test_probe_converges_with_bounded_uploads_and_always_deletes_group(self):
        adapter = FakeAdapter(5 * MIB)
        progress = []
        with tempfile.TemporaryDirectory() as directory:
            result = self.make_probe(adapter, directory).run(
                threading.Event(), lambda stage, data: progress.append((stage, data)))

        self.assertLessEqual(result.observed_bytes, 5 * MIB)
        self.assertGreater(result.observed_bytes, 4 * MIB)
        self.assertEqual(result.safe_bytes, int(result.observed_bytes * 0.8))
        self.assertEqual(result.attempts, len(adapter.uploaded_sizes))
        self.assertLessEqual(result.attempts, 8)
        self.assertLessEqual(max(adapter.uploaded_sizes), 32 * MIB)
        self.assertLessEqual(adapter.uploaded_sizes[0], MIB)
        self.assertEqual(adapter.deleted, ["group-probe-1"])
        self.assertTrue(progress)

    def test_cancel_stops_new_uploads_and_still_cleans_group(self):
        adapter = FakeAdapter(5 * MIB)
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ProbeCancelled):
                self.make_probe(adapter, directory).run(
                    cancel, lambda stage, data: None)
        self.assertEqual(adapter.uploaded_sizes, [])
        self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_cancel_requested_from_progress_callback_prevents_that_upload(self):
        adapter = FakeAdapter(5 * MIB)
        cancel = threading.Event()

        def cancel_before_upload(stage, _data):
            if stage == "uploading":
                cancel.set()

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ProbeCancelled):
                self.make_probe(adapter, directory).run(
                    cancel, cancel_before_upload)
        self.assertEqual(adapter.uploaded_sizes, [])
        self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_baseline_size_failure_is_inconclusive(self):
        adapter = FakeAdapter(512 * 1024)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ProbeInconclusive, "基线"):
                self.make_probe(adapter, directory).run(
                    threading.Event(), lambda stage, data: None)
        self.assertEqual(len(adapter.uploaded_sizes), 1)
        self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_authentication_failure_is_typed_and_discards_provider_text(self):
        adapter = FakeAdapter(
            5 * MIB,
            upload_error=RuntimeError(
                "HTTP 401 Authorization=Bearer terminal-secret"))
        error = self.run_failure(adapter)
        self.assertIsInstance(error, ProbeAuthenticationError)
        self.assertEqual(str(error), "鉴权失败")
        self.assertNotIn("terminal-secret", repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_authentication_classification_uses_nested_structured_status(self):
        provider_error = RuntimeError("api_key=nested-secret")
        provider_error.http_status = 403
        wrapped = RuntimeError("provider wrapper nested-secret")
        wrapped.__cause__ = provider_error
        adapter = FakeAdapter(5 * MIB, upload_error=wrapped)

        error = self.run_failure(adapter)

        self.assertIsInstance(error, ProbeAuthenticationError)
        self.assertEqual(str(error), "鉴权失败")
        self.assertNotIn("nested-secret", repr(error))

    def test_group_creation_authentication_failure_is_typed(self):
        error = RuntimeError("HTTP 403 api_key=group-secret")
        error.http_status = 403
        adapter = FakeAdapter(5 * MIB, create_error=error)

        failure = self.run_failure(adapter)

        self.assertIsInstance(failure, ProbeAuthenticationError)
        self.assertEqual(adapter.deleted, [])
        self.assertNotIn("group-secret", repr(failure))

    def test_network_dns_and_proxy_failures_are_typed_and_safe(self):
        cases = (
            urllib.error.URLError(
                socket.gaierror(-2, "dns-secret.invalid not known")),
            RuntimeError(
                "网络请求失败: proxy Authorization=Bearer proxy-secret"),
            TimeoutError("timeout-secret"),
        )
        for provider_error in cases:
            with self.subTest(error_type=type(provider_error).__name__):
                adapter = FakeAdapter(5 * MIB, upload_error=provider_error)
                error = self.run_failure(adapter)
                self.assertIsInstance(error, ProbeNetworkError)
                self.assertEqual(str(error), "网络、DNS 或代理连接失败")
                for secret in ("dns-secret", "proxy-secret", "timeout-secret"):
                    self.assertNotIn(secret, repr(error))
                self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_structured_http_rejection_is_typed_and_safe(self):
        provider_error = RuntimeError(
            "HTTP 422 provider denied api_key=provider-secret")
        provider_error.http_status = 422
        provider_error.provider_code = "invalid_image"
        provider_error.provider_message = "api_key=provider-secret"
        provider_error.field_location = ("body", "file")
        adapter = FakeAdapter(5 * MIB, upload_error=provider_error)

        error = self.run_failure(adapter)

        self.assertIsInstance(error, ProbeProviderRejected)
        self.assertEqual(str(error), "平台拒绝素材上传")
        self.assertNotIn("provider-secret", repr(error))
        self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_adapter_business_rejection_without_http_status_is_typed(self):
        adapter = FakeAdapter(
            5 * MIB,
            upload_error=AdapterError(
                "provider rejected Authorization=Bearer business-secret"))

        error = self.run_failure(adapter)

        self.assertIsInstance(error, ProbeProviderRejected)
        self.assertEqual(str(error), "平台拒绝素材上传")
        self.assertNotIn("business-secret", repr(error))
        self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_remote_probe_error_cannot_supply_public_text_or_warning(self):
        adapter = FakeAdapter(
            5 * MIB,
            upload_error=ProbeProviderRejected(
                "Authorization=Bearer typed-secret",
                cleanup_warning="api_key=warning-secret"))

        error = self.run_failure(adapter)

        self.assertIsInstance(error, ProbeProviderRejected)
        self.assertEqual(str(error), "平台拒绝素材上传")
        self.assertIsNone(error.cleanup_warning)
        self.assertNotIn("typed-secret", repr(error))
        self.assertNotIn("warning-secret", repr(error))

    def test_unstructured_non_size_failure_remains_safe_and_inconclusive(self):
        adapter = FakeAdapter(
            5 * MIB,
            upload_error=RuntimeError("opaque failure terminal-secret"))

        error = self.run_failure(adapter)

        self.assertIsInstance(error, ProbeInconclusive)
        self.assertEqual(str(error), "上传检测遇到非大小错误，检测无结论")
        self.assertNotIn("terminal-secret", repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertEqual(adapter.deleted, ["group-probe-1"])

    def test_local_probe_setup_failure_is_safe_and_inconclusive(self):
        adapter = FakeAdapter(5 * MIB)
        with tempfile.TemporaryDirectory() as directory:
            blocked_work_dir = Path(directory) / "private-work-dir"
            blocked_work_dir.write_bytes(b"occupied")
            probe = self.make_probe(adapter, blocked_work_dir)
            with self.assertRaises(Exception) as caught:
                probe.run(threading.Event(), lambda stage, data: None)

        self.assertIsInstance(caught.exception, ProbeInconclusive)
        self.assertEqual(str(caught.exception),
                         "检测没有得到有效上传上限")
        self.assertNotIn("private-work-dir", repr(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual(adapter.group_ids, [])
        self.assertEqual(adapter.deleted, [])

    def test_cleanup_failure_keeps_valid_result_and_validated_group_id(self):
        adapter = FakeAdapter(
            5 * MIB, cleanup_error=RuntimeError("delete failed"))
        with tempfile.TemporaryDirectory() as directory:
            result = self.make_probe(adapter, directory).run(
                threading.Event(), lambda stage, data: None)
        self.assertGreater(result.observed_bytes, 0)
        self.assertIn("group-probe-1", result.cleanup_warning)
        self.assertNotIn("delete failed", result.cleanup_warning)

    def test_cancel_with_delete_failure_keeps_safe_cleanup_warning(self):
        adapter = FakeAdapter(
            5 * MIB,
            cleanup_error=RuntimeError("delete api_key=cleanup-secret"))
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ProbeCancelled) as caught:
                self.make_probe(adapter, directory).run(
                    cancel, lambda stage, data: None)

        self.assertEqual(
            caught.exception.cleanup_warning,
            "临时素材组未能删除：group-probe-1")
        self.assertNotIn("cleanup-secret", caught.exception.cleanup_warning)
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)

    def test_each_failure_category_keeps_cleanup_warning_when_delete_also_fails(self):
        authentication = RuntimeError("HTTP 401 auth-secret")
        network = TimeoutError("network-secret")
        provider = RuntimeError("HTTP 422 provider-secret")
        provider.http_status = 422
        inconclusive = RuntimeError("opaque inconclusive-secret")
        cases = (
            (authentication, ProbeAuthenticationError),
            (network, ProbeNetworkError),
            (provider, ProbeProviderRejected),
            (inconclusive, ProbeInconclusive),
        )
        for primary_error, expected_type in cases:
            with self.subTest(category=expected_type.__name__):
                adapter = FakeAdapter(
                    5 * MIB,
                    upload_error=primary_error,
                    cleanup_error=RuntimeError(
                        "delete Authorization=Bearer cleanup-secret"))
                error = self.run_failure(adapter)
                self.assertIsInstance(error, expected_type)
                self.assertEqual(
                    error.cleanup_warning,
                    "临时素材组未能删除：group-probe-1")
                for secret in (
                        "auth-secret", "network-secret", "provider-secret",
                        "inconclusive-secret", "cleanup-secret"):
                    self.assertNotIn(secret, repr(error))
                    self.assertNotIn(secret, error.cleanup_warning)
                self.assertIsNone(error.__cause__)
                self.assertIsNone(error.__context__)

    def test_cache_failure_type_can_carry_result_cleanup_warning(self):
        adapter = FakeAdapter(
            5 * MIB, cleanup_error=RuntimeError("delete failed"))
        with tempfile.TemporaryDirectory() as directory:
            result = self.make_probe(adapter, directory).run(
                threading.Event(), lambda stage, data: None)

        cache_error_type = getattr(probe_module, "ProbeCacheError", None)
        self.assertIsNotNone(cache_error_type)
        cache_error = cache_error_type().with_cleanup_warning(
            result.cleanup_warning)
        self.assertEqual(cache_error.code, "cache_failed")
        self.assertEqual(cache_error.cleanup_warning, result.cleanup_warning)
        self.assertEqual(str(cache_error), "检测结果保存失败")

    def test_malicious_group_id_is_inconclusive_and_never_uploaded_or_exposed(self):
        invalid_ids = (
            123,
            "group-bad\r\nAuthorization: Bearer forged-secret",
            "group/unsafe",
            "g" * 129,
        )
        for group_id in invalid_ids:
            with self.subTest(group_id=repr(group_id)):
                adapter = FakeAdapter(5 * MIB, group_id=group_id)
                with tempfile.TemporaryDirectory() as directory:
                    with self.assertRaises(ProbeInconclusive) as caught:
                        self.make_probe(adapter, directory).run(
                            threading.Event(), lambda stage, data: None)
                self.assertEqual(adapter.uploaded_sizes, [])
                self.assertEqual(adapter.deleted, [])
                self.assertNotIn("forged-secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
