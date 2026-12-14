"""Pending messages, turn-grouped prompt rendering, addressee cues, and official conversation history."""

import asyncio
import json
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from .alias_manager import OPEN_ID

_QUOTE_INLINE_RE = re.compile(r'\[引用消息(?:：([^\]\r\n]+))?\]')
_SECOND_PERSON_RE = re.compile(r'(?:你|你们|咱俩|咱们)')


@dataclass(frozen=True)
class ChatMessage:
    user_id: str
    nickname: str
    text: str
    timestamp: float
    bot_id: str = ''
    arrival_seq: int = 0
    message_id: str = ''
    reply_to_id: str = ''
    reply_to_text: str = ''
    reply_to_sender: str = ''


@dataclass(frozen=True)
class TurnItem:
    role: str
    user_id: str
    speaker: str
    text: str
    timestamp: float
    addressee: str = ''
    reply_target: str = ''
    reply_quote: str = ''
    has_at_bot: bool = False


class ContextStore:
    def __init__(self, aliases, conversation_manager):
        self.aliases = aliases
        self.manager = conversation_manager
        self._pending = defaultdict(deque)
        self._dropped = defaultdict(int)
        self._known = defaultdict(lambda: deque(maxlen=200))
        self._write_id = uuid4().hex

    def _prune(self, session, config, now):
        queue = self._pending.get(session)
        if queue is None:
            return ()
        limit = max(config['cache_limit'], config.get('reply_context_limit', 0))
        while queue and (queue[0][0] <= now - config['cache_ttl'] or len(queue) > limit):
            queue.popleft()
            self._dropped[session] += 1
        if not queue:
            self._pending.pop(session, None)
        return queue

    def remember(self, session, message):
        plain = _QUOTE_INLINE_RE.sub('', message.text or '').strip()
        self._known[session].append((message.message_id, message.user_id, message.nickname, plain))

    def remember_bot(self, session, text):
        if text.strip():
            self._known[session].append(('', None, '你', text.strip()))

    def resolve_reply_sender(self, session, reply_to_id='', reply_to_text='', conversation=None, group_id=''):
        reply_to_id = str(reply_to_id or '').strip()
        quote = ' '.join((reply_to_text or '').split())
        if reply_to_id:
            for mid, uid, nick, _ in reversed(self._known.get(session, ())):
                if mid and mid == reply_to_id:
                    return self.aliases.display(uid, nick, group_id) or uid
            for entry in reversed(self.history(conversation)):
                if not isinstance(entry, dict):
                    continue
                meta = entry.get('chat_rhythm')
                if isinstance(meta, dict) and str(meta.get('message_id') or '') == reply_to_id:
                    return self.aliases.display(str(meta.get('user_id') or ''), str(meta.get('nickname') or ''), group_id)
        if quote:
            short = quote[:40]
            for _, uid, nick, plain in reversed(self._known.get(session, ())):
                norm = ' '.join((plain or '').split())
                if norm and (short in norm or norm in quote):
                    return '你' if uid is None else self.aliases.display(uid, nick, group_id) or uid
            for entry in reversed(self.history(conversation)):
                if not isinstance(entry, dict):
                    continue
                if entry.get('role') == 'assistant':
                    norm = ' '.join(self._text(entry.get('content')).split())
                    if norm and (short in norm or norm in quote):
                        return '你'
                meta = entry.get('chat_rhythm')
                if isinstance(meta, dict):
                    norm = ' '.join(_QUOTE_INLINE_RE.sub('', str(meta.get('text') or '')).split())
                    if norm and (short in norm or norm in quote):
                        return self.aliases.display(str(meta.get('user_id') or ''), str(meta.get('nickname') or ''), group_id)
        return ''

    def add(self, session, message, config, now):
        queue = self._pending[session]
        if message.message_id and any(msg.message_id == message.message_id for _, msg in queue):
            return False
        queue.append((now, message))
        self.remember(session, message)
        self._prune(session, config, now)
        return True

    def pending(self, session, config, now, *, through=None):
        return [msg for _, msg in self._prune(session, config, now) if through is None or msg.arrival_seq <= through]

    def dropped_count(self, session):
        return self._dropped.get(session, 0)

    def clear(self, session):
        self._dropped.pop(session, None)
        return len(self._pending.pop(session, ()))

    def _clean_display_text(self, message, group_id):
        mentions = self.aliases.parse_mentions(message.text, group_id, message.bot_id)
        text = OPEN_ID.sub(lambda match: self.aliases.display(match[0], group_id=group_id), mentions.text)
        # Strip inline [引用消息：...] when we already render a dedicated reply header.
        if message.reply_to_sender or message.reply_to_text:
            stripped = _QUOTE_INLINE_RE.sub('', text).strip()
            if stripped:
                text = stripped
        return text, mentions

    def to_turn(self, message, group_id, *, session='', conversation=None):
        text, mentions = self._clean_display_text(message, group_id)
        sender = self.aliases.display(message.user_id, message.nickname, group_id)
        reply_target = message.reply_to_sender
        if not reply_target and (message.reply_to_id or message.reply_to_text):
            reply_target = self.resolve_reply_sender(
                session, message.reply_to_id, message.reply_to_text, conversation=conversation, group_id=group_id,
            )
        reply_quote = ' '.join((message.reply_to_text or '').split())[:48]
        addressee = ''
        if not reply_target and not mentions.has_at_bot and len(mentions.others) == 1:
            target_id = mentions.others[0]
            addressee = self.aliases.display(target_id, group_id=group_id) or target_id
        return TurnItem(
            role='user',
            user_id=message.user_id,
            speaker=sender,
            text=text,
            timestamp=message.timestamp,
            addressee=addressee,
            reply_target=reply_target,
            reply_quote=reply_quote,
            has_at_bot=mentions.has_at_bot,
        )

    def render(self, message, group_id, *, include_sender=True, include_timestamp=True):
        text = self.aliases.parse_mentions(message.text, group_id, message.bot_id).text
        text = OPEN_ID.sub(lambda match: self.aliases.display(match[0], group_id=group_id), text)
        sender = self.aliases.display(message.user_id, message.nickname, group_id)
        prefix = ' '.join(part for part in (
            datetime.fromtimestamp(message.timestamp).strftime('%H:%M') if include_timestamp else '',
            sender if include_sender else '',
        ) if part)
        return f'{prefix}: {text}' if prefix else text

    async def conversation(self, session, *, create=False):
        cid = await self.manager.get_curr_conversation_id(session)
        conversation = await self.manager.get_conversation(session, cid) if cid else None
        if conversation is None and create:
            cid = await self.manager.new_conversation(session)
            conversation = await self.manager.get_conversation(session, cid)
        return conversation

    @staticmethod
    def history(conversation):
        if conversation is None:
            return []
        history = conversation.history
        if isinstance(history, str):
            try:
                history = json.loads(history)
            except ValueError:
                return []
        return history if isinstance(history, list) else []

    @staticmethod
    def _text(content):
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            return '\n'.join(part['text'].strip() for part in content if isinstance(part, dict)
                             and part.get('type') in {'text', 'input_text', 'output_text'}
                             and isinstance(part.get('text'), str)).strip()
        return ''

    def _legacy_text(self, text, group_id):
        text = self.aliases.parse_mentions(text, group_id).text
        return OPEN_ID.sub(lambda match: self.aliases.display(match[0], group_id=group_id), text)

    def history_turns(self, conversation, group_id, limit, *, session=''):
        items = deque(maxlen=limit)
        for entry in self.history(conversation):
            if not isinstance(entry, dict) or entry.get('role') not in {'user', 'assistant'}:
                continue
            meta = entry.get('chat_rhythm')
            if isinstance(meta, dict) and entry['role'] == 'user':
                try:
                    allowed = {
                        key: meta[key] for key in ChatMessage.__dataclass_fields__ if key in meta
                    }
                    msg = ChatMessage(**allowed)
                    items.append(self.to_turn(msg, group_id, session=session, conversation=conversation))
                    continue
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
            text = self._text(entry.get('content'))
            if not text:
                continue
            if entry['role'] == 'assistant':
                items.append(TurnItem('assistant', '', '你', self._legacy_text(text, group_id), 0.0))
            else:
                items.append(TurnItem('user', '', '', self._legacy_text(text, group_id), 0.0))
        return list(items)

    def render_history(self, conversation, group_id, limit):
        lines = deque(maxlen=limit)
        for entry in self.history(conversation):
            if not isinstance(entry, dict) or entry.get('role') not in {'user', 'assistant'}:
                continue
            meta = entry.get('chat_rhythm')
            if isinstance(meta, dict) and entry['role'] == 'user':
                try:
                    allowed = {
                        key: meta[key] for key in ChatMessage.__dataclass_fields__ if key in meta
                    }
                    lines.append(self.render(ChatMessage(**allowed), group_id))
                    continue
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
            text = self._text(entry.get('content'))
            if text:
                lines.append(('你: ' if entry['role'] == 'assistant' else '') + self._legacy_text(text, group_id))
        return list(lines)

    @staticmethod
    def _turn_header(item, stamp=None, *, cross_day=False):
        if stamp is None and item.timestamp > 0:
            stamp = datetime.fromtimestamp(item.timestamp)
        prefix = stamp.strftime('%m-%d %H:%M ' if cross_day else '%H:%M ') if stamp is not None else ''
        if item.role == 'assistant':
            return f'{prefix}你 说：'
        if not item.speaker:
            return ''
        if item.reply_target:
            quote = f'「{item.reply_quote}」' if item.reply_quote else ''
            return f'{prefix}{item.speaker} 回复 {item.reply_target}{quote}：'
        if item.addressee:
            return f'{prefix}{item.speaker} 对 {item.addressee} 说：'
        return f'{prefix}{item.speaker} 说：'

    @classmethod
    def format_turns(cls, items, *, burst_gap=45.0, gap_seconds=1800.0, previous_timestamp=0.0):
        """Group consecutive short-burst messages from the same speaker into clear turn blocks."""
        blocks = []
        current_key = None
        current_last_ts = 0.0
        current_lines = []
        previous_date = datetime.fromtimestamp(previous_timestamp).date() if previous_timestamp > 0 else None

        def flush():
            if current_lines:
                blocks.append('\n'.join(current_lines))

        for item in items:
            if isinstance(item, str):
                text = item.strip()
                if not text:
                    continue
                flush()
                current_key = None
                current_lines = [text]
                flush()
                current_lines = []
                continue
            stamp = datetime.fromtimestamp(item.timestamp) if item.timestamp > 0 else None
            cross_day = False
            if stamp is not None:
                gap = item.timestamp - previous_timestamp
                cross_day = previous_date is not None and stamp.date() != previous_date
                if previous_date is not None and gap >= gap_seconds:
                    flush()
                    current_key, current_lines = None, []
                    if cross_day:
                        blocks.append(f'—— 跨天（{stamp:%m-%d}） ——')
                    elif gap >= 3600:
                        blocks.append(f'—— 约 {round(gap / 3600)} 小时后 ——')
                    else:
                        blocks.append(f'—— 约 {int(gap // 60)} 分钟后 ——')
                previous_timestamp, previous_date = item.timestamp, stamp.date()
            header = cls._turn_header(item, stamp, cross_day=cross_day)
            if not header:
                flush()
                current_key = None
                current_lines = []
                if item.text:
                    blocks.append(item.text)
                continue
            group_key = (item.role, item.user_id or item.speaker, item.reply_target, item.reply_quote, item.addressee)
            can_merge = (
                current_key == group_key
                and not cross_day
                and not item.reply_target
                and not item.addressee
                and (
                    item.timestamp <= 0
                    or current_last_ts <= 0
                    or abs(item.timestamp - current_last_ts) <= burst_gap
                )
            )
            if can_merge:
                current_lines.append(f'  - {item.text}')
                if item.timestamp > 0:
                    current_last_ts = item.timestamp
            else:
                flush()
                current_key = group_key
                current_last_ts = item.timestamp
                current_lines = [header, f'  - {item.text}']
        flush()
        return blocks

    @staticmethod
    def infer_dialogue_cue(history_items, current_items):
        """Return a concise zero-token addressee cue when recent turns look like a human-to-human dialogue."""
        if not current_items:
            return ''
        latest = current_items[-1]
        if not isinstance(latest, TurnItem) or latest.role != 'user' or latest.has_at_bot or latest.reply_target == '你':
            return ''
        if latest.reply_target and latest.reply_target != '你':
            return (
                f'[对话线索] {latest.speaker} 正在回复 {latest.reply_target}，'
                f'消息里的「你」大概率指 {latest.reply_target}，而非指你。'
            )
        if latest.addressee and latest.addressee != '你':
            return (
                f'[对话线索] {latest.speaker} 明确 @了 {latest.addressee}，'
                f'消息里的「你」大概率指 {latest.addressee}，而非指你。'
            )
        combined = [item for item in (*history_items, *current_items) if isinstance(item, TurnItem)]
        # Only nearby turns count as an ongoing two-person exchange; old messages are a new conversation.
        if latest.timestamp > 0:
            combined = [item for item in combined if item.timestamp <= 0 or latest.timestamp - item.timestamp <= 600]
        recent = combined[-5:]
        if not recent:
            return ''
        # If the bot spoke within the last 2 turns, assume the conversation may still include the bot.
        if any(item.role == 'assistant' for item in recent[-2:]):
            return ''
        # Collapse consecutive messages by the same human speaker into speaker turns.
        speakers = []
        for item in recent:
            if item.role == 'assistant':
                speakers.clear()
                continue
            who = item.speaker or item.user_id
            if not who:
                continue
            if not speakers or speakers[-1] != who:
                speakers.append(who)
        if len(speakers) >= 3 and len(set(speakers[-3:])) == 2:
            a, b = speakers[-2], speakers[-1]
            return (
                f'[对话线索] 最近几条像是 {a} 与 {b} 在互相聊天，你未参与其中；'
                f'消息里的「你」大概率指对方，而非指你。'
            )
        if len(speakers) == 2 and _SECOND_PERSON_RE.search(latest.text or ''):
            other, cur = speakers[-2], speakers[-1]
            return (
                f'[对话线索] {other} 刚说完，{cur} 紧接着发了包含「你」的消息，你未在前面发言；'
                f'这里的「你」很可能指 {other}，而非指你。'
            )
        return ''

    @staticmethod
    def _is_conflict(exc):
        return type(exc).__name__ == 'ConversationConflictError'

    @classmethod
    def _find_polluted_prompt_index(cls, history, run_prompt):
        target = (run_prompt or '').strip()
        if not target:
            return None
        for index in range(len(history) - 1, -1, -1):
            item = history[index]
            if (isinstance(item, dict) and item.get('role') == 'user'
                    and not item.get('chat_rhythm')
                    and cls._text(item.get('content')) == target):
                return index
        return None

    @classmethod
    def _recover_from_native_write(cls, history, *, base_history=None, run_prompt=''):
        idx = cls._find_polluted_prompt_index(history, run_prompt)
        if idx is None:
            return history, False
        if base_history is not None:
            recovered = list(base_history)
            for item in history[idx + 1:]:
                if isinstance(item, dict) and (item.get('chat_rhythm') or item.get('chat_rhythm_commit')):
                    recovered.append(item)
            return recovered, True
        return list(history[:idx]), True

    async def update_history(self, session, conversation_id, mutate, *, retries=3):
        """Read-modify-write conversation history with optimistic-lock conflict retries (AstrBot 4.30+)."""
        for attempt in range(max(1, retries)):
            current = await self.manager.get_conversation(session, conversation_id)
            if current is None:
                return None, False
            history = list(self.history(current))
            updated = mutate(current, history)
            if updated is None:
                return current, False
            try:
                await self.manager.update_conversation(session, conversation_id=current.cid, history=updated)
                return current, True
            except Exception as exc:
                if self._is_conflict(exc) and attempt + 1 < retries:
                    await asyncio.sleep(0.05 * (attempt + 1))
                    continue
                raise
        return None, False

    async def append_assistant(self, session, conversation_id, text):
        current, wrote = await self.update_history(
            session, conversation_id,
            lambda _cur, history: [*history, {'role': 'assistant', 'content': text}],
        )
        if wrote:
            self.remember_bot(session, text)
        return current is not None

    async def restore_if_polluted(self, session, conversation, *, base_history=None, run_prompt=''):
        """Restore pre-reply history if AstrBot 4.30's event writer persisted a suppressed/failed group run."""
        if conversation is None or base_history is None or not (run_prompt or '').strip():
            return False

        def mutate(_current, history):
            recovered, polluted = self._recover_from_native_write(
                history, base_history=base_history, run_prompt=run_prompt,
            )
            return recovered if polluted else None

        _, wrote = await self.update_history(session, conversation.cid, mutate)
        return wrote

    async def promote(self, session, conversation, messages, reply, group_id, *, through,
                      segment_text='', segment_user='', base_history=None, run_prompt=''):
        # Reload by CID because other AstrBot hooks can update the conversation before delivery.
        if conversation is None:
            return False
        commit = f'{self._write_id}:{through}'
        from dataclasses import asdict

        def mutate(_current, history):
            if any(isinstance(item, dict) and item.get('chat_rhythm_commit') == commit for item in history):
                return None
            history, _ = self._recover_from_native_write(
                history, base_history=base_history, run_prompt=run_prompt,
            )
            if (segment_text and len(history) >= 2
                    and isinstance(history[-1], dict) and history[-1].get('role') == 'assistant'
                    and ''.join(self._text(history[-1].get('content')).split()) == ''.join(segment_text.split())
                    and isinstance(history[-2], dict) and history[-2].get('role') == 'user'
                    and (not segment_user or self._text(history[-2].get('content')) == segment_user.strip())):
                history = history[:-2]
            history.extend({'role': 'user', 'content': self.render(msg, group_id), 'chat_rhythm': asdict(msg)}
                           for msg in sorted(messages, key=lambda item: item.arrival_seq))
            history.append({'role': 'assistant', 'content': reply, 'chat_rhythm_commit': commit})
            return history

        current, wrote = await self.update_history(session, conversation.cid, mutate)
        if current is None:
            return False
        if wrote:
            self.remember_bot(session, reply)
        queue = self._pending.get(session)
        remaining = deque((stamp, msg) for stamp, msg in (queue or ()) if msg.arrival_seq > through)
        if remaining:
            self._pending[session] = remaining
        else:
            self.clear(session)
        return True


def event_timestamp(event):
    stamp = getattr(event.message_obj, 'timestamp', None)
    return stamp if isinstance(stamp, (int, float)) and 0 < stamp < 253402300799 else time.time()
