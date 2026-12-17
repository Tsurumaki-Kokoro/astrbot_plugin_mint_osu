"""Bounded per-conversation map memory. Never retain images or player names."""
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, replace
import re
from time import monotonic

from astrbot.api.message_components import Reply

from .arguments import ALIASES, COMMAND_PATTERN, parse_command

SET_COMMANDS = {"sound", "beatmapset"}
MODE_COMMANDS = {"score", "scorehistory", "compare"}
CONSUMERS = SET_COMMANDS | MODE_COMMANDS | {"beatmap", "bpm", "cover", "preview", "previewv"}


@dataclass(frozen=True)
class Map:
    bid: int | None
    sid: int | None
    mode: int | None = None


def number(raw):
    if raw and re.fullmatch(r"[0-9]{1,10}", raw) and 0 < int(raw) <= 2147483647:
        return int(raw)
    return None


class BeatmapContext:
    def __init__(self, config):
        self.config = config
        self.entries = OrderedDict()

    def scope(self, event):
        private = event.is_private_chat()
        session = event.get_sender_id() if private else (event.get_group_id() or event.unified_msg_origin)
        return (event.get_platform_id(), event.get_self_id(), private, session)

    def keys(self, event):
        scope = self.scope(event)
        yield (*scope, event.get_sender_id()), "personal", 600
        if not event.is_private_chat() and self.config.get("beatmap_context_group", True):
            yield (*scope, None), "group", 180

    def put(self, key, value, seconds):
        self.entries[key] = (monotonic() + seconds, value)
        self.entries.move_to_end(key)
        while len(self.entries) > 4096:
            self.entries.popitem(last=False)

    def get(self, key):
        if key in self.entries:
            expires, value = self.entries[key]
            if expires > monotonic():
                return value
            del self.entries[key]
        return None

    def remember(self, event, value):
        for key, kind, default in self.keys(event):
            seconds = int(self.config.get(f"beatmap_context_{kind}_seconds", default))
            self.put((key, isinstance(value, dict)), value, seconds)
        return value

    def lookup(self, event, index=None):
        reply = next((part for part in event.get_messages() if isinstance(part, Reply)), None)
        if reply and self.config.get("beatmap_context_reply", True):
            value = self.get((self.scope(event), "reply", str(reply.id)))
            if value is None:
                raise ValueError("引用消息没有可用的谱面记录或已过期，请手动指定 ID。")
        else:
            value = None
            for key, _, _ in self.keys(event):
                value = self.get((key, index is not None))
                if value is not None:
                    break
        if index is not None:
            if not isinstance(value, dict) or index not in value:
                raise ValueError("未找到该序号，请使用最近列表图片上标出的 #序号。")
            return value[index]
        if isinstance(value, dict):
            raise ValueError("请指定列表中的 #序号。")
        return value

    @contextmanager
    def track(self, event, value):
        # AstrBot sends the yielded chain before resuming the command generator.
        # Wrap only this event's transport, never the shared bot or its class.
        if not value or not self.config.get("beatmap_context_reply", True):
            yield
            return
        scope = self.scope(event)
        ttl = int(self.config.get("beatmap_context_personal_seconds", 600))

        def save(message_id):
            if message_id:
                self.put((scope, "reply", str(message_id)), value, ttl)

        save(getattr(event.message_obj, "message_id", None))
        adapter = event.get_platform_name().lower()
        if adapter in {"aiocqhttp", "onebot", "onebot_v11", "qq"}:
            attr, methods = "bot", {"send_group_msg", "send_private_msg", "send"}
        elif adapter == "telegram":
            attr, methods = "client", {"send_photo", "send_animation"}
        else:
            yield
            return
        original = getattr(event, attr, None)
        if original is None:
            yield
            return
        setattr(event, attr, ReceiptClient(original, methods, save))
        try:
            yield
        finally:
            setattr(event, attr, original)

    def parse(self, event, text, mentions):
        match = COMMAND_PATTERN.match(text)
        token = match[1].lower() if match else ""
        name = ALIASES.get(token, token)
        if not self.config.get("beatmap_context_enabled", True):
            self.entries.clear()
            return parse_command(text, mentions), None
        if name not in CONSUMERS:
            return parse_command(text, mentions), None
        tail = text[match.end():].strip()
        selection = re.match(r"^#([0-9]{1,3})(?=\s|:|$)", tail)
        if selection:
            tail = tail[selection.end():].strip()
        if tail and not tail.startswith((":", "-m", "-f", "-p", "-s", "-d", "-l")):
            return parse_command(text, mentions), None
        current = self.lookup(event, int(selection[1]) if selection else None)
        identifier = (current.sid if name in SET_COMMANDS else current.bid) if current else None
        if not identifier:
            kind = "谱面集" if name in SET_COMMANDS else "谱面"
            raise ValueError(f"没有可用的{kind}上下文，请指定{kind} ID 或先查询 pr / recent。")
        command = parse_command(f"{name} {identifier} {tail}", mentions)
        if name in MODE_COMMANDS and command.mode is None:
            command = replace(command, mode=current.mode)
        return command, current

    def record(self, event, command, result, inherited):
        if not self.config.get("beatmap_context_enabled", True):
            return
        headers = getattr(result, "headers", {})
        name = command.name
        if name == "search" or (name == "bp" and command.last is not None):
            rows = {}
            for item in headers.get("X-Beatmap-Rows", "").split(",")[:20]:
                fields = item.split(":")
                if len(fields) != 4:
                    continue
                index, bid, sid = map(number, fields[:3])
                mode = int(fields[3]) if fields[3] in ("0", "1", "2", "3") else None
                if index and (bid or sid):
                    rows[index] = Map(bid, sid, mode)
            return self.remember(event, rows)
        if name in {"pr", "recent", "bp", "score", "beatmap", "preview", "previewv"} and command.last is None:
            bid = number(headers.get("X-Beatmap-Id")) or command.beatmap_id
            if not bid:
                return
            sid = number(headers.get("X-Beatmapset-Id"))
            mode = headers.get("X-Game-Mode")
            mode = int(mode) if mode in ("0", "1", "2", "3") else command.mode
            if inherited and inherited.bid == bid:
                sid = sid or inherited.sid
                if name != "score" and inherited.mode is not None:
                    mode = inherited.mode
            return self.remember(event, Map(bid, sid, mode))
        elif name == "beatmapset" and not inherited:
            return self.remember(event, Map(None, command.beatmap_id))
        return inherited


class ReceiptClient:
    def __init__(self, client, methods, save):
        self.client, self.methods, self.save = client, methods, save

    def __getattr__(self, name):
        method = getattr(self.client, name)
        if name not in self.methods:
            return method

        async def send(*args, **kwargs):
            receipt = await method(*args, **kwargs)
            self.save(receipt.get("message_id") if isinstance(receipt, dict)
                      else getattr(receipt, "message_id", None))
            return receipt

        return send
