"""BRuKS puts a bare '3)' in its own paragraph and the content in the next ones.

Strict parsing (request time, existing rows) must stay exactly as it was; only
the lenient writer path may accept such an article.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dictapp.dsl_parser import parse_dsl_article
from dictapp.reverse_article import parse_reverse_article

PALACE = ("[m1]1) 宫殿 gōngdiàn 宫廷 gōngtíng[/m][m2][*][ex]Зимний дворец - 冬宫[/ex][/*][/m]"
          "[m1]2)[/m][m2]- [ref]дворец культуры[/ref] - [ref]дворец спорта[/ref][/m]"
          "[m2]- [ref]Дворец бракосочетания[/ref][/m]")
SIMPLE = "[m1]1) 检查 jiǎnchá, 审查 shěnchá[/m][m2][*][ex]проверить паспорт - 检查护照[/ex][/*][/m]"
V2_ONLY = "[m1]2) text[/m][m3][ex]你好 - привет[/ex][/m]"


class BareNumberTests(unittest.TestCase):
    def test_strict_parsing_is_unchanged(self):
        self.assertIsNone(parse_dsl_article(PALACE))
        self.assertIsNone(parse_dsl_article(PALACE, lenient=False))

    def test_lenient_keeps_the_bare_number_as_literal_text(self):
        article = parse_dsl_article(PALACE, lenient=True)
        self.assertEqual(article["version"], 2)
        blocks = article["blocks"]
        self.assertEqual([(b["level"], b["kind"], b["number"], b["text"]) for b in blocks], [
            (1, "definition", "1", "宫殿 gōngdiàn 宫廷 gōngtíng"),
            (2, "example", None, "Зимний дворец - 冬宫"),
            (1, "definition", None, "2)"),
            (2, "definition", None, "- дворец культуры - дворец спорта"),
            (2, "definition", None, "- Дворец бракосочетания"),
        ])
        self.assertEqual([r["target"] for r in blocks[3]["references"]], ["дворец культуры", "дворец спорта"])
        self.assertEqual([r["target"] for r in blocks[4]["references"]], ["Дворец бракосочетания"])

    def test_lenient_never_changes_an_article_that_already_parses(self):
        for body in (SIMPLE, "[m1]1) один[/m]", "[m1]2) text[/m][m2][*][ex]你好 - привет[/ex][/*][/m]"):
            self.assertEqual(parse_dsl_article(body, lenient=True), parse_dsl_article(body), body)
            self.assertIsNotNone(parse_dsl_article(body))

    def test_ordinary_numbered_and_decimal_text_is_not_touched(self):
        article = parse_dsl_article("[m1]1.5 метра[/m][m2]2) два[/m]", lenient=True)
        if article is not None and article["version"] == 2:
            self.assertEqual(article["blocks"][0]["number"], None)
            self.assertEqual(article["blocks"][0]["text"], "1.5 метра")

    def test_lenient_still_rejects_broken_source(self):
        for body in ("[m1]1)[/m]\n{{hidden}}", "[m1]2)[/m][m2]- [ref]a[/m]", "", "[m1]3)[/m][zzz]x[/zzz]"):
            self.assertIsNone(parse_dsl_article(body, lenient=True), body)

    def test_reverse_article_uses_the_lenient_path(self):
        article = parse_reverse_article("дворец", PALACE)
        self.assertIsNotNone(article)
        self.assertEqual(article["blocks"][2]["text"], "2)")


class PipelineTests(unittest.TestCase):
    def test_schema_and_styles_accept_the_article(self):
        try:
            from types import SimpleNamespace
            from dictapp.presentation import present_entry
            from dictapp.schemas import DictionaryArticle
        except ModuleNotFoundError as error:
            self.skipTest(f"project dependency missing: {error.name}")
        article = parse_reverse_article("дворец", PALACE)
        DictionaryArticle.model_validate(article)
        stored = {**article, "source": {"dictionary": "bruks", "language": "ru", "headword": "дворец"}}
        entry = SimpleNamespace(id=1, hanzi="宫殿", pinyin="gōngdiàn", ru="дворец", pos=None,
                                examples="", raw_dsl=PALACE, article=stored)
        result = present_entry(entry)
        self.assertEqual(result.headword, "дворец")
        self.assertEqual([b.text for b in result.article.blocks][2], "2)")

    def test_request_time_parsing_of_unsupported_rows_stays_strict(self):
        try:
            from types import SimpleNamespace
            from dictapp.presentation import article_for_entry
        except ModuleNotFoundError as error:
            self.skipTest(f"project dependency missing: {error.name}")
        entry = SimpleNamespace(article=None, raw_dsl=PALACE)
        self.assertIsNone(article_for_entry(entry))


if __name__ == "__main__":
    unittest.main()
