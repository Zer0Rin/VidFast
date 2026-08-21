import json
import tempfile
import unittest
from pathlib import Path

from vidfast_registry import ModelRegistry, RegistryError


class ModelRegistryTests(unittest.TestCase):
    @staticmethod
    def default_payload():
        return json.loads(
            Path(__file__).with_name("model_registry.json").read_text(
                encoding="utf-8"))

    @staticmethod
    def bind_h3_parameters(model):
        bindings = {
            "duration": ("output_config", "Duration", "identity"),
            "resolution": ("output_config", "Resolution", "identity"),
            "aspect_ratio": ("output_config", "AspectRatio", "identity"),
            "generate_audio": (
                "output_config", "AudioGeneration", "enabled_disabled"),
            "enhance_prompt": ("top_level", "EnhancePrompt", "enabled_only"),
        }
        for parameter in model["parameters"]:
            location, provider_name, encoding = bindings[parameter["name"]]
            parameter["provider"] = {
                "location": location,
                "provider_name": provider_name,
                "encoding": encoding,
            }

    def test_default_registry_exposes_both_models(self):
        registry = ModelRegistry.load(Path(__file__).with_name("model_registry.json"))
        self.assertEqual(registry.supported_ids,
                         ("seedance-2.0", "minimax-h3"))
        seedance = registry.get("seedance-2.0")
        self.assertEqual(seedance["adapter"], "seedance-v1")
        self.assertEqual(
            seedance["assets"]["image"]["transports"]["multipart"]["safe_bytes"],
            4 * 1024 * 1024)
        h3 = registry.get("minimax-h3")
        self.assertEqual(
            h3["assets"]["image"]["transports"]["multipart"]["hard_bytes"],
            30 * 1024 * 1024)
        self.assertEqual(h3["warnings"]["image_cost_after"], 5)

    def test_returned_models_are_defensive_copies(self):
        registry = ModelRegistry.load(Path(__file__).with_name("model_registry.json"))
        first = registry.get("seedance-2.0")
        first["label"] = "changed"
        self.assertEqual(registry.get("seedance-2.0")["label"], "Seedance 2.0")

    def test_invalid_field_reports_precise_path(self):
        payload = {
            "version": 1,
            "models": [{
                "id": "bad", "label": "Bad", "adapter": "seedance-v1",
                "endpoints": {"tasks": "/tasks"},
                "parameters": [], "assets": {
                    "image": {"extensions": [".jpg"], "max_count": 1,
                              "transports": {"multipart": {"safe_bytes": -1}}}},
                "statuses": {"succeeded": ["succeeded"]},
                "response_fields": {}, "probe": {"supported": False},
                "warnings": {}
            }]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(
                    RegistryError,
                    r"models\.bad\.assets\.image\.transports\.multipart\.safe_bytes"):
                ModelRegistry.load(path)

    def test_load_rejects_nonstandard_and_overflowed_nonfinite_numbers(self):
        source = Path(__file__).with_name("model_registry.json").read_text(
            encoding="utf-8")
        cases = {
            "NaN": source.replace('"image_cost_each": null',
                                  '"image_cost_each": NaN', 1),
            "Infinity": source.replace('"image_cost_each": null',
                                       '"image_cost_each": Infinity', 1),
            "1e999": source.replace('"image_cost_each": null',
                                    '"image_cost_each": 1e999', 1),
        }
        with tempfile.TemporaryDirectory() as directory:
            for label, text in cases.items():
                with self.subTest(label=label):
                    path = Path(directory) / f"{label}.json"
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaises(RegistryError):
                        ModelRegistry.load(path)

    def test_direct_payload_rejects_nonfinite_warning_and_recommendation(self):
        for field_path, mutate in (
                ("warnings.image_cost_each",
                 lambda model: model["warnings"].__setitem__(
                     "image_cost_each", float("nan"))),
                ("assets.image.recommended.long_edge_min",
                 lambda model: model["assets"]["image"]["recommended"].__setitem__(
                     "long_edge_min", float("inf")))):
            with self.subTest(field_path=field_path):
                payload = self.default_payload()
                mutate(payload["models"][0])
                with self.assertRaisesRegex(
                        RegistryError, field_path.replace(".", r"\.")):
                    ModelRegistry(payload)

    def test_statuses_and_response_fields_have_valid_contract_shapes(self):
        cases = (
            ("statuses.succeeded", lambda model: model["statuses"].__setitem__(
                "succeeded", "success")),
            ("response_fields.video_url", lambda model: model["response_fields"].__setitem__(
                "video_url", ["", 3])),
        )
        for field_path, mutate in cases:
            with self.subTest(field_path=field_path):
                payload = self.default_payload()
                mutate(payload["models"][0])
                with self.assertRaisesRegex(
                    RegistryError, field_path.replace(".", r"\.")):
                    ModelRegistry(payload)

    def test_status_aliases_are_unique_across_categories_case_insensitively(self):
        payload = self.default_payload()
        statuses = payload["models"][0]["statuses"]
        statuses["queued"] = ["Ready"]
        statuses["running"] = ["ready"]
        with self.assertRaisesRegex(
                RegistryError,
                r"models\.seedance-2\.0\.statuses\.running"):
            ModelRegistry(payload)

    def test_response_field_paths_must_not_be_empty(self):
        payload = self.default_payload()
        payload["models"][0]["response_fields"]["video_url"] = []
        with self.assertRaisesRegex(
                RegistryError,
                r"models\.seedance-2\.0\.response_fields\.video_url"):
            ModelRegistry(payload)

    def test_model_ids_must_be_lowercase_for_execution_lookup(self):
        payload = self.default_payload()
        payload["models"][0]["id"] = "Seedance-2.0"
        with self.assertRaisesRegex(
                RegistryError, r"models\.Seedance-2\.0\.id"):
            ModelRegistry(payload)

    def test_h3_parameters_require_an_explicit_provider_binding(self):
        payload = self.default_payload()
        model = payload["models"][1]
        self.bind_h3_parameters(model)
        model["parameters"].append({
            "name": "style", "label": "风格", "type": "text",
            "default": "clean",
        })
        with self.assertRaisesRegex(
                RegistryError,
                r"models\.minimax-h3\.parameters\.5\.provider"):
            ModelRegistry(payload)

    def test_h3_provider_bindings_are_finite_strict_and_path_aware(self):
        cases = (
            ("location", lambda provider: provider.__setitem__(
                "location", "request_body")),
            ("provider_name", lambda provider: provider.__setitem__(
                "provider_name", "bad.name")),
            ("encoding", lambda provider: provider.__setitem__(
                "encoding", "magic")),
            ("extra", lambda provider: provider.__setitem__("extra", True)),
        )
        for field, mutate in cases:
            with self.subTest(field=field):
                payload = self.default_payload()
                model = payload["models"][1]
                self.bind_h3_parameters(model)
                mutate(model["parameters"][0]["provider"])
                with self.assertRaisesRegex(
                        RegistryError,
                        rf"models\.minimax-h3\.parameters\.0\.provider\.{field}"):
                    ModelRegistry(payload)

    def test_h3_enum_binding_covers_every_select_option(self):
        payload = self.default_payload()
        model = payload["models"][1]
        self.bind_h3_parameters(model)
        model["parameters"].append({
            "name": "camera_style", "label": "镜头风格",
            "type": "select", "default": "cinematic",
            "options": ["cinematic", "documentary"],
            "provider": {
                "location": "output_config",
                "provider_name": "CameraStyle",
                "encoding": "enum",
                "values": {"cinematic": "CINEMATIC"},
            },
        })
        with self.assertRaisesRegex(
                RegistryError,
                r"models\.minimax-h3\.parameters\.5\.provider\.values"):
            ModelRegistry(payload)

        payload = self.default_payload()
        model = payload["models"][1]
        self.bind_h3_parameters(model)
        model["parameters"].append({
            "name": "camera_style", "label": "镜头风格",
            "type": "select", "default": "cinematic",
            "options": ["cinematic"],
            "provider": {
                "location": "output_config",
                "provider_name": "CameraStyle",
                "encoding": "enum",
                "values": {"cinematic": "   "},
            },
        })
        with self.assertRaisesRegex(
                RegistryError,
                r"models\.minimax-h3\.parameters\.5\.provider\.values"):
            ModelRegistry(payload)

    def test_h3_provider_bindings_reject_collisions_and_reserved_fields(self):
        cases = (
            ("duplicate", lambda model: model["parameters"][1]["provider"].update({
                "location": "output_config", "provider_name": "Duration",
            }), 1),
            ("reserved", lambda model: model["parameters"][0]["provider"].update({
                "location": "top_level", "provider_name": "Prompt",
            }), 0),
        )
        for label, mutate, index in cases:
            with self.subTest(label=label):
                payload = self.default_payload()
                model = payload["models"][1]
                self.bind_h3_parameters(model)
                mutate(model)
                with self.assertRaisesRegex(
                        RegistryError,
                        rf"models\.minimax-h3\.parameters\.{index}"
                        r"\.provider\.provider_name"):
                    ModelRegistry(payload)

    def test_warning_runtime_fields_are_strict_and_path_aware(self):
        cases = (
            ("surprise", lambda model: model["warnings"].__setitem__(
                "surprise", 1)),
            ("image_cost_after", lambda model: model["warnings"].__setitem__(
                "image_cost_after", True)),
            ("image_cost_after", lambda model: model["warnings"].__setitem__(
                "image_cost_after", model["assets"]["image"]["max_count"])),
            ("image_cost_each", lambda model: model["warnings"].__setitem__(
                "image_cost_each", -0.1)),
            ("image_cost_each", lambda model: model["warnings"].__setitem__(
                "image_cost_each", None)),
            ("rate_parameter", lambda model: model["warnings"].__setitem__(
                "rate_parameter", "missing")),
            ("per_second_rates", lambda model: model["warnings"].__setitem__(
                "per_second_rates", {"768P": 0.5})),
            ("per_second_rates.768P", lambda model: model["warnings"]
             ["per_second_rates"].__setitem__("768P", -1)),
            ("billing_note", lambda model: model["warnings"].__setitem__(
                "billing_note", "")),
        )
        for field_path, mutate in cases:
            with self.subTest(field_path=field_path):
                payload = self.default_payload()
                model = payload["models"][1]
                mutate(model)
                with self.assertRaisesRegex(
                        RegistryError,
                        (r"models\.minimax-h3\.warnings\." +
                         field_path.replace(".", r"\."))):
                    ModelRegistry(payload)

    def test_recommended_runtime_fields_are_strict_and_path_aware(self):
        cases = (
            ("surprise", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("surprise", 1)),
            ("format", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("format", "webp")),
            ("quality", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("quality", 101)),
            ("long_edge_min", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("long_edge_min", 0)),
            ("long_edge_max", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("long_edge_max", 1000)),
            ("long_edge_min", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("long_edge_min", 6001)),
            ("long_edge_max", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("long_edge_max", 6001)),
            ("long_edge_max", lambda model: (
                model["assets"]["image"]["recommended"].pop(
                    "long_edge_min"),
                model["assets"]["image"]["recommended"].__setitem__(
                    "long_edge_max", 1))),
            ("count_max", lambda model: model["assets"]["image"]
             ["recommended"].__setitem__("count_max", 10)),
            ("long_edge_min_by_resolution.unknown",
             lambda model: model["assets"]["image"]["recommended"]
             ["long_edge_min_by_resolution"].__setitem__("unknown", 1000)),
            ("long_edge_min_by_resolution.4k",
             lambda model: model["assets"]["image"]["recommended"]
             ["long_edge_min_by_resolution"].__setitem__("4k", 6001)),
        )
        for field_path, mutate in cases:
            with self.subTest(field_path=field_path):
                payload = self.default_payload()
                model = payload["models"][0]
                mutate(model)
                with self.assertRaisesRegex(
                        RegistryError,
                        (r"models\.seedance-2\.0\.assets\.image\.recommended\." +
                         field_path.replace(".", r"\."))):
                    ModelRegistry(payload)

    def test_recommended_format_quality_pair_and_image_only_scope(self):
        payload = self.default_payload()
        del payload["models"][0]["assets"]["image"]["recommended"]["format"]
        with self.assertRaisesRegex(
                RegistryError,
                r"models\.seedance-2\.0\.assets\.image\.recommended\.format"):
            ModelRegistry(payload)

        payload = self.default_payload()
        payload["models"][0]["assets"]["video"]["recommended"] = {
            "format": "jpeg", "quality": 90,
        }
        with self.assertRaisesRegex(
                RegistryError,
                r"models\.seedance-2\.0\.assets\.video\.recommended"):
            ModelRegistry(payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)
