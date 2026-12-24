import importlib
import atexit
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

_runtime = tempfile.TemporaryDirectory(prefix="mint-astrbot-tests-")
atexit.register(_runtime.cleanup)
os.environ["ASTRBOT_ROOT"] = _runtime.name

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
package = "data.plugins.astrbot_plugin_mint_osu"
arguments = importlib.import_module(package + ".arguments")
identity = importlib.import_module(package + ".identity")
service = importlib.import_module(package + ".service")
main = importlib.import_module(package + ".main")
client_module = importlib.import_module(package + ".mint_client")

from aiohttp import web
from aiohttp.test_utils import TestServer
from astrbot.api.message_components import Plain, At, AtAll, Image
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.star.star import star_map

PNG = b"\x89PNG\r\n\x1a\nfixture"


class Event(AstrMessageEvent):
    async def send(self, message):
        self.sent = message


def event_for(parts, adapter="aiocqhttp", raw=None, wake=False, group=True):
    message = AstrBotMessage()
    message.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
    message.sender = MessageMember("100", "Caller")
    message.self_id = "999"
    message.message = parts
    message.message_str = "".join(part.text for part in parts if isinstance(part, Plain))
    message.raw_message = raw
    event = Event(message.message_str, message, PlatformMetadata(adapter, "test", "adapter-1"), "group-1")
    event.is_at_or_wake_command = wake
    return event


class PrefixTests(unittest.TestCase):
    def test_match_links_ignore_unrelated_messages(self):
        link = "https://osu.ppy.sh/mp/123"
        for text in ("mplink", "看看 " + link, link + " " + link, link + "/foo", link + "abc",
                     "https://osu.ppy.sh.evil.org/mp/123", "https://osu.ppy.sh@evil.org/mp/123",
                     "https://osu.ppy.sh/mp/0", "https://osu.ppy.sh/mp/2147483648"):
            self.assertIsNone(main.message_command(event_for([Plain(text)]), {}, {}), text)
        self.assertIsNone(main.message_command(event_for([At(qq="200"), Plain(link)]), {}, {}))
        event = event_for([Plain(link)])
        event.message_obj.sender.user_id = event.get_self_id()
        self.assertIsNone(main.message_command(event, {}, {}))

    def test_more_yumu_aliases(self):
        for alias, command in [("h", "minthelp"), ("ub", "unbind"), ("sm mania", "mode 3"),
                ("setmode 1", "mode 1"), ("gb 42", "cover 42"), ("getbackground 42", "cover 42"),
                ("song 42", "sound 42"), ("information", "statme"), ("information peppy", "stat peppy"),
                ("mra 42", "rating 42"), ("mn 42", "mp 42"), ("matchnow 42", "mp 42"),
                ("mplink 42", "mp 42"), ("todaybp", "nb"), ("tbp", "nb"), ("bestperformance", "bp")]:
            self.assertEqual(arguments.parse_command(alias, []), arguments.parse_command(command, []), alias)

    def test_beatmap_links_require_a_standalone_official_url(self):
        link = "https://osu.ppy.sh/beatmapsets/123"
        for parts in [
            [Plain(f"看一下 {link}")],
            [Plain(f"{link} {link}#osu/456")],
            [Plain(link), At(qq="200")],
            [Plain(f"{link}/discussion")],
            [Plain(f"{link}#osu/0")],
            [Plain(f"{link}#osu")],
            [Plain("https://osu.ppy.sh.example.com/beatmapsets/123")],
            [Plain("https://osu.ppy.sh@example.com/beatmapsets/123")],
        ]:
            with self.subTest(parts=parts):
                self.assertFalse(main.MintCommandFilter().filter(event_for(parts), {}))
        event = event_for([Plain(link)])
        event.message_obj.sender.user_id = event.get_self_id()
        self.assertFalse(main.MintCommandFilter().filter(event, {}))

    def test_all_commands_accept_each_prefix_without_changing_arguments(self):
        commands = arguments.COMMAND_PATTERN.pattern.split("(", 1)[1].split(")", 1)[0].split("|")
        for name in commands:
            for prefix in ["/", "!", "！", "osu "]:
                text = prefix + name + ":3"
                with self.subTest(text=text):
                    self.assertEqual(main.normalized_command(event_for([Plain(text)]),
                        {"command_prefixes": [prefix]}, {}), name + ":3")

    def test_longest_prefix_and_disabled_slash_and_repeated_prefix(self):
        config = {"command_prefixes": ["!", "!!", "！"]}
        self.assertEqual(main.normalized_command(event_for([Plain("!!bp 1-10:3")]), config, {}), "bp 1-10:3")
        for text in ["/bp", "!!!bp", "！/bp", "hello !bp", "!bp_extra", "bp"]:
            with self.subTest(text=text):
                self.assertIsNone(main.normalized_command(event_for([Plain(text)]), config, {}))
        event = event_for([Plain("/bp")], wake=True)
        event.message_str = "bp"
        self.assertIsNone(main.normalized_command(event, config, {"wake_prefix": ["/"]}))

    def test_framework_prefix_with_mentions_and_complex_arguments(self):
        for tail in ["bp 1-10:3", "compare 123 \"名字 A\" \"名字 B\"", "search 小薄绿 remix -p 2", "nb#7:3", "/bp 2:3"]:
            event = event_for([Plain("小薄绿 " + tail)], wake=True)
            event.message_str = tail
            original = event.message_str
            normalized = main.normalized_command(event, {}, {"wake_prefix": ["小薄绿"]})
            self.assertEqual(arguments.parse_command(normalized, []), arguments.parse_command(tail, []))
            self.assertEqual(event.message_str, original)
        event = event_for([At(qq="999"), Plain("小薄绿 bp "), At(qq="200"), Plain(" 1-10:3")], wake=True)
        event.message_str = "bp  1-10:3"
        text = main.normalized_command(event, {}, {"wake_prefix": ["小薄绿"]})
        command = arguments.parse_command(text, main.mentioned_users(event))
        self.assertEqual((command.target_uid, command.first, command.last, command.mode), ("200", 1, 10, 3))

    def test_wake_toggle_and_empty_prefix_validation(self):
        for parts in [[Plain("bp:3")], [At(qq="999"), Plain("bp:3")]]:
            event = event_for(parts, wake=True)
            self.assertEqual(main.normalized_command(event, {}, {}), "bp:3")
            self.assertIsNone(main.normalized_command(event, {"follow_astrbot_wake": False}, {}))
        for value in [[], [""], [" "], "/", [None]]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                main.command_prefixes({"command_prefixes": value})

    def test_official_native_commands_remain_available_with_custom_prefix(self):
        config = {"command_prefixes": ["!"], "follow_astrbot_wake": False}
        for name in ["statme", "mintmenu", "mintpanel"]:
            event = event_for([Plain("/" + name)], adapter="qq_official")
            self.assertEqual(main.normalized_command(event, config, {}), name)

    def test_filter_uses_plugin_config_and_caches_for_execution(self):
        from unittest.mock import patch
        plugin = SimpleNamespace(config={"command_prefixes": ["！"]})
        with patch.dict(main.star_map, {main.__name__: SimpleNamespace(star_cls=plugin)}):
            event = event_for([Plain("！bp 2:3")])
            self.assertTrue(main.MintCommandFilter().filter(event, {}))
            self.assertEqual(event.get_extra("mint_osu_command_text"), "bp 2:3")
            self.assertFalse(main.MintCommandFilter().filter(event_for([Plain("/bp")]), {}))


