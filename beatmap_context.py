"""Bounded per-conversation map memory. Never retain images or player names."""
from collections import OrderedDict
from dataclasses import dataclass, replace
import re
from time import monotonic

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
        return (event.get_platform_id(), event.get_self_id(), event.unified_msg_origin,
                event.get_sender_id() if event.is_private_chat() else None)

    def keys(self, event):
        scope = self.scope(event)
        yield (*scope, event.get_sender_id()), "personal", 600
        if not event.is_private_chat() and self.config.get("beatmap_context_group", True):
            yield (*scope, None), "group", 180

    def remember(self, event, value):
        now = monotonic()
        for key, kind, default in self.keys(event):
            ttl = int(self.config.get(f"beatmap_context_{kind}_seconds", default))
            self.entries[key] = (now + ttl, value)
            self.entries.move_to_end(key)
        while len(self.entries) > 4096:
            self.entries.popitem(last=False)

    def lookup(self, event):
        for key, _, _ in self.keys(event):
            if key in self.entries:
                expires, value = self.entries[key]
                if expires > monotonic():
                    return value
                del self.entries[key]
        return None

    def parse(self, event, text, mentions):
        match = COMMAND_PATTERN.match(text)
        token = match[1].lower() if match else ""
        name = ALIASES.get(token, token)
        if not self.config.get("beatmap_context_enabled", True) or name not in CONSUMERS:
            return parse_command(text, mentions), None
        tail = text[match.end():].strip()
        if tail and not tail.startswith((":", "-m", "-f", "-p", "-s", "-d", "-l")):
            return parse_command(text, mentions), None
        current = self.lookup(event)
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
            self.remember(event, Map(bid, sid, mode))
        elif name == "beatmapset" and not inherited:
            self.remember(event, Map(None, command.beatmap_id))
