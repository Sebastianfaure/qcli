import os
import unittest

import _setup  # noqa: F401
from qcli import skills


class SkillsTest(unittest.TestCase):
    def test_parse_frontmatter(self):
        meta, body = skills.parse("---\nname: x\ndescription: \"does y\"\n---\n\nBody")
        self.assertEqual(meta, {"name": "x", "description": "does y"})
        self.assertEqual(body, "Body")

    def test_repo_skills_found_and_load_blocks_traversal(self):
        found = skills.discover()
        self.assertIn("explain-code", found)
        s = found["explain-code"]
        self.assertIn("# Skill: explain-code", skills.load(s))
        self.assertIn("error", skills.load(s, "../../qcli/main.py"))

    def test_private_skill_overrides_repo(self):
        d = os.path.join(os.environ["QCLI_CONFIG"], "skills", "explain-code")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "SKILL.md"), "w") as f:
            f.write("---\nname: explain-code\ndescription: mine\n---\nmine")
        self.assertEqual(skills.discover()["explain-code"].description, "mine")


if __name__ == "__main__":
    unittest.main()
