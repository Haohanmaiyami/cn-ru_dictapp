"""Offline checks of POST /api/segment; never import main/settings/db."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dictapp import segment_api
from dictapp.segmenter import MAX_TEXT_LENGTH, Segmenter

WORDS = {"我": 5000, "们": 900, "我们": 800, "喜": 50, "欢": 60, "喜欢": 700,
         "银行": 200, "银": 40, "行": 900, "的": 9000, "吃": 400, "饭": 300, "吃饭": 250}


class SegmentApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(segment_api.router)
        patcher = patch.object(segment_api, "get_segmenter", lambda: Segmenter(WORDS))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test.invalid")
        self.addAsyncCleanup(self.client.aclose)

    async def post(self, text):
        return await self.client.post("/api/segment", json={"text": text})

    async def test_returns_words_with_pinyin(self):
        response = await self.post("我们喜欢吃饭。")
        self.assertEqual(response.status_code, 200)
        tokens = response.json()["tokens"]
        self.assertEqual([t["text"] for t in tokens], ["我们", "喜欢", "吃饭", "。"])
        self.assertEqual([t["is_word"] for t in tokens], [True, True, True, False])
        self.assertEqual(tokens[0]["pinyin"], ["wǒ", "men"])
        self.assertEqual(tokens[-1]["pinyin"], [])

    async def test_tokens_add_up_to_the_request_text(self):
        text = "你好，Tom！25岁 银行"
        tokens = (await self.post(text)).json()["tokens"]
        self.assertEqual("".join(t["text"] for t in tokens), text)

    async def test_reading_depends_on_context(self):
        tokens = (await self.post("银行")).json()["tokens"]
        self.assertEqual(tokens[0]["pinyin"], ["yín", "háng"])

    async def test_rejects_empty_and_too_long_text(self):
        self.assertEqual((await self.post("")).status_code, 422)
        self.assertEqual((await self.post("我" * (MAX_TEXT_LENGTH + 1))).status_code, 422)
        self.assertEqual((await self.post("我" * MAX_TEXT_LENGTH)).status_code, 200)

    async def test_missing_text_is_a_validation_error(self):
        response = await self.client.post("/api/segment", json={})
        self.assertEqual(response.status_code, 422)

    async def test_text_without_chinese_has_no_words(self):
        tokens = (await self.post("hello 123")).json()["tokens"]
        self.assertEqual(tokens, [{"text": "hello 123", "is_word": False, "pinyin": []}])


if __name__ == "__main__":
    unittest.main()
