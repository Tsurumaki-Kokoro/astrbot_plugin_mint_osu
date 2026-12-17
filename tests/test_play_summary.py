import asyncio
import importlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_plugin import main, event_for, package, Plain

summary = importlib.import_module(package + ".play_summary")
stats_module = importlib.import_module(package + ".usage_stats")


class PlaySummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = {"summary_enabled": True, "summary_style": "教练模式",
                       "usage_price_overrides": json.dumps({"demo": {
                           "currency": "CNY", "input": 1, "cached_input": 0.1, "output": 2}})}
        self.context = SimpleNamespace(
            get_current_chat_provider_id=AsyncMock(return_value="demo"),
            llm_generate=AsyncMock(return_value=SimpleNamespace(
                completion_text="复盘成功", raw_completion=SimpleNamespace(model="test"),
                usage={"input_other": 200, "input_cached": 10, "output": 50})))
        self.plugin = main.MintOsuPlugin(self.context, self.config)
        self.stats = self.plugin._stats = stats_module.UsageStats(":memory:")
        self.addCleanup(self.stats.close)
        self.data = dict(mode=3, start="2026-12-11", end="2026-12-17", samples=10, passed=7,
                         passedAccuracyPercent=98.23, maps=4, recentLimitReached=True,
                         passedJudgments={"MAX": 30, "300": 10}, maniaKeys={"4K": 7},
                         ppChange=None, highlights=[{"title": "example"}])
        self.client = self.plugin._client = SimpleNamespace(request=AsyncMock(return_value=self.data))

    async def send(self, text):
        event = event_for([Plain(text)])
        results = [r async for r in self.plugin.handle_command(event)]
        return results[0].chain[0].text

    def test_shortcuts_are_exact_and_optional(self):
        for text, name in summary.PHRASES.items():
            event = event_for([Plain(text + "？")])
            self.assertEqual(main.message_command(event, self.config, {}), name)
            self.assertIsNone(main.message_command(event, {}, {}))
            self.assertIsNone(main.message_command(event_for([Plain(text + "还有其他问题")]), self.config, {}))
        self.assertEqual(main.message_command(event_for([Plain("小薄绿，评价一下我今天的 osu！")]), self.config, {}), "today")

    def test_prompt_is_bounded_and_excludes_identity(self):
        self.data.update(platform_uid="secret", highlights=[{"title": "X" * 300, "id": "secret"}] * 20)
        payload = summary.model_data(self.data)
        self.assertNotIn("secret", json.dumps(payload))
        self.assertEqual(len(payload["highlights"]), 5)
        self.assertEqual(len(payload["highlights"][0]["title"]), 100)

    async def test_cache_price_metrics_and_prompt_isolation(self):
        self.assertIn("复盘成功", await self.send("!today"))
        self.assertIn("复盘成功", await self.send("小薄绿评价一下我今天的osu"))
        self.client.request.assert_awaited_once()
        self.context.llm_generate.assert_awaited_once()
        args = self.context.llm_generate.await_args.kwargs
        self.assertIn(summary.STYLES["教练模式"], args["system_prompt"])
        self.assertEqual(json.loads(args["prompt"]), self.data)
        command = self.stats.summary(7)["commands"][0]
        self.assertEqual((command["count"], command["cached"]), (2, 1))
        self.assertIsNotNone(command["api_ms"])
        model = self.stats.summary(7)["models"][0]
        self.assertEqual((model["purpose"], model["count"], model["output"]), ("today", 1, 50))
        self.assertEqual(model["currency"], "CNY")
        self.assertAlmostEqual(float(model["amount"]), 0.000301)
        item = self.stats.judgments(7, purpose="today")["items"][0]
        self.assertIsNone(item["answer"])
        self.assertIsNone(item["title"])
        self.assertEqual(self.stats.judgments(7, purpose="guess")["total"], 0)
        self.stats.judgment(item["timestamp"], "qq", "", "demo", "test", "a", "b", "same", True, 8, None, None)
        with patch.object(stats_module, "time", return_value=item["timestamp"] + 8 * 86400):
            self.stats.prune()
            self.assertEqual({r["purpose"] for r in self.stats.summary(30)["models"]}, {"guess", "today"})

    async def test_persona_selection_changes_cache_and_omits_history(self):
        self.config.pop("summary_style")
        self.context.conversation_manager = SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value="cid"),
            get_conversation=AsyncMock(return_value=SimpleNamespace(persona_id="selected")))
        persona = {"prompt": "称呼玩家为队长", "_begin_dialogs_processed": ["private"]}
        resolve = AsyncMock(return_value=("forced", persona, "forced", False))
        self.context.persona_manager = SimpleNamespace(resolve_selected_persona=resolve)
        await self.send("!today")
        self.assertEqual(resolve.await_args.kwargs["conversation_persona_id"], "selected")
        prompt = self.context.llm_generate.await_args.kwargs["system_prompt"]
        self.assertTrue(prompt.startswith(persona["prompt"]))
        self.assertIn(summary.PROMPT, prompt)
        self.assertNotIn("private", prompt)
        self.assertNotIn(summary.STYLES["专业分析"], prompt)
        self.config["summary_style"] = "默认"
        await self.send("!today")
        self.assertEqual(self.context.llm_generate.await_count, 1)
        persona["prompt"] = "使用古风表达"
        await self.send("!today")
        self.assertEqual(self.context.llm_generate.await_count, 2)
        self.assertIn("古风", self.context.llm_generate.await_args.kwargs["system_prompt"])
        resolve.return_value = ("[%None]", None, None, False)
        await self.send("!today")
        self.assertTrue(self.context.llm_generate.await_args.kwargs["system_prompt"].startswith(summary.PROMPT))

    async def test_styles_keep_analysis_and_advice_controls(self):
        self.context.conversation_manager = SimpleNamespace(get_curr_conversation_id=AsyncMock(return_value=None))
        resolve = AsyncMock(return_value=("custom", {"prompt": "称呼玩家为队长"}, None, False))
        self.context.persona_manager = SimpleNamespace(resolve_selected_persona=resolve)
        self.config["summary_advice"] = False
        for style, instructions in summary.STYLES.items():
            self.config["summary_style"] = style
            await self.send("!week")
            prompt = self.context.llm_generate.await_args.kwargs["system_prompt"]
            self.assertTrue(prompt.startswith("称呼玩家为队长"))
            self.assertIn(instructions, prompt)
            self.assertIn("近七日", prompt)
            self.assertIn("不要给练习建议", prompt)
            self.assertIn(summary.FOCUS[3], prompt)
        resolve.return_value = ("[%None]", None, None, False)
        for style, instructions in summary.STYLES.items():
            self.config["summary_style"] = style
            await self.send("!week")
            prompt = self.context.llm_generate.await_args.kwargs["system_prompt"]
            self.assertTrue(prompt.startswith(summary.PROMPT))
            self.assertIn(instructions, prompt)
            self.assertNotIn("称呼玩家为队长", prompt)

    async def test_length_independent_of_style_and_analysis_projection(self):
        self.data["analysis"] = {"findings": [{"kind": "retry", "evidence": "多次未刷新"}],
                                 "practice": {"runs": [{"map": 1, "bestAcc": {"acc": 98, "end": "private"}}]}}
        expected = {"简洁": ("70～105", "105～175"), "标准": ("175～280", "280～420"), "详细": ("350～560", "560～840")}
        for length, target in expected.items():
            self.assertIn(target[0], summary.build_prompt("today", 0, "默认", True, "", length))
            self.config["summary_length"] = length
            result = await self.send("!week")
            args = self.context.llm_generate.await_args.kwargs
            self.assertIn(target[1], args["system_prompt"])
            self.assertIn(summary.STYLES["教练模式"], args["system_prompt"])
            self.assertIn("多次未刷新", args["prompt"])
            self.assertNotIn("private", args["prompt"])
            self.assertNotIn("通过判定", result)
        self.assertEqual(self.context.llm_generate.await_count, 3)

    async def test_all_modes_and_limits(self):
        self.config["summary_daily_limit"] = 4
        for mode in range(4):
            self.data["mode"] = mode
            await self.send(f"!week:{mode}")
            request = self.client.request.await_args.args[0]
            self.assertEqual(request.params["period"], "last7days")
            self.assertEqual(request.params["game_mode"], mode)
            self.assertIn(summary.FOCUS[mode], self.context.llm_generate.await_args.kwargs["system_prompt"])
        self.assertIn("上限", await self.send("!today"))
        self.assertEqual(self.context.llm_generate.await_count, 4)

    async def test_off_empty_and_timeout(self):
        self.config["summary_enabled"] = False
        self.assertIn("尚未开启", await self.send("/week"))
        self.client.request.assert_not_awaited()
        self.config["summary_enabled"] = True
        self.data["samples"] = 0
        self.assertIn("暂未收录", await self.send("!today"))
        self.context.llm_generate.assert_not_awaited()
        self.data["samples"] = 10
        self.context.llm_generate.side_effect = TimeoutError()
        self.assertIn("基础统计", await self.send("!week"))
        self.assertEqual(self.stats.judgments(7)["items"][0]["result"], "timeout")
        self.context.llm_generate.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.send("!week")
        self.assertFalse(self.plugin._summaries.pending)
