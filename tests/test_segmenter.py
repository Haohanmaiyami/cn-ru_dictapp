"""Word cutting for the tappable cards.

Most tests use a tiny hand-made word list, so they do not depend on the big
data file.  The last class checks the shipped file on a few unambiguous
sentences and is skipped when the file is missing.
"""
from __future__ import annotations

from pathlib import Path
import gzip
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dictapp.segmenter import MAX_WORD_LENGTH, VOCAB_PATH, Segmenter, edge_penalty

SMALL = {
    "我": 5000, "你": 4000, "他": 3000, "的": 9000, "了": 6000, "吗": 800,
    "喝": 3000, "一": 8000, "杯": 150, "咖啡": 120, "一杯": 600,
    "喝一杯": 1, "看": 900, "电影": 400, "看电影": 2,
    "洗手间": 30, "手": 500, "间": 400, "洗": 200,
    "银": 40, "行": 900, "银行": 200,
    "目的": 90, "的话": 1, "画蛇添足": 5,
    "咖啡馆": 0, "馆": 100, "喜欢": 700, "喜": 50, "欢": 60,
    "稀有": 0, "话": 200,
}


def cut(text: str, counts=SMALL) -> list[str]:
    return [token.text for token in Segmenter(counts).segment(text)]


class CuttingTests(unittest.TestCase):
    def test_tokens_always_add_up_to_the_input(self):
        seg = Segmenter(SMALL)
        for text in ["我喝一杯咖啡", "你好，Tom！25岁。", "", "abc", "。。。", "洗手间 在哪里？"]:
            self.assertEqual("".join(t.text for t in seg.segment(text)), text)

    def test_frequent_parts_beat_a_rare_phrase(self):
        self.assertEqual(cut("喝一杯"), ["喝", "一杯"])
        self.assertEqual(cut("看电影"), ["看", "电影"])

    def test_a_word_is_kept_whole_when_it_is_frequent(self):
        self.assertEqual(cut("洗手间"), ["洗手间"])
        self.assertEqual(cut("我去银行"), ["我", "去", "银行"])

    def test_idiom_stays_together(self):
        self.assertEqual(cut("画蛇添足"), ["画蛇添足"])

    def test_two_character_dictionary_word_without_count_is_not_split(self):
        self.assertEqual(cut("稀有"), ["稀有"])

    def test_unknown_characters_become_single_tokens(self):
        self.assertEqual(cut("龘龘"), ["龘", "龘"])

    def test_particles_do_not_stick_to_words_unless_frequent(self):
        self.assertEqual(cut("你的话"), ["你", "的", "话"])
        self.assertEqual(cut("目的"), ["目的"])
        self.assertLess(edge_penalty("的话"), 0)
        self.assertEqual(edge_penalty("喝"), 0)

    def test_non_chinese_text_is_kept_in_separate_tokens(self):
        tokens = Segmenter(SMALL).segment("你好，Tom！")
        self.assertEqual([t.is_word for t in tokens], [True, True, False])
        self.assertEqual(tokens[-1].text, "，Tom！")
        self.assertEqual(tokens[-1].pinyin, ())

    def test_every_chinese_token_has_one_syllable_per_character(self):
        for token in Segmenter(SMALL).segment("我喝一杯咖啡，你看电影吗"):
            if token.is_word:
                self.assertEqual(len(token.pinyin), len(token.text))

    def test_pinyin_uses_the_context_of_the_whole_run(self):
        tokens = {t.text: t.pinyin for t in Segmenter(SMALL).segment("银行")}
        self.assertEqual(tokens["银行"], ("yín", "háng"))
        tokens = {t.text: t.pinyin for t in Segmenter(SMALL).segment("你行")}
        self.assertEqual(tokens["行"], ("xíng",))

    def test_words_are_never_longer_than_the_limit(self):
        long_word = "龘" * (MAX_WORD_LENGTH + 2)
        counts = {**SMALL, long_word: 99}
        self.assertTrue(all(len(t) <= MAX_WORD_LENGTH for t in cut(long_word, counts)))


class LoadingTests(unittest.TestCase):
    def test_load_reads_a_tab_separated_gzip_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "vocab.tsv.gz"
            with gzip.open(path, "wt", encoding="utf-8") as handle:
                handle.write("你\t10\n好\t10\n你好\t50\n再见\t0\n")
            seg = Segmenter.load(path)
            self.assertEqual([t.text for t in seg.segment("你好再见")], ["你好", "再见"])


@unittest.skipUnless(VOCAB_PATH.exists(), "shipped word list is not built")
class ShippedWordListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seg = Segmenter.load()

    def words(self, text):
        return [t.text for t in self.seg.segment(text)]

    def test_everyday_sentences(self):
        self.assertEqual(self.words("今天天气很好"), ["今天", "天气", "很好"])
        self.assertEqual(self.words("请问洗手间在哪里"), ["请问", "洗手间", "在", "哪里"])
        self.assertEqual(self.words("我们一起去吃饭吧"), ["我们", "一起", "去", "吃饭", "吧"])
        self.assertEqual(self.words("我正在用手机学习汉语"),
                         ["我", "正在", "用", "手机", "学习", "汉语"])

    def test_idiom_and_names_stay_whole(self):
        self.assertEqual(self.words("画蛇添足的故事"), ["画蛇添足", "的", "故事"])
        self.assertIn("北京大学", self.words("他去了北京大学"))

    def test_text_is_reproduced_exactly(self):
        text = "他说：“你好，我是Tom，今年25岁。”"
        self.assertEqual("".join(self.words(text)), text)


if __name__ == "__main__":
    unittest.main()
