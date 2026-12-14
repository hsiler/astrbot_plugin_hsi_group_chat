"""Opt-in private chat batching with debounce, quote resolution, and platform isolation."""

import re
from dataclasses import dataclass
from datetime import datetime

from .concurrency import SmartMerger
from .filter_pipeline import is_command, is_qq_emoji, media_only
from .post_processor import track_emotion
from .proactive import is_in_active_window, parse_clock_minutes
from .reply_bridge import ReplyBridge

_ESCAPE_RE = re.compile(r'\\([nrt\\])')
_ESCAPE_MAP = {'n': '\n', 'r': '\r', 't': '\t', '\\': '\\'}
_QUOTE_INLINE_RE = re.compile(r'\[引用消息(?:：([^\]\r\n]+))?\]')
_CONTINUATION = ('...', '……', '，', ',', '、', '但是', '不过', '而且', '然后', '还有',
                 '等下', '等等', '先说', '对了', '就是', '其实', '因为', '所以')
_TERMINAL = tuple('。！？!?~～')
_OTHER_MEDIA = re.compile(r'\[(?:语音|视频|文件|Record|Video|File)\]', re.I)
_EMOJI_MARKER = re.compile(r'\[(?:表情(?:包)?|动画表情|Face|Emoji|Sticker)\]', re.I)
_TIME_PERIODS = ((5, '深夜'), (8, '清晨'), (11, '上午'), (14, '午间'),
                 (18, '下午'), (20, '傍晚'), (24, '晚间'))
_TIRED_WORDS = ('累死', '好累', '太累', '好困', '困死', '犯困', '加班', '头疼', '撑不住', '疲惫', '没睡好')
_BORED_WORDS = ('无聊', '摸鱼', '发呆', '闲着', '没事干', '好闲', '长草')


def decode_separator(value):
    if not isinstance(value, str):
        return '\n'
    return _ESCAPE_RE.sub(lambda match: _ESCAPE_MAP[match[1]], value)


def is_pure_qq_emoji(text, components, platform):
    platform = 'qq' if platform == 'aiocqhttp' else platform
    return ('qq' in platform and media_only(text, components)
            and (is_qq_emoji(text, components, platform) or bool(_EMOJI_MARKER.search(text))))


def compute_debounce_wait(text, components, config, *, has_reply=False):
    wait = float(config['aggregate_wait'])
    max_wait = max(wait, float(config.get('aggregate_max_wait') or max(wait, min(wait * 2.5, 6.0))))
    if wait <= 0 or not config.get('smart_debounce', True):
        return wait, max_wait
    text = (text or '').strip()
    other_media = any(type(part).__name__ in {'Record', 'Video', 'File'} for part in components)
    if is_pure_qq_emoji(text, components, 'qq'):
        return wait, max_wait
    if (other_media and not _OTHER_MEDIA.sub('', text).strip()) or media_only(text, components):
        return min(max_wait, round(wait * 1.6, 3)), max_wait
    finished = text.endswith(_TERMINAL)
    if text.endswith(_CONTINUATION) or (0 < len(text) <= 4 and not finished):
        return min(max_wait, round(wait * 1.5, 3)), max_wait
    if (len(text) >= 8 and finished) or (has_reply and len(text) >= 4):
        return min(wait, round(wait * 0.65, 3)), max_wait
    return wait, max_wait


def is_in_quiet_hours(dt, config):
    return bool(config.get('quiet_enabled', True) and is_in_active_window(
        dt, parse_clock_minutes(config.get('quiet_start_time', '01:00'), 1),
        parse_clock_minutes(config.get('quiet_end_time', '08:30'), 8),
    ))


def build_time_cue(now_ts, last_ts, config):
    if not config.get('time_gap_enabled', True) or last_ts <= 0 or now_ts <= last_ts:
        return ''
    now_dt, last_dt = datetime.fromtimestamp(now_ts), datetime.fromtimestamp(last_ts)
    gap = now_ts - last_ts
    days = (now_dt.date() - last_dt.date()).days
    if not days and gap < config.get('time_gap_minutes', 30.0) * 60:
        return ''
    weekday = '一二三四五六日'[now_dt.weekday()]
    period = next(label for end_hour, label in _TIME_PERIODS if now_dt.hour < end_hour)
    if days and gap >= 86400:
        span = f'{days} 天'
    elif days or gap >= 3600:
        span = f'{max(1, round(gap / 3600))} 小时'
    else:
        span = f'{int(gap // 60)} 分钟'
    cross_day = '跨天首次对话，' if days else ''
    return f'[当前时间：周{weekday} {period} {now_dt:%H:%M} · {cross_day}距上次私聊约 {span}]'


