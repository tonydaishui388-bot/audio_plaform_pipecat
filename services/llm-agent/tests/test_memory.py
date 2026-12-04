"""SQLite session memory: turns, windows, char budget, barge-in, clear."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from llm_agent.memory import SQLiteMemoryStore


class SQLiteMemoryStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_append_turn_returns_history_in_chronological_order(self) -> None:
        store = SQLiteMemoryStore(":memory:", max_turns=10, max_chars=6000)
        self.addAsyncCleanup(self._close, store)

        await store.append_turn("s1", "你好", "我在")
        await store.append_turn("s1", "今天天气", "晴天")
        await store.append_turn("other", "别的会话", "不应出现")

        history = await store.get_history("s1")

        self.assertEqual(
            history,
            [
                {"role": "user", "content": "你好"},
                {"role": "assistant", "content": "我在"},
                {"role": "user", "content": "今天天气"},
                {"role": "assistant", "content": "晴天"},
            ],
        )
        self.assertEqual(
            await store.get_history("other"),
            [
                {"role": "user", "content": "别的会话"},
                {"role": "assistant", "content": "不应出现"},
            ],
        )
        self.assertEqual(await store.get_history("missing"), [])

    async def test_get_history_keeps_only_the_most_recent_turns(self) -> None:
        store = SQLiteMemoryStore(":memory:", max_turns=2, max_chars=6000)
        self.addAsyncCleanup(self._close, store)

        for index in range(4):
            await store.append_turn("s1", f"u{index}", f"a{index}")

        self.assertEqual(
            await store.get_history("s1"),
            [
                {"role": "user", "content": "u2"},
                {"role": "assistant", "content": "a2"},
                {"role": "user", "content": "u3"},
                {"role": "assistant", "content": "a3"},
            ],
        )
        self.assertEqual(
            await store.get_history("s1", max_turns=1),
            [
                {"role": "user", "content": "u3"},
                {"role": "assistant", "content": "a3"},
            ],
        )
        self.assertEqual(len(await store.get_history("s1", max_turns=None)), 4)

    async def test_get_history_drops_oldest_turns_to_fit_char_budget(self) -> None:
        store = SQLiteMemoryStore(":memory:", max_turns=10, max_chars=4)
        self.addAsyncCleanup(self._close, store)

        await store.append_turn("s1", "一二", "三四")
        await store.append_turn("s1", "五六", "七八")
        await store.append_turn("s1", "九十", "甲乙")

        history = await store.get_history("s1")

        self.assertEqual(
            history,
            [
                {"role": "user", "content": "九十"},
                {"role": "assistant", "content": "甲乙"},
            ],
        )
        self.assertLessEqual(sum(len(item["content"]) for item in history), 4)

    async def test_truncate_last_assistant_overwrites_or_deletes(self) -> None:
        store = SQLiteMemoryStore(":memory:", max_turns=10, max_chars=6000)
        self.addAsyncCleanup(self._close, store)

        await store.append_turn("s1", "第一问", "第一答")
        await store.append_turn("s1", "第二问", "这是完整的第二答")

        overwritten = await store.truncate_last_assistant("s1", "  实际听到的  ")
        self.assertTrue(overwritten)
        self.assertEqual(
            await store.get_history("s1"),
            [
                {"role": "user", "content": "第一问"},
                {"role": "assistant", "content": "第一答"},
                {"role": "user", "content": "第二问"},
                {"role": "assistant", "content": "实际听到的"},
            ],
        )

        deleted = await store.truncate_last_assistant("s1", "   ")
        self.assertTrue(deleted)
        self.assertEqual(
            await store.get_history("s1"),
            [
                {"role": "user", "content": "第一问"},
                {"role": "assistant", "content": "第一答"},
                {"role": "user", "content": "第二问"},
            ],
        )
        self.assertEqual(
            await store.get_history("s1", max_turns=1),
            [{"role": "user", "content": "第二问"}],
        )

        untouched = await store.truncate_last_assistant("s1", "没听到")
        self.assertFalse(untouched)
        self.assertEqual((await store.get_history("s1"))[-1]["content"], "第二问")
        self.assertFalse(await store.truncate_last_assistant("missing", "任何内容"))

    async def test_clear_removes_only_the_requested_session(self) -> None:
        store = SQLiteMemoryStore(":memory:", max_turns=10, max_chars=6000)
        self.addAsyncCleanup(self._close, store)

        await store.append_turn("s1", "问一", "答一")
        await store.append_turn("s2", "问二", "答二")

        await store.clear("s1")

        self.assertEqual(await store.get_history("s1"), [])
        self.assertEqual(
            await store.get_history("s2"),
            [
                {"role": "user", "content": "问二"},
                {"role": "assistant", "content": "答二"},
            ],
        )

    async def test_file_database_creates_parent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "memory.db"
            store = SQLiteMemoryStore(str(path), max_turns=10, max_chars=1000)
            try:
                await store.append_turn("s1", "hi", "hello")
                self.assertTrue(path.is_file())
                self.assertEqual(
                    await store.get_history("s1"),
                    [
                        {"role": "user", "content": "hi"},
                        {"role": "assistant", "content": "hello"},
                    ],
                )
            finally:
                store.close()

            reopened = SQLiteMemoryStore(str(path), max_turns=10, max_chars=1000)
            try:
                self.assertEqual(
                    await reopened.get_history("s1"),
                    [
                        {"role": "user", "content": "hi"},
                        {"role": "assistant", "content": "hello"},
                    ],
                )
            finally:
                reopened.close()

    async def _close(self, store: SQLiteMemoryStore) -> None:
        store.close()


if __name__ == "__main__":
    unittest.main()
