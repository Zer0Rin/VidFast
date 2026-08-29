import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SKILL_PATH = ROOT / "skills" / "provider-extension" / "SKILL.md"
GUIDE_PATH = ROOT / "docs" / "provider-extension.md"
README_PATH = ROOT / "README.md"


class ProviderExtensionDocumentationTests(unittest.TestCase):
    def test_expected_repository_files_exist(self):
        self.assertTrue(SKILL_PATH.is_file())
        self.assertTrue(GUIDE_PATH.is_file())

    def test_local_documentation_links_resolve(self):
        readme = README_PATH.read_text(encoding="utf-8")
        targets = re.findall(r"\[[^]]+\]\(((?:docs|skills)/[^)]+)\)", readme)
        self.assertIn("docs/provider-extension.md", targets)
        self.assertIn("skills/provider-extension/SKILL.md", targets)
        for target in targets:
            with self.subTest(target=target):
                self.assertTrue((ROOT / target).is_file())

    def test_readme_does_not_equate_base_url_with_protocol_compatibility(self):
        readme = README_PATH.read_text(encoding="utf-8")
        self.assertNotIn("也可以替换为兼容服务地址", readme)
        self.assertIn("更换 Base URL 不会自动适配另一种 API 协议", readme)
        self.assertIn("用户本地定制", readme)


if __name__ == "__main__":
    unittest.main()