def track_private_emotion(text, config):
    emotion = track_emotion(text, config)
    if emotion != '平静' or not config['emotion_enabled']:
        return emotion
    # Reuse the scorer with private-only word lists so clause and negation rules stay identical.
    fallback = track_emotion(text, {
        **config,
        'emotion_happy_words': _TIRED_WORDS,
        'emotion_sad_words': _BORED_WORDS,
        'emotion_angry_words': (),
    })
    return {'开心': '疲惫', '难过': '无聊'}.get(fallback, fallback)


def build_quiet_cue(now_dt, config):
    if is_in_quiet_hours(now_dt, config):
        cue = str(config.get('quiet_cue') or '').strip()
        if cue:
            return f'[深夜作息：{cue}]'
    return ''


@dataclass(frozen=True)
class PrivateBatch:
    prompt: str
    components: tuple
    raw: str
    messages: tuple = ()


class PrivateChat:
    def __init__(self, store):
        self.store = store
        self.merger = SmartMerger()

    @staticmethod
    def permits(config, user_id, text, *, command=False, platform=''):
        if not config['enabled']:
            return False
        excluded = {item.strip().lower() for item in config.get('excluded_platforms', ()) if isinstance(item, str) and item.strip()}
        if platform and platform.strip().lower() in excluded:
            return False
        allowlist = config['allowlist']
        return (
            user_id not in config['blacklist']
            and (user_id in allowlist or not (allowlist or config['allowlist_only']))
            and not command and not is_command(text, config)
        )

    def _render_message(self, session, message, config, *, conversation=None):
        text = self.store.aliases.parse_mentions(message.text, '', message.bot_id).text
        quote_prefix = ''
        if message.reply_to_id or message.reply_to_text or message.reply_to_sender:
            target = message.reply_to_sender or self.store.resolve_reply_sender(
                session, message.reply_to_id, message.reply_to_text, conversation=conversation,
            )
            quote = ' '.join((message.reply_to_text or '').split())[:48]
            stripped = _QUOTE_INLINE_RE.sub('', text).strip()
            if stripped:
                text = stripped
            if target and quote:
                quote_prefix = f'[回复 {target}「{quote}」] '
            elif target:
                quote_prefix = f'[回复 {target}] '
            elif quote:
                quote_prefix = f'[引用「{quote}」] '
        sender = self.store.aliases.display(message.user_id, message.nickname, '')
        stamp = datetime.fromtimestamp(message.timestamp).strftime('%H:%M') if config['include_timestamp'] and message.timestamp > 0 else ''
        prefix = ' '.join(part for part in (stamp, sender if config['include_sender'] else '') if part)
        body = f'{quote_prefix}{text}'.strip()
        return f'{prefix}: {body}' if prefix else body

    async def collect(self, session, message, components, config, *, raw=None, strong=False, conversation=None):
        if not config['enabled']:
            return None
        components = tuple(components)
        if raw is None:
            raw = ''.join(part.text for part in components if type(part).__name__ == 'Plain')
        clean_raw = raw.strip() or message.text
        has_reply = bool(message.reply_to_id or message.reply_to_text or message.reply_to_sender
                         or any(type(part).__name__ == 'Reply' for part in components))
        wait, max_wait = compute_debounce_wait(_QUOTE_INLINE_RE.sub('', clean_raw), components, config, has_reply=has_reply)
        arrival = self.merger.arrival((message, components, clean_raw))
        batch = await self.merger.offer(
            session, arrival, wait=wait, limit=config['aggregate_max'],
            strong=strong or not config['aggregate_enabled'],
            sender_id=message.user_id, max_wait=max_wait,
        )
        if not batch:
            return None
        items = [item.value for item in batch]
        rendered = [self._render_message(session, msg, config, conversation=conversation) for msg, _, _ in items]
        sep = decode_separator(config['separator'])
        raw_texts = [text for _, _, text in items if text]
        return PrivateBatch(
            prompt=sep.join(rendered),
            components=tuple(part for _, chain, _ in items for part in chain),
            raw='\n'.join(raw_texts) if len(raw_texts) > 1 else (raw_texts[-1] if raw_texts else ''),
            messages=tuple(msg for msg, _, _ in items),
        )

    @staticmethod
    def request(event, batch, *, conversation=None):
        return ReplyBridge.request(event, batch.raw, conversation=conversation, components=batch.components,
                                   private_prompt=batch.prompt)
