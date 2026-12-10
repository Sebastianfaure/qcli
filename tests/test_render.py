import random
import unittest

import _setup  # noqa: F401
from qcli.render import Markdown

DOC = """# Title
Some **bold**, `code`, *italic*, 2 * 3 = 6 and snake_case_name.

- one
- **two**
1. numbered
> quoted

---
```python
def f(x):  # comment
    return "hi" + 42
```
```js
const a = 1; // note
```
done"""


def render(chunks, color=True):
    out = []
    m = Markdown(out.append, color=color)
    for c in chunks:
        m.feed(c)
    m.finish()
    return "".join(out)


class RenderTest(unittest.TestCase):
    def test_output_does_not_depend_on_chunking(self):
        whole = render([DOC])
        for seed in range(200):
            rnd = random.Random(seed)
            parts, i = [], 0
            while i < len(DOC):
                n = rnd.randint(1, 7)
                parts.append(DOC[i:i + n])
                i += n
            self.assertEqual(render(parts), whole, f"seed {seed}")

    def test_plain_mode_round_trips(self):
        self.assertEqual(render([DOC], color=False), DOC)

    def test_styles(self):
        out = render([DOC])
        self.assertIn("•", out)
        self.assertIn("╭─ python", out)
        self.assertIn("\033[1m", out)          # bold
        self.assertNotIn("**", out)
        self.assertIn("2 * 3 = 6", out)          # not italic
        self.assertIn("snake_case_name", out)

    def test_unterminated_markup_is_flushed(self):
        out = render(["a **b", "old"], color=False)
        self.assertEqual(out, "a **bold")


if __name__ == "__main__":
    unittest.main()
