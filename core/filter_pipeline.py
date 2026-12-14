"""Deterministic group message gates, before any model call."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from .alias_manager import Mentions

MEDIA_MARKER = re.compile(r'\[(?:表情(?:包)?|图片|Image|Face|Emoji|Sticker|动画表情)\]', re.I)
REFUSAL_BOUNDARY = re.compile(r'[\s，。！？、,.!?~～…:：]+')


def is_command(text, config):
    if not config['command_filter']:
        return False
    text = text.strip().casefold()
    if not text:
        return False
    return any(text.startswith(prefix.casefold()) for prefix in config['command_prefixes']) or any(
        text == command.casefold() or text.split(maxsplit=1)[0] == command.casefold()
        for command in config['command_words']
    )


def media_only(text, components):
    names = {type(part).__name__ for part in components}
    marked = MEDIA_MARKER.search(text) is not None
    residual = MEDIA_MARKER.sub('', text)
    return bool((marked or names.intersection({'Image', 'Face', 'Emoji', 'Sticker'}))
                and not residual.strip() and not names.intersection({'Record', 'Video', 'File'}))


def _field(value, key, default=None):
    return value.get(key, default) if isinstance(value, Mapping) else getattr(value, key, default)


def is_qq_emoji(raw_text, components, platform):
    if 'qq' not in (platform or '').lower():
        return False
    if '[表情]' in (raw_text or ''):
        return True
    for part in components:
        kind = type(part).__name__
        if kind in {'Face', 'Emoji', 'Sticker'}:
            return True
        if kind == 'Image':
            if any(str(_field(part, key)) == '1' for key in ('sub_type', 'subType')):
                return True
            summary = str(_field(part, 'summary') or '').lower()
            if any(marker in summary for marker in ('表情', 'emoji', 'sticker')):
                return True
    return False


@dataclass(frozen=True)
class PokeInfo:
    sender_id: str
    target_id: str
    is_bot: bool
    sender_name: str = ''


def parse_poke(event_or_raw, components, bot_id):
    event = event_or_raw if hasattr(event_or_raw, 'get_sender_id') else None
    message = _field(event_or_raw, 'message_obj', event_or_raw)
    raw = _field(message, 'raw_message', message)
    notice = _field(raw, 'post_type') == 'notice' and _field(raw, 'sub_type') == 'poke'
    component = next((part for part in components if type(part).__name__ == 'Poke'), None)
    if not notice and component is None:
        return None
    target_id = _field(raw, 'target_id') if notice else None
    if not target_id and component is not None:
        target = getattr(component, 'target_id', None)
        target_id = (target() if callable(target) else target) or component_target_id(component)
    sender_id = _field(raw, 'user_id') or (event.get_sender_id() if event is not None else '')
    bot_id = str(bot_id or _field(raw, 'self_id') or '')
    sender_id, target_id = str(sender_id or ''), str(target_id or '')
    nickname = event.get_sender_name() if event is not None else _field(raw, 'nickname', '')
    return PokeInfo(sender_id, target_id, bool(bot_id and target_id == bot_id), str(nickname or ''))


def component_target_id(component):
    return next((value for value in (getattr(component, 'id', None), getattr(component, 'qq', None))
                 if value and str(value) != '0'), '')


def format_poke_event(poke_info, aliases, group_id):
    sender_id = poke_info.sender_id
    nickname = poke_info.sender_name if poke_info.sender_name != sender_id else ''
    sender = aliases.display(sender_id, nickname or None, group_id) or sender_id or '未知用户'
    if poke_info.is_bot:
        return f'[戳一戳事件] {sender} 戳了你'
    target_id = poke_info.target_id
    target = aliases.display(target_id, group_id=group_id) or target_id or '未知用户'
    return f'[戳一戳事件] {sender} 戳了 {target}'


@dataclass(frozen=True)
class FilterResult:
    reason: str
    mentions: Mentions
    cache: bool = True
    eligible: bool = False
    strong: bool = False
    multiplier: float = 1.0
    media: bool = False
    refuses: bool = False
    placeholder: str = ''


class FilterPipeline:
    def __init__(self, aliases):
        self.aliases = aliases

    def inspect(self, config, *, group_id, user_id, bot_id, text, components=(), command=False, addressed=False,
                raw_text=None, platform='', poke=None, reply_to_bot=False, reply_to_other=False):
        general, filters = config['general'], config['filters']
        match_text = text if raw_text is None else raw_text
        mentions = self.aliases.parse_mentions(text, group_id, bot_id, components)
        if not general['enabled']:
            return FilterResult('disabled', mentions, cache=False)
        if general['group_allowlist'] and group_id not in general['group_allowlist']:
            return FilterResult('group_not_allowed', mentions, cache=False)
        if user_id in filters['user_blacklist'] or (bot_id and user_id == bot_id):
            return FilterResult('user_blocked', mentions, cache=False)
        if command or is_command(match_text, filters):
            return FilterResult('command', mentions, cache=False)
        if poke is None and not mentions.text.strip() and not any(type(part).__name__ != 'Plain' for part in components):
            return FilterResult('empty', mentions, cache=False)
        if poke is not None:
            mode = filters['poke_mode']
            if mode == 'ignore' or (mode == 'bot_only' and not poke.is_bot):
                return FilterResult('poke_ignored', mentions, cache=False)
        if any(word in match_text for word in filters['blacklist_words']):
            placeholder = '[发了个表情]' if '[表情]' in match_text else '[略过了一条消息]'
            return FilterResult('blacklist_word', mentions, placeholder=placeholder)
        if poke is not None:
            mentions = Mentions(format_poke_event(poke, self.aliases, group_id))
            return FilterResult('eligible', mentions, eligible=True,
                                strong=poke.is_bot and filters['poke_bot_skip_probability'])
        if mentions.has_at_all and filters.get('ignore_at_all', False) and not mentions.has_at_bot:
            return FilterResult('at_all', mentions)
        plain = re.sub(r'@你\s*', '', mentions.text.casefold()).strip()
        # Single-character refusals only match standalone tokens or the entire utterance.
        if (not reply_to_other and (mentions.has_at_bot or not mentions.has_at_others)
                and any((word.casefold() in REFUSAL_BOUNDARY.split(plain) if len(word) == 1 else word.casefold() in plain)
                        for word in filters['refusal_words'])):
            return FilterResult('explicit_refusal', mentions, refuses=True)
        strong = reply_to_bot or mentions.has_at_bot or addressed or any(word in match_text for word in filters['trigger_words'])
        if mentions.has_at_all and filters['at_all_policy'] == 'force':
            strong = True
        emoji = is_qq_emoji(match_text, components, platform)
        multiplier = 1.0
        if emoji and filters['emoji_filter_enabled'] and not strong:
            decay = filters['emoji_probability_decay']
            if decay >= 1.0:
                return FilterResult('emoji_blocked', mentions, media=True, placeholder='[发了个表情]')
            if decay > 0.0:
                multiplier *= max(0.0, 1.0 - decay)
        if not strong:
            if reply_to_other:
                directed = filters['directed_dialogue_multiplier']
                if directed <= 0:
                    return FilterResult('directed_dialogue', mentions)
                multiplier *= directed
            for flag, policy, factor, reason in (
                (mentions.has_at_others, filters['at_others_policy'], filters['at_others_multiplier'], 'at_others'),
                (mentions.has_at_all, filters['at_all_policy'], filters['at_others_multiplier'], 'at_all'),
            ):
                if flag and policy == 'ignore':
                    return FilterResult(reason, mentions)
                if flag and policy == 'downweight':
                    multiplier *= min(1.0, factor)
        media = emoji or media_only(text, components)
        if media and not emoji and not strong:
            if filters['media_policy'] == 'ignore':
                return FilterResult('media_only', mentions, media=True)
            if filters['media_policy'] == 'downweight':
                multiplier *= min(1.0, filters['media_multiplier'])
        return FilterResult('eligible', mentions, eligible=True, strong=strong, multiplier=multiplier, media=media)