class ParsingTests(unittest.TestCase):
    def test_short_options_reject_old_long_names_and_video_command(self):
        for text in ["/mp 123 --page 2", "/rating 123 --algorithm bathbot",
                     "/search Blue Zenith --cursor abc", "/preview 123 --mods HD",
                     "/previewv 123 --duration 20", "/previewvideo 123", "/search x -x value"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                arguments.parse_command(text, [])
        command = arguments.parse_command('/previewv 123 -m HD,DT -s 20 -d 15', [])
        self.assertEqual((command.name, command.mods, command.start, command.duration), ('previewv', 'HD,DT', '20.0', 15))

    def test_match_links_options_and_contract(self):
        for source in ["123456", "https://osu.ppy.sh/community/matches/123456", "https://osu.ppy.sh/mp/123456?x=1#game"]:
            command = arguments.parse_command(f"/mp {source} -p 0 -t tag-coop", [])
            request = service.build_request(command, identity.Identity("qq", "100"), "yaowan")
            self.assertEqual(request.path, "/multiplayer/history")
            self.assertEqual(request.params, {"mp_id": 123456, "page": 0, "theme": "default", "team_type": "tag-coop"})
        for algorithm in ["osuplus", "bathbot", "flashlight"]:
            command = arguments.parse_command(f"/rating 123 -a {algorithm} -p 2 -t team-vs", [])
            request = service.build_request(command, identity.Identity("qq", "100"), "default")
            self.assertEqual(request.path, "/multiplayer/rating")
            self.assertEqual(request.params["algorithm"], algorithm)
            self.assertEqual(request.params["page"], 2)
        command = arguments.parse_command("/rating 123", [])
        self.assertEqual((command.page, command.algorithm, command.team_type), (0, "osuplus", None))

    def test_invalid_match_arguments(self):
        for text in ["/mp", "/mp 0", "/mp 2147483648", "/mp https://evil.test/mp/123", "/mp https://osu.ppy.sh/beatmaps/123",
                     "/mp https://osu.ppy.sh@evil.test/mp/123", "/mp 123 -a bathbot", "/mp 123 -p -1",
                     "/mp 123 -p 1 -p 2", "/rating 123 -p -1", "/rating 123 -a unknown",
                     "/mp 123 --trim 1", "/mp 123 --trim -1,0", "/mp 123 --trim 2147483648,0",
                     "/rating 123 --trim 1,0 --trim 0,1", "/rating 123 -t tag-coop", "/rating 123 -a", "/rating 123:3"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                arguments.parse_command(text, [])
        with self.assertRaises(ValueError):
            arguments.parse_command("/mp 123", ["200"])

    def test_search_keyword_mode_and_cursor_contract(self):
        command = arguments.parse_command('/search artist:"Blue Zenith" stars>5 -p 2 -c abc+/=:3', [])
        request = service.build_request(command, identity.Identity("qq", "100"), "default")
        self.assertEqual(request.path, "/beatmap/search/image")
        self.assertEqual(request.params, {"query": 'artist:"Blue Zenith" stars>5', "page": 2, "mode": "mania", "cursor_string": "abc+/="})
        request = service.build_request(arguments.parse_command("/search Blue Zenith", []), identity.Identity("qq", "100"), "default")
        self.assertEqual(request.params["mode"], "any")
        self.assertNotIn("platform", request.params)

    def test_new_map_commands_and_preview_options(self):
        for text, path, key in [("/beatmapset 123", "/beatmap/beatmapset", "beatmapset_id"),
                                ("/cover 123", "/beatmap/cover", "beatmap_id"), ("/bpm 123", "/beatmap/bpm", "beatmap_id")]:
            with self.subTest(text=text):
                request = service.build_request(arguments.parse_command(text, []), identity.Identity("qq", "100"), "yaowan")
                self.assertEqual((request.path, request.params[key]), (path, 123))
                self.assertNotIn("platform", request.params)
        request = service.build_request(arguments.parse_command("/preview 123 -m hd,dt -f png", []), identity.Identity("qq", "100"), "default")
        self.assertEqual(request.params, {"beatmap_id": 123, "format": "png", "mods": ["HD", "DT"], "selection": "auto"})
        self.assertEqual(request.image_types, ("png",))
        self.assertEqual(arguments.parse_command("/preview 123", []).format, "gif")
        self.assertNotIn("mods", service.build_request(arguments.parse_command("/preview 123 -m NM", []), identity.Identity("qq", "100"), "default").params)

    def test_new_commands_reject_bad_arguments_and_mentions(self):
        for text in ["/search", "/search x -p 0", "/search x -c", "/search x -p 2 -p 3", "/search x --unknown 2",
                     "/preview 0", "/preview 123 -f mp4", "/preview 123 -m NM,HD", "/preview 123 -m", "/preview 123:3",
                     "/cover -1", "/beatmapset 2147483648", "/bpm 123 extra"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                arguments.parse_command(text, [])
        for text in ["/search x", "/preview 123", "/bpm 123", "/cover 123", "/beatmapset 123"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                arguments.parse_command(text, ["200"])

    def test_structured_api_errors(self):
        command = arguments.parse_command("/cover 123", [])
        self.assertIn("谱面", service.error_message(command, 404, '{"code":"BEATMAP_NOT_FOUND"}', None))
        command = arguments.parse_command("/stat", ["200"])
        self.assertIn("对方", service.error_message(command, 404, '{"code":"USER_NOT_BOUND"}', None))

    def test_history_days_use_hash_and_preserve_mode(self):
        for text, name, days, mode in [("/nb", "nb", 1, None), ("/nb#7:3", "nb", 7, 3),
                                      ("/history", "history", 30, None), ("/history #90:1", "history", 90, 1)]:
            with self.subTest(text=text):
                command = arguments.parse_command(text, ["200"])
                self.assertEqual((command.name, command.days, command.mode, command.target_uid), (name, days, mode, "200"))

    def test_extended_query_contracts(self):
        cases = [("/nb #7:3", "/score/new_best_plays", {"days": 7}),
                 ("/fix:3", "/score/fix", {}),
                 ("/analyze:3", "/user_info/extra/performance_analyze", {"theme": "default"}),
                 ("/history #90:3", "/user_info/history", {"days": 90, "format": "png"}),
                 ("/score 123:3", "/score/user_score", {"beatmap_id": 123, "theme": "yaowan"}),
                 ("/scorehistory 123 -m hd,hr -p 2:3", "/score/history", {"beatmap_id": 123, "mods": "HD,HR", "page": 2, "format": "png"})]
        for text, path, expected in cases:
            with self.subTest(text=text):
                command = arguments.parse_command(text, ["200"])
                request = service.build_request(command, identity.Identity("qq", "100"), "yaowan")
                self.assertEqual((request.method, request.path, request.image), ("GET", path, True))
                self.assertEqual(request.params["platform_uid"], "200")
                self.assertEqual(request.params["game_mode"], 3)
                for key, value in expected.items():
                    self.assertEqual(request.params[key], value)
                self.assertNotIn("legacy_only", request.params)

    def test_extended_invalid_arguments(self):
        for text in ["/nb 7", "/history 30", "/nb #0", "/nb #366", "/nb #7 #8", "/history #3651",
                     "/nb #abc", "/history #7x", "/fix #7", "/analyze 3", "/score", "/scorehistory -1",
                     "/score 123 -p 2", "/scorehistory 123 -p 0", "/scorehistory 123 -p",
                     "/scorehistory 123 -m NM,HD", "/scorehistory 123 -m HD,", "/scorehistory 123 -p 2 -p 3",
                     "/history:4", "/scorehistory 123 #7"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                arguments.parse_command(text, [])

    def test_stat_comparison_days_are_forwarded(self):
        cases = [
            ("/statme", [], None, None, None),
            ("/statme #0", [], 0, None, None),
            ("/statme #7:3", [], 7, 3, None),
            ("/stat Player Name #7:1", [], 7, 1, "Player Name"),
            ("/stat #30:3", ["200"], 30, 3, None),
            ("/statme #99999999999999999999", [], 2147483647, None, None),
        ]
        for text, mentions, days, mode, username in cases:
            with self.subTest(text=text):
                command = arguments.parse_command(text, mentions)
                self.assertEqual((command.days, command.mode, command.username), (days, mode, username))
                request = service.build_request(command, identity.Identity("qq", "100"), "default")
                self.assertEqual(request.path, "/user_info")
                self.assertEqual(request.params.get("compare_with"), days)
                self.assertEqual(request.params.get("game_mode"), mode)
                self.assertEqual(request.params.get("user_name"), username)
                self.assertEqual(request.params["platform_uid"], "200" if mentions else "100")

    def test_stat_comparison_rejects_invalid_days(self):
        for text in ["/statme #-1", "/statme #abc", "/statme #1.5", "/statme #7 #8",
                     "/stat Player #7 #8", "/statme 7", "/stat #7"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                arguments.parse_command(text, [])

    def test_mode_suffix_and_username_spaces(self):
        command = arguments.parse_command("/stat Player Name:3", [])
        self.assertEqual((command.name, command.username, command.mode), ("stat", "Player Name", 3))
        self.assertEqual(arguments.parse_command("/statme:0", []).mode, 0)
        self.assertEqual(arguments.parse_command("/bp 1-10:3", []).last, 10)

    def test_mention_and_default_mode(self):
        command = arguments.parse_command("/pr :3", ["200"])
        request = service.build_request(command, identity.Identity("qq", "100"), "default")
        self.assertEqual(request.params["platform_uid"], "200")
        self.assertEqual(request.params["game_mode"], 3)
        self.assertFalse(request.params["include_fails"])
        request = service.build_request(arguments.parse_command("/recent", []), identity.Identity("qq", "100"), "default")
        self.assertTrue(request.params["include_fails"])
        self.assertNotIn("game_mode", request.params)
        self.assertNotIn("recent_end", request.params)
        self.assertNotIn("legacy_only", request.params)

    def test_bp_single_range_and_mutation_contract(self):
        caller = identity.Identity("qq", "100")
        request = service.build_request(arguments.parse_command("/bp 3", []), caller, "yaowan")
        self.assertEqual(request.path, "/score/best_play")
        self.assertEqual(request.params["theme"], "yaowan")
        request = service.build_request(arguments.parse_command("/bp 1-10", ["200"]), caller, "yaowan")
        self.assertEqual(request.path, "/score/best_plays")
        self.assertNotIn("theme", request.params)
        request = service.build_request(arguments.parse_command("/bind Player Name", []), caller, "default")
        self.assertEqual(request.body, {"platform": "qq", "platformUid": "100", "osuUsername": "Player Name"})
        self.assertEqual(service.build_request(arguments.parse_command("/mode mania", []), caller, "default").body["gameMode"], 3)
        self.assertEqual(service.build_request(arguments.parse_command("/beatmap 123", []), caller, "yaowan").params, {"beatmap_id": 123, "theme": "default"})

    def test_invalid_arguments(self):
        cases = [("/pr 2", []), ("/recent 1-5", []), ("/statme:4", []), ("/statme:abc", []),
                 ("/bp 0", []), ("/bp 1-21", []), ("/bp 10-1", []), ("/bp 101", []),
                 ("/stat", []), ("/bind", []), ("/mode 4", []), ("/beatmap -1", []),
                 ("/unbind", ["200"]), ("/statme", ["200"]), ("/stat Player", ["200"]),
                 ("/pr", ["200", "300"])]
        for text, mentions in cases:
            with self.subTest(text=text, mentions=mentions), self.assertRaises(ValueError):
                arguments.parse_command(text, mentions)

    def test_platform_identity_is_not_session_id(self):
        self.assertEqual(identity.resolve_identity("aiocqhttp", "bot1", "100"), identity.Identity("qq", "100"))
        self.assertEqual(identity.resolve_identity("qq_official", "bot1", "100").platform, "qq_official:bot1")
        self.assertEqual(identity.resolve_identity("discord", "bot1", "100").platform, "discord")
        self.assertNotEqual(identity.resolve_identity("custom", "bot1", "100").platform,
                            identity.resolve_identity("custom", "bot2", "100").platform)

    def test_real_components_ignore_bot_and_keep_target(self):
        event = event_for([At(qq="999"), Plain("/bp "), At(qq="200"), Plain(" 1-10:3")])
        self.assertEqual(main.mentioned_users(event), ["200"])
        command = arguments.parse_command(main.command_text(event), main.mentioned_users(event))
        self.assertEqual((command.target_uid, command.first, command.last, command.mode), ("200", 1, 10, 3))

    def test_discord_structured_mentions_and_telegram_unsupported(self):
        event = event_for([Plain("/pr <@200>:3")], "discord", SimpleNamespace(mentions=[SimpleNamespace(id=200)]))
        self.assertEqual(arguments.parse_command(main.command_text(event), main.mentioned_users(event)).target_uid, "200")
        event = event_for([At(qq="player", name="player"), Plain("/pr @player")], "telegram")
        with self.assertRaises(ValueError):
            main.mentioned_users(event)

    def test_filter_does_not_capture_ordinary_chat(self):
        command_filter = main.MintCommandFilter()
        for text in ["/statme:3", "/pr", "/recent :1", "/bp 1-10", "/minthelp"]:
            self.assertTrue(command_filter.filter(event_for([Plain(text)]), {}))
        for text in ["statme", "recent news", "/statme_extra", "hello /pr", "/osu stat"]:
            self.assertFalse(command_filter.filter(event_for([Plain(text)]), {}))
        self.assertTrue(command_filter.filter(event_for([Plain("statme:3")], wake=True), {}))
        self.assertEqual(star_map[main.MintOsuPlugin.__module__].name, "astrbot_plugin_mint_osu")

    def test_official_qq_mentions_use_member_openid(self):
        raw = SimpleNamespace(group_openid="group", mentions=[SimpleNamespace(id="mention-id", member_openid="member-id")])
        event = event_for([At(qq="999"), Plain("/stat <@mention-id>:3")], "qq_official", raw)
        command = arguments.parse_command(main.command_text(event), main.mentioned_users(event))
        self.assertEqual((command.target_uid, command.mode), ("member-id", 3))
        raw.mentions = [SimpleNamespace(id="mention-id")]
        with self.assertRaises(ValueError):
            main.mentioned_users(event)
        with self.assertRaises(ValueError):
            main.mentioned_users(event_for([Plain("/pr "), AtAll()]))

    def test_slack_and_telegram_bot_mentions(self):
        event = event_for([At(qq="200"), Plain("/bp 2:1")], "slack")
        command = arguments.parse_command(main.command_text(event), main.mentioned_users(event))
        self.assertEqual(command.target_uid, "200")
        event = event_for([At(qq="MintBot", name="MintBot"), Plain("/statme")], "telegram")
        event.message_obj.self_id = "MintBot"
        self.assertEqual(main.mentioned_users(event), [])

    def test_bind_conflict_and_target_unbound_messages(self):
        command = arguments.parse_command("/bind Player", [])
        self.assertIn("先使用 unbind", service.error_message(command, 409, "User already bound", None))
        command = arguments.parse_command("/stat", ["200"])
        self.assertIn("对方", service.error_message(command, 404, "User not found", None))
        self.assertIn("5 秒", service.error_message(command, 503, "", "5"))


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_beatmap_links_send_the_correct_card(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        plugin._client = self.client
        link = "https://osu.ppy.sh/beatmapsets/123"
        for parts, path, parameter, value in [
            ([Plain("https://osu.ppy.sh/community/matches/123")], "/multiplayer/history", "mp_id", "123"),
            ([Plain("https://osu.ppy.sh/mp/123/?x=1#event")], "/multiplayer/history", "mp_id", "123"),
            ([Plain(link)], "/beatmap/beatmapset", "beatmapset_id", "123"),
            ([Plain(link + "#osu/456")], "/beatmap/beatmap", "beatmap_id", "456"),
            ([At(qq="999"), Plain(link + "?x=1#osu/456")], "/beatmap/beatmap", "beatmap_id", "456"),
        ]:
            with self.subTest(parts=parts):
                event = event_for(parts)
                self.assertTrue(main.MintCommandFilter().filter(event, {}))
                results = [result async for result in plugin.handle_command(event)]
                self.assertEqual(len(results), 1)
                self.assertIsInstance(results[0].chain[0], Image)
                self.assertEqual(self.requests[-1][1], path)
                self.assertEqual(self.requests[-1][2][parameter], value)

    async def test_match_queries_and_page_headers_use_image_chain(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        plugin._client = self.client
        self.extra_headers = {"X-Page": "2", "X-Page-Count": "3"}
        for text, path in [("/mp 123 -p 2 --trim 2,1", "/multiplayer/history"),
                           ("/rating https://osu.ppy.sh/mp/123 -a bathbot -p 2 --trim 2,1", "/multiplayer/rating")]:
            event = event_for([Plain(text)])
            self.assertTrue(main.MintCommandFilter().filter(event, {}))
            results = [result async for result in plugin.handle_command(event)]
            self.assertIsInstance(results[0].chain[0], Image)
            self.assertIn("2/3", results[0].chain[1].text)
            self.assertIn("--trim 2,1", results[0].chain[1].text)
            self.assertEqual(self.requests[-1][2]["trim"], "2,1")
            self.assertEqual(self.requests[-1][1], path)
            self.assertEqual(self.requests[-1][2]["mp_id"], "123")
            self.assertNotIn("platform_uid", self.requests[-1][2])
        self.assertEqual(self.requests[-1][2]["algorithm"], "bathbot")
        for name in ("mp", "rating"):
            for page_option in ("", " -p 0"):
                event = event_for([Plain(f"/{name} 123{page_option}")])
                results = [result async for result in plugin.handle_command(event)]
                self.assertIsInstance(results[0].chain[0], Image)
                self.assertIn("全部", results[0].chain[1].text)
                self.assertEqual(self.requests[-1][2]["page"], "0")

    async def test_all_extended_commands_send_images_for_mentioned_user(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {"theme": "yaowan"})
        plugin._client = self.client
        for text in ["/nb #7:3", "/fix:3", "/analyze:3", "/history #90:3", "/score 123:3", "/scorehistory 123 -m NM -p 2:3"]:
            with self.subTest(text=text):
                event = event_for([Plain(text), At(qq="200")])
                self.assertTrue(main.MintCommandFilter().filter(event, {}))
                results = [result async for result in plugin.handle_command(event)]
                self.assertIsInstance(results[0].chain[0], Image)
                self.assertEqual(self.requests[-1][2]["platform_uid"], "200")
                self.assertEqual(self.requests[-1][2]["game_mode"], "3")
        self.assertEqual(self.requests[3][2]["format"], "png")
        self.assertEqual(self.requests[5][2]["format"], "png")
        self.assertEqual(self.requests[5][2]["mods"], "NM")

    async def asyncSetUp(self):
        self.requests = []
        self.status = 200
        self.reply = PNG
        self.content_type = "image/png"
        self.extra_headers = {}
        self.multi_params = []
        async def handler(request):
            self.requests.append((request.method, request.path, dict(request.query), request.headers.get("access_token"),
                                  await request.json() if request.method == "POST" else None))
            self.multi_params.append(request.query.getall("mods", []))
            return web.Response(status=self.status, body=self.reply, content_type=self.content_type, headers={"Retry-After": "5", **self.extra_headers})
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        self.server = TestServer(app)
        await self.server.start_server()
        self.client = client_module.MintClient(str(self.server.make_url("")), "test-secret")

    async def asyncTearDown(self):
        await self.client.close()
        await self.server.close()

    async def test_video_binary_and_actual_attachment_component(self):
        self.reply, self.content_type = b"\x00\x00\x00\x18ftypisomfixture", "video/mp4"
        plugin = main.MintOsuPlugin(None, {"base_url": str(self.server.make_url('/')).rstrip('/'), "access_token": "token"})
        plugin._client = self.client
        results = [r async for r in plugin.handle_command(event_for([Plain('/previewv 123 -m HD,DT')]))]
        component = results[0].chain[0]
        self.assertIsInstance(component, main.Video)
        path = component.file.removeprefix('file://')
        try:
            self.assertEqual(Path(path).read_bytes(), self.reply)
        finally:
            os.unlink(path)
        self.assertEqual(self.requests[-1][1], '/beatmap/preview/video')
        self.assertEqual(self.multi_params[-1], ['HD', 'DT'])
        self.reply = b'not a video'
        with self.assertRaises(client_module.MintAPIError):
            await self.client.request(service.build_request(arguments.parse_command('/previewv 123', []), identity.resolve_identity('aiocqhttp', 'adapter-1', '100'), 'default'))

    async def test_live_json_larger_than_default_and_delete_no_content(self):
        self.reply, self.content_type = b'{"padding":"' + b'x' * 70000 + b'"}', "application/json"
        result = await self.client.request(service.Request("GET", "/multiplayer/live/subscriptions/test/updates", {}, image=False, json_limit=8 * 1024 * 1024))
        self.assertEqual(len(result['padding']), 70000)
        with self.assertRaises(client_module.MintAPIError):
            await self.client.request(service.Request("GET", "/other", {}, image=False))
        self.status = 204
        self.assertEqual(await self.client.request(service.Request("DELETE", "/multiplayer/live/subscriptions/test", {}, image=False)), {})

    async def test_auth_query_and_binary_image(self):
        command = arguments.parse_command("/pr:3", [])
        result = await self.client.request(service.build_request(command, identity.Identity("qq", "100"), "default"))
        self.assertEqual(result, PNG)
        method, path, params, token, _ = self.requests[0]
        self.assertEqual((method, path, token), ("GET", "/score/recent_play", "test-secret"))
        self.assertEqual(params["include_fails"], "false")
        self.assertEqual(params["game_mode"], "3")

    async def test_preview_gif_repeated_mods_and_cover_jpeg(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        plugin._client = self.client
        self.reply, self.content_type = b"GIF89a" + b"fixture", "image/gif"
        results = [result async for result in plugin.handle_command(event_for([Plain("/preview 123 -m HD,DT")]))]
        self.assertIsInstance(results[0].chain[0], Image)
        self.assertEqual(self.multi_params[-1], ["HD", "DT"])
        self.assertEqual(self.requests[-1][2]["selection"], "auto")
        self.reply, self.content_type = b"\xff\xd8\xfffixture", "image/jpeg"
        results = [result async for result in plugin.handle_command(event_for([Plain("/cover 123")]))]
        self.assertIsInstance(results[0].chain[0], Image)
        self.reply, self.content_type = b"GIF89afixture", "image/gif"
        request = service.build_request(arguments.parse_command("/preview 123 -f png", []), identity.Identity("qq", "100"), "default")
        with self.assertRaises(client_module.MintAPIError):
            await self.client.request(request)

    async def test_search_image_preserves_pagination_metadata(self):
        self.extra_headers = {"X-Page": "2", "X-Page-Count": "10", "X-Total": "120", "X-Next-Cursor": "abc+/="}
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        plugin._client = self.client
        results = [result async for result in plugin.handle_command(event_for([Plain("/search Blue Zenith -p 2:0")]))]
        self.assertIsInstance(results[0].chain[0], Image)
        self.assertIn("2/10", results[0].chain[1].text)
        self.assertIn("-c abc+/=", results[0].chain[1].text)
        self.assertEqual(self.requests[-1][2]["mode"], "osu")

    async def test_post_json_and_no_automatic_retry(self):
        command = arguments.parse_command("/bind Player Name", [])
        self.reply, self.content_type = b'{"message":"ok"}', "application/json"
        await self.client.request(service.build_request(command, identity.Identity("qq", "100"), "default"))
        self.assertEqual(self.requests[0][4]["osuUsername"], "Player Name")
        self.status, self.reply = 503, b'{"error":"busy"}'
        with self.assertRaises(client_module.MintAPIError) as caught:
            await self.client.request(service.build_request(command, identity.Identity("qq", "100"), "default"))
        self.assertEqual(caught.exception.retry_after, "5")
        self.assertEqual(len(self.requests), 2)

    async def test_plugin_handler_uses_actual_astrbot_image_component(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {"theme": "default"})
        plugin._client = self.client
        event = event_for([Plain("/stat "), At(qq="200"), Plain(":3")], group=False)
        results = [result async for result in plugin.handle_command(event)]
        self.assertIsInstance(results[0].chain[0], Image)
        self.assertEqual(await results[0].chain[0].convert_to_base64(), "iVBORw0KGgpmaXh0dXJl")
        self.assertEqual(self.requests[0][2]["platform_uid"], "200")
        self.assertTrue(event.is_stopped())
        await plugin.terminate()
        self.assertTrue(self.client._session.closed)

    async def test_statme_unbound_and_bp_empty_are_distinct(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        plugin._client = self.client
        self.status, self.reply, self.content_type = 404, b"User not found", "text/plain"
        results = [result async for result in plugin.handle_command(event_for([Plain("/statme")]))]
        self.assertIn("使用 bind 用户名", results[0].chain[0].text)
        self.reply = b"No best play record found"
        results = [result async for result in plugin.handle_command(event_for([Plain("/bp")]))]
        self.assertIn("没有符合条件", results[0].chain[0].text)

    async def test_invalid_image_and_plaintext_auth_error(self):
        request = service.build_request(arguments.parse_command("/statme", []), identity.Identity("qq", "100"), "default")
        self.reply = b"not a png"
        with self.assertRaises(client_module.MintAPIError):
            await self.client.request(request)
        self.status, self.reply, self.content_type = 403, b"Access Token required", "text/plain"
        with self.assertRaises(client_module.MintAPIError) as caught:
            await self.client.request(request)
        self.assertEqual(caught.exception.status, 403)

    async def test_list_selection_and_reply_receipts(self):
        from astrbot.api.message_components import Reply
        from unittest.mock import AsyncMock
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        plugin._client = self.client
        maps = plugin._maps
        for adapter, attr, method, receipt in [
            ("aiocqhttp", "bot", "send_group_msg", {"message_id": 321}),
            ("telegram", "client", "send_photo", SimpleNamespace(message_id=321)),
        ]:
            self.extra_headers = {"X-Beatmap-Rows": "3:123:45:2,4:234:56:3"}
            event = event_for([Plain("/bp 3-4")], adapter=adapter)
            event.message_obj.message_id = "111"
            client = SimpleNamespace(**{method: AsyncMock(return_value=receipt)})
            setattr(event, attr, client)
            gen = plugin.handle_command(event)
            result = await anext(gen)
            self.assertIsInstance(result.chain[0], Image)
            self.assertIs(await getattr(getattr(event, attr), method)(), receipt)
            await gen.aclose()
            self.assertIs(getattr(event, attr), client)
            self.assertEqual(maps.parse(event, "s #4", [])[0].mode, 3)
            self.assertEqual(maps.parse(event, "m #3", [])[0].beatmap_id, 123)
            self.extra_headers = {"X-Beatmap-Rows": "3::99:"}
            results = [r async for r in plugin.handle_command(event_for([Plain("/search foo")], adapter))]
            self.assertEqual(maps.parse(event, "a #3", [])[0].beatmap_id, 99)
            with self.assertRaises(ValueError):
                maps.parse(event, "m #3", [])
            for mid in [111, 321]:
                quoted = event_for([Reply(id=mid), Plain("/a #3")], adapter)
                self.assertEqual(maps.parse(quoted, "a #3", [])[0].beatmap_id, 45)
                self.assertEqual(maps.parse(quoted, "m 678", [])[0].beatmap_id, 678)
                with self.assertRaises(ValueError):
                    maps.parse(quoted, "m", [])
                quoted.message_obj.self_id = "10001"
                with self.assertRaises(ValueError):
                    maps.parse(quoted, "a #3", [])
            with self.assertRaises(ValueError):
                maps.parse(event, "m #9", [])

    async def test_map_context(self):
        from unittest.mock import patch
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        plugin._client = self.client
        self.extra_headers = {"X-Beatmap-Id": "456", "X-Beatmapset-Id": "123", "X-Game-Mode": "3"}
        event = event_for([Plain("/p")])
        results = [r async for r in plugin.handle_command(event)]
        self.assertIsInstance(results[0].chain[0], Image)
        self.extra_headers = {}
        for text in ["/m", "/s"]:
            results = [r async for r in plugin.handle_command(event_for([Plain(text)]))]
            self.assertEqual(self.requests[-1][2]["beatmap_id"], "456")
        self.assertEqual(self.requests[-1][2]["game_mode"], "3")
        maps = plugin._maps
        self.assertEqual(maps.parse(event, "a", [])[0].beatmap_id, 123)
        self.assertEqual(maps.parse(event, "preview -m DT", [])[0].mods, "DT")
        self.assertEqual(maps.parse(event, "s:1", [])[0].mode, 1)
        self.assertEqual(maps.parse(event, "compare", ["101"])[0].beatmap_id, 456)
        self.assertEqual(maps.parse(event, "m 789", [])[0].beatmap_id, 789)
        other = event_for([Plain("/m")])
        other.message_obj.sender.user_id = "101"
        self.assertEqual(maps.lookup(other).bid, 456)
        with patch.object(other, "get_group_id", return_value="other-group"):
            self.assertIsNone(maps.lookup(other))
        self.assertIsNone(maps.lookup(event_for([Plain("/m")], group=False)))
        plugin.config["beatmap_context_group"] = False
        self.assertIsNone(maps.lookup(other))
        with patch(main.BeatmapContext.__module__ + ".monotonic", return_value=float("inf")):
            self.assertIsNone(maps.lookup(event))
        maps.remember(event, importlib.import_module(package + ".beatmap_context").Map(456, 123))
        plugin.config["beatmap_context_enabled"] = False
        with self.assertRaises(ValueError):
            maps.parse(event, "m", [])

    def test_yumubot_switch(self):
        config = {"yumubot_aliases": False}
        for alias in arguments.ALIASES:
            event = event_for([Plain("/" + alias.upper())])
            self.assertIsNone(main.normalized_command(event, config, {}))
            self.assertEqual(main.normalized_command(event, {}, {}), alias.upper())
        for name in set(arguments.ALIASES.values()):
            self.assertEqual(main.normalized_command(event_for([Plain("/" + name)]), config, {}), name)
        for alias, original in [("I #7:3", "statme #7:3"), ("info peppy", "stat peppy"),
                                ("b 2", "bp 2"), ("s 123", "score 123"), ("bi peppy", "bind peppy"),
                                ("ba", "analyze"), ("bf", "fix"), ("t", "nb"), ("map 123", "beatmap 123")]:
            self.assertEqual(arguments.parse_command(alias, []), arguments.parse_command(original, []))

    async def test_aliases_and_preview_audio(self):
        from unittest.mock import patch
        plugin = main.MintOsuPlugin(SimpleNamespace(), {"command_prefixes": ["!"]})
        for short, full in [("p:3", "pr:3"), ("r:1", "recent:1"), ("help", "minthelp")]:
            text = main.normalized_command(event_for([Plain("!" + short)]), plugin.config, {})
            self.assertEqual(arguments.parse_command(text, []), arguments.parse_command(full, []))
        with patch.object(main, "download_preview", return_value=b"audio") as download:
            for text in ["!sound 123", "!a https://osu.ppy.sh/beatmapsets/123#mania/456"]:
                results = [r async for r in plugin.handle_command(event_for([Plain(text)]))]
                self.assertIsInstance(results[0].chain[0], main.Record)
                self.assertEqual(download.await_args.args[1], 123)
            download.return_value = None
            results = [r async for r in plugin.handle_command(event_for([Plain("!a 123")]))]
            self.assertIn("无法获取预览音频", results[0].chain[0].text)
        with self.assertRaises(ValueError):
            arguments.parse_command("sound 0", [])

    async def test_custom_prefix_dispatch_and_help_keep_media(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {"command_prefixes": ["!", "！", "/"]})
        plugin._client = self.client
        for prefix in ["!", "！"]:
            event = event_for([Plain(prefix + "bp 2:3")])
            from unittest.mock import patch
            with patch.dict(main.star_map, {main.__name__: SimpleNamespace(star_cls=plugin)}):
                self.assertTrue(main.MintCommandFilter().filter(event, {}))
            results = [r async for r in plugin.handle_command(event)]
            self.assertIsInstance(results[0].chain[0], Image)
            self.assertEqual(self.requests[-1][2]["best_index"], "2")
            self.assertEqual(self.requests[-1][2]["game_mode"], "3")
        results = [r async for r in plugin.handle_command(event_for([Plain("!minthelp")]))]
        self.assertIsInstance(results[0].chain[0], Image)
        self.assertEqual(len(results[0].chain), 1)
        self.status = 500
        results = [r async for r in plugin.handle_command(event_for([Plain("!minthelp")]))]
        self.assertEqual(len(results[0].chain), 1)
        self.assertIn("\nstatme ", results[0].chain[0].text)
        self.assertIn("\nrank:3、top5：", results[0].chain[0].text)

    async def test_help_returns_image_without_player_identity_or_theme(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {"theme": "invalid"})
        plugin._client = self.client
        results = [r async for r in plugin.handle_command(event_for([Plain("/minthelp")]))]
        self.assertIsInstance(results[0].chain[0], Image)
        self.assertEqual(len(results[0].chain), 1)
        self.assertEqual(self.requests[-1][:4], ("GET", "/help/image", {}, "test-secret"))

    async def test_onebot_group_help_includes_song_guess_in_text_fallback(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {"command_prefixes": ["!"]})
        plugin._client = self.client
        event = event_for([Plain("!minthelp")])
        event.message_obj.group_id = "123"
        results = [r async for r in plugin.handle_command(event)]
        self.assertIsInstance(results[0].chain[0], Image)
        self.assertEqual(len(results[0].chain), 1)

        self.status = 500
        results = [r async for r in plugin.handle_command(event)]
        self.assertEqual(len(results[0].chain), 1)
        for command in ("：猜歌 ", "、谱面猜歌 ", "、猜歌提示", "、作答 ", "、取消猜歌"):
            self.assertIn(command, results[0].chain[0].text)

    async def test_help_failure_falls_back_to_text_and_keeps_admin_hint(self):
        for status, body, content_type in [(500, b'{"code":"RENDER_FAILED"}', "application/problem+json"),
                                          (404, b"not found", "text/plain"),
                                          (200, b"not a png", "image/png")]:
            with self.subTest(status=status, body=body):
                self.status, self.reply, self.content_type = status, body, content_type
                plugin = main.MintOsuPlugin(SimpleNamespace(), {})
                plugin._client = self.client
                event = event_for([Plain("/minthelp")], adapter="qq_official", group=False)
                event.is_admin = lambda: True
                results = [r async for r in plugin.handle_command(event)]
                self.assertIn("\nstatme ", results[0].chain[0].text)
                text = results[0].chain[0].text
                for hidden in ("rank", "top5", "mpwatch", "bpwatch", "猜歌", "订阅"):
                    self.assertNotIn(hidden, text)
                self.assertIn("mp 比赛", text)
                self.assertIn("；mintpanel ", results[0].chain[1].text)

    async def test_help_image_keeps_admin_hint_only_in_official_admin_private_chat(self):
        for adapter, group, admin, count in [("qq_official", False, True, 2),
                ("qq_official", False, False, 1), ("qq_official", True, True, 1),
                ("qq_official_webhook", True, False, 1), ("aiocqhttp", False, True, 1)]:
            plugin = main.MintOsuPlugin(SimpleNamespace(), {})
            plugin._client = self.client
            event = event_for([Plain("/minthelp")], adapter=adapter, group=group)
            event.is_admin = lambda: admin
            results = [r async for r in plugin.handle_command(event)]
            self.assertIsInstance(results[0].chain[0], Image)
            self.assertEqual(len(results[0].chain), count)
            expected = {"variant": "qq_official"} if adapter.startswith("qq_official") else {}
            self.assertEqual(self.requests[-1][2], expected)

    async def test_help_and_validation_do_not_require_api(self):
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        event = event_for([Plain("/minthelp")])
        results = [result async for result in plugin.handle_command(event)]
        self.assertIn("\nstatme ", results[0].chain[0].text)
        results = [result async for result in plugin.handle_command(event_for([Plain("/recent 2")]))]
        self.assertIn("只查询最近一条", results[0].chain[0].text)
        self.assertEqual(self.requests, [])

class QQAdminTests(unittest.IsolatedAsyncioTestCase):
    async def test_guards_do_not_publish(self):
        from unittest.mock import patch
        plugin = main.MintOsuPlugin(SimpleNamespace(), {})
        for adapter, group, admin in [('aiocqhttp', False, True), ('discord', False, True),
                                      ('qq_official', True, True), ('qq_official', False, False)]:
            event = event_for([Plain('/mintmenu')], adapter=adapter, group=group)
            event.is_admin = lambda: admin
            with patch.object(main.update_qq_menu, 'publish') as publish:
                self.assertTrue(main.MintCommandFilter().filter(event, {}))
                results = [x async for x in plugin.handle_command(event)]
                self.assertTrue(results[0].chain[0].text)
                publish.assert_not_called()

    async def test_publish_targets_current_adapter_without_mintapi(self):
        from unittest.mock import patch
        context = SimpleNamespace(get_platform_inst=lambda pid: SimpleNamespace(config={
            'id': pid, 'type': 'qq_official', 'enable': True, 'appid': '123', 'secret': 'test'}))
        plugin = main.MintOsuPlugin(context, {})
        for name, publisher in [('mintmenu', main.update_qq_menu), ('mintpanel', main.update_qq_panels)]:
            event = event_for([Plain('/' + name)], adapter='qq_official', group=False)
            event.is_admin = lambda: True
            def publish(*args, **kwargs):
                self.assertEqual(args[1], 'adapter-1')
                self.assertEqual(kwargs['config']['platform'][0]['id'], 'adapter-1')
                kwargs['report']('核验通过')
            with patch.object(publisher, 'publish', side_effect=publish):
                results = [x async for x in plugin.handle_command(event)]
                self.assertEqual(results[0].chain[0].text, '核验通过')
        self.assertIsNone(plugin._client)

    async def test_partial_failure_and_busy(self):
        from unittest.mock import patch
        plugin = main.MintOsuPlugin(SimpleNamespace(get_platform_inst=lambda pid: SimpleNamespace(config={})), {})
        event = event_for([Plain('/mintpanel')], adapter='qq_official', group=False)
        event.is_admin = lambda: True
        def publish(*args, **kwargs):
            kwargs['report']('c2c 面板已提交')
            raise RuntimeError('group 面板读取核验失败')
        with patch.object(main.update_qq_panels, 'publish', side_effect=publish):
            results = [x async for x in plugin.handle_command(event)]
            self.assertIn('c2c 面板已提交', results[0].chain[0].text)
            self.assertIn('group 面板读取核验失败', results[0].chain[0].text)
        async with plugin._qq_publish_lock:
            with self.assertRaisesRegex(ValueError, '正在更新'):
                await plugin._publish_qq('mintpanel', event)

    def test_admin_commands_reject_parameters(self):
        for text in ['/mintmenu x', '/mintpanel:3']:
            with self.assertRaises(ValueError):
                arguments.parse_command(text, [])

    def test_subscription_config_validation(self):
        import tempfile
        from pathlib import Path
        for interval, limit in [(9, 3), (30, 0), (3601, 3), (30, 21)]:
            with self.assertRaises(ValueError):
                main.Subscriptions('/unused', None, None, interval, limit)
        with tempfile.TemporaryDirectory() as folder:
            watch = main.Subscriptions(Path(folder) / 'test.db', None, None, 60, 5)
            self.assertEqual((watch.poll_interval, watch.max_per_session), (60, 5))
            watch.db.close()


if __name__ == "__main__":
    unittest.main()
