"""AstrBot lifecycle and event orchestration for Hsi 群聊增强."""

import asyncio
import importlib
import json
import os
import random
import sys
import time
from collections import defaultdict, deque
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from types import SimpleNamespace

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .core.alias_manager import AliasManager, MENTION
from .core.concurrency import SmartMerger
from .core.config import Config
from .core.context_store import ChatMessage, ContextStore, TurnItem, event_timestamp
from .core.decision_ai import DecisionAI, build_decision_prompt
from .core.filter_pipeline import FilterPipeline, format_poke_event, is_command, is_qq_emoji, media_only, parse_poke
from .core.post_processor import PostProcessor, track_emotion
from .core.private_chat import PrivateChat, build_quiet_cue, build_time_cue, is_in_quiet_hours, track_private_emotion
from .core.probability_engine import ProbabilityEngine, RhythmState, clamp, has_question, matching_interest_words
from .core.proactive import (
    ProactiveEngine, build_private_proactive_prompt, build_private_thought_prompt, build_proactive_prompt,
    build_scout_prompt, clean_proactive_text, compute_private_trigger_probability, is_proactive_skip,
    parse_private_scout_items, parse_private_thought, parse_scout_items, pick_private_opener, pick_topic_hint,
    schedule_next_private_ts,
)
from .core.reply_bridge import ReplyBridge, build_group_prompt
from .core.segmenter import calculate_delay, segment_text
from .core.topic_feeds import TopicFeedFetcher, format_feed_items
from .core.voice_engine import (
    VOICE_MODE_CUE, VOICE_MODEL_TRIGGER_CUE, VoiceDecision, VoiceEngine, clean_voice_text, extract_voice_tag,
)
from .page_api import register_pages

PLUGIN_NAME = 'astrbot_plugin_hsi_group_chat'
COMMAND = f'{PLUGIN_NAME}:command'
GROUP_RUN = f'{PLUGIN_NAME}:group_run'
PRIVATE_RUN = f'{PLUGIN_NAME}:private_run'
PRIVATE_PROMPT = f'{PLUGIN_NAME}:private_prompt'
VOICE_DECISION = f'{PLUGIN_NAME}:voice_decision'
VOICE_TAG_SEEN = f'{PLUGIN_NAME}:voice_tag_seen'


def message_content(event, components):
    text = (event.get_message_str() or '').strip()
    plain = ''.join(part.text for part in components if type(part).__name__ == 'Plain')
    if plain.strip() == text and not MENTION.search(text):
        parts = []
        for part in components:
            kind = type(part).__name__
            if kind == 'Plain':
                parts.append(part.text)
            elif kind == 'At':
                parts.append(f' [At:{part.qq}] ')
            elif kind == 'AtAll':
                parts.append(' [AtAll] ')
            elif kind in {'Image', 'Face', 'Sticker', 'Record', 'Video', 'File'}:
                label = {'Image': '图片', 'Face': '表情', 'Sticker': '表情包', 'Record': '语音',
                         'Video': '视频', 'File': '文件'}[kind]
                parts.append(f' [{label}] ')
        text = ''.join(parts).strip()
    elif components and not MENTION.search(text):
        mentions = [f'[At:{part.qq}]' if type(part).__name__ == 'At' else '[AtAll]' for part in components
                    if type(part).__name__ in {'At', 'AtAll'}]
        text = ' '.join((*mentions, text)).strip()
    for part in components:
        if type(part).__name__ == 'Reply':
            quoted = ' '.join((getattr(part, 'message_str', '') or '').split())[:180]
            text = f'{text} [引用消息{("：" + quoted) if quoted else ""}]'.strip()
    return text


@dataclass
class GroupRuntime:
    group_id: str
    platform: str
    platform_id: str
    last_seen: float = 0.0
    paused: bool = False
    revision: int = 0
    cache_revision: int = 0
    rhythm: RhythmState = field(default_factory=RhythmState)
    recent: deque = field(default_factory=lambda: deque(maxlen=50))
    emotion: str = '平静'
    emotion_updated: float = 0.0
    probability: dict | None = None
    active: asyncio.Event | None = None
    active_user_id: str = ''
    queued_seq: int | None = None


@dataclass
class GroupRun:
    runtime: GroupRuntime
    revision: int
    cache_revision: int
    conversation: object
    current: tuple
    pending: tuple
    prompt: str
    config: dict
    trace: object
    emotion: str
    note: str
    closing: bool
    completed: bool = False
    decorated: bool = False
    committed: bool = False
    send_before: bool = False
    segmented: bool = False
    voice_sent: bool = False
    text: str = ''
    non_text: tuple = ()
    base_history: list = field(default_factory=list)


@dataclass
class PrivateRuntime:
    session: str
    user_id: str
    nickname: str
    platform: str
    last_seen: float = 0.0
    last_bot_ts: float = 0.0
    paused: bool = False
    emotion: str = '平静'
    emotion_updated: float = 0.0
    last_react_ts: float = 0.0
    revision: int = 0


@dataclass
class PrivateRun:
    session: str
    user_id: str
    config: dict
    prompt: str
    emotion: str
    note: str
    completed: bool = False
    decorated: bool = False
    segmented: bool = False
    voice_sent: bool = False
    text: str = ''
    non_text: tuple = ()
    time_cue: str = ''
    quiet_cue: str = ''
    conversation: object = None
    raw_text: str = ''
    committed_segment_fix: bool = False
    full_reply: str = ''
    segment_tail: str = ''
    previous_assistant: tuple = ()


class ChatRhythmPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig, *, data_dir=None):
        super().__init__(context)
        self.config = Config(config)
        data_dir_path = data_dir if data_dir is not None else StarTools.get_data_dir(PLUGIN_NAME)
        self.aliases = AliasManager(data_dir_path)
        self.store = ContextStore(self.aliases, context.conversation_manager)
        self.filters = FilterPipeline(self.aliases)
        self.probability = ProbabilityEngine()
        self.merger = SmartMerger()
        self.decision = DecisionAI(context)
        self.post = PostProcessor()
        self.private = PrivateChat(self.store)
        self.proactive = ProactiveEngine(data_dir_path)
        self.voice = VoiceEngine(data_dir_path)
        self.feeds = TopicFeedFetcher()
        self._scout_cache = None
        self._private_scout_cache = None
        self._proactive_task = None
        self._proactive_inflight = set()
        self.groups = {}
        self._group_recent_turns = defaultdict(lambda: deque(maxlen=30))
        self._private_active = {}
        self._private_runtimes = {}
        self._private_traces = deque(maxlen=50)
        self._closed = False
        self._qqofficial_orig_fallback = None

    def _install_qqofficial_voice_dedupe_guard(self):
        try:
            from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import QQOfficialMessageEvent
        except Exception:
            return
        current = getattr(QQOfficialMessageEvent, '_send_with_markdown_fallback', None)
        if current is None or getattr(current, '_cr_dedupe_guarded', False):
            return
        self._qqofficial_orig_fallback = current

        async def _guarded_send_with_markdown_fallback(send_func, payload, plain_text, stream=None):
            async def _dedupe_safe_send(retry_payload):
                try:
                    return await send_func(retry_payload)
                except Exception as exc:
                    msg = str(exc)
                    if '40054005' in msg or '消息被去重' in msg:
                        logger.info('[ChatRhythm 语音防重] 检测到 QQOfficial 消息去重(40054005)，判定首包已送达并终止重复投递')
                        return None
                    raise

            return await current(_dedupe_safe_send, payload, plain_text, stream=stream)

        _guarded_send_with_markdown_fallback._cr_dedupe_guarded = True
        QQOfficialMessageEvent._send_with_markdown_fallback = staticmethod(_guarded_send_with_markdown_fallback)

    def _restore_qqofficial_voice_dedupe_guard(self):
        orig, self._qqofficial_orig_fallback = self._qqofficial_orig_fallback, None
        if orig is None:
            return
        try:
            from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import QQOfficialMessageEvent
        except Exception:
            return
        QQOfficialMessageEvent._send_with_markdown_fallback = staticmethod(orig)

    async def initialize(self):
        register_pages(self)
        self._install_qqofficial_voice_dedupe_guard()
        self._proactive_task = asyncio.create_task(self._proactive_loop())

    async def terminate(self):
        self._closed = True
        self._restore_qqofficial_voice_dedupe_guard()
        task, self._proactive_task = self._proactive_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.merger.close()
        self.private.merger.close()
        for done in tuple(self._private_active.values()):
            done.set()
        self._private_active.clear()
        await self.voice.close()

    def _record_human_activity(self, session, **details):
        try:
            self.proactive.store.mark_human_activity(session, **details)
        except OSError:
            logger.warning('[ChatRhythm 主动聊天] 保存真人活动失败', exc_info=True)

    def _remember_group_turn(self, session, group_id, turn_item):
        if group_id and not self.proactive.store.sessions.get(session, {}).get('is_private'):
            self._group_recent_turns[session].append((turn_item.timestamp, group_id, turn_item))

    async def _collect_group_context_for_user(self, user_id, *, limit=10, max_age_seconds=10800.0):
        if not user_id or limit <= 0:
            return [], 0.0, []
        cutoff = time.time() - max_age_seconds
        persisted = self.proactive.store.sessions
        best_turns, latest_ts = [], 0.0
        sessions = dict.fromkeys((*self._group_recent_turns, *persisted))
        for session in sessions:
            state = persisted.get(session, {})
            if state.get('is_private'):
                continue
            if recent := self._group_recent_turns.get(session):
                turns = [turn for _, _, turn in recent]
                legacy_ts = 0.0
            elif group_id := state.get('group_id'):
                legacy_ts = state.get('last_human_ts', 0.0)
                try:
                    conversation = await self.store.conversation(session)
                    turns = self.store.history_turns(conversation, group_id, max(limit, 15), session=session)
                except Exception:
                    logger.debug('[ChatRhythm 私聊] 读取群聊背景失败：%s', session, exc_info=True)
                    continue
            else:
                continue
            user_ts = max((turn.timestamp or legacy_ts for turn in turns
                           if turn.role == 'user' and turn.user_id == user_id), default=0.0)
            if user_ts >= cutoff and user_ts > latest_ts:
                latest_ts = user_ts
                best_turns = turns[-limit:]
        user_texts = [turn.text for turn in best_turns if turn.role == 'user' and turn.user_id == user_id and turn.text]
        return self.store.format_turns(best_turns), latest_ts, user_texts

    def _record_private_bot_activity(self, session, *, now=None):
        now = time.time() if now is None else now
        if (runtime := self._private_runtimes.get(session)) is not None:
            runtime.last_bot_ts = max(runtime.last_bot_ts, now)
        try:
            self.proactive.store.mark_bot_activity(session, now=now)
        except OSError:
            logger.warning('[ChatRhythm 私聊] 保存回复时间失败', exc_info=True)

    def ensure_group_runtime(self, session, state):
        runtime = self.groups.get(session)
        if runtime is None:
            platform_id, _, suffix = session.partition(':')
            _, _, session_group_id = suffix.partition(':')
            runtime = GroupRuntime(
                state.get('group_id') or session_group_id, state.get('platform') or platform_id, platform_id,
                last_seen=state.get('last_human_ts', 0.0),
            )
            self.groups[session] = runtime
        return runtime

    @staticmethod
    def _restore_private_runtime(session, state):
        return PrivateRuntime(session, state.get('user_id', ''), state.get('target_name', ''), state.get('platform', ''),
                              last_seen=state.get('last_human_ts', 0.0), last_bot_ts=state.get('last_bot_ts', 0.0))

    def _record_private_trace(self, session, user_id, display_name, platform, preview, *, batch_size=1,
                              outcome='', detail='', emotion='平静', quiet=False):
        self._private_traces.append({
            'timestamp': time.time(), 'session': session, 'user_id': user_id, 'display_name': display_name,
            'platform': platform, 'preview': preview.replace('\n', ' / ')[:40], 'batch_size': batch_size,
            'outcome': outcome, 'detail': detail, 'emotion': emotion, 'quiet': quiet,
        })

    def private_snapshot(self):
        config = self.config.data
        settings = config['private_chat']
        now = time.time()
        monotonic_now = time.monotonic()
        dt = datetime.fromtimestamp(now)
        today = dt.date().isoformat()
        store = self.proactive.store
        persisted = {session: state for session, state in store.sessions.items() if state.get('is_private')}
        sessions = {}
        for session in dict.fromkeys((*self._private_runtimes, *persisted)):
            state = persisted.get(session, {})
            runtime = self._private_runtimes.get(session) or self._restore_private_runtime(session, state)
            next_ts = float(state.get('next_proactive_ts', 0.0) or 0.0)
            if (settings.get('proactive_enabled') and state.get('user_id') in settings.get('proactive_users', ())
                    and next_ts <= 0):
                next_ts = schedule_next_private_ts(settings, state, now=now, reason='init')
                store.set_next_proactive_ts(session, next_ts)
            status = dict(state, **asdict(runtime), next_proactive_ts=next_ts)
            status.pop('revision')
            status.update(is_private=True, last_bot_ts=max(runtime.last_bot_ts, state.get('last_bot_ts', 0.0)),
                          last_human_ts=max(runtime.last_seen, state.get('last_human_ts', 0.0)),
                          display_name=state.get('target_name') or self.aliases.display(runtime.user_id, runtime.nickname),
                          alias=(self.aliases.find(runtime.user_id) or {}).get('alias', ''),
                          note=self.aliases.note(runtime.user_id), in_flight=session in self._private_active,
                          emotion=(runtime.emotion if config['style']['emotion_enabled']
                                   and monotonic_now - runtime.emotion_updated < 180 else '平静'),
                          daily_date=today, daily_count=store.daily_sent_count(session, today))
            _, status['busy'] = self._proactive_runtime_flags(session)
            status['eligible'], status['reason'] = self._proactive_eligibility(session, config, now=now)
            status['proactive_eligible'], status['proactive_reason'] = status['eligible'], status['reason']
            sessions[session] = status
        return {'sessions': sessions, 'traces': [trace.copy() for trace in reversed(self._private_traces)],
                'proactive_records': [record.copy() for record in reversed(store.records) if record.get('is_private')],
                'today_proactive_total': sum(state['daily_count'] for state in sessions.values()),
                'in_quiet_hours': is_in_quiet_hours(dt, settings)}

    def private_action(self, session, action):
        if action not in {'pause', 'resume', 'reset'}:
            raise ValueError('未知私聊操作')
        runtime = self._private_runtimes.get(session)
        if runtime is None:
            state = self.proactive.store.sessions.get(session, {})
            if not state.get('is_private'):
                raise LookupError('未发现该私聊会话')
            runtime = self._private_runtimes[session] = self._restore_private_runtime(session, state)
        runtime.paused = action == 'pause'
        if action in {'pause', 'reset'}:
            runtime.revision += 1
            self.private.merger.flush(session)
        if action == 'reset':
            # Only clear transient private-chat state; preserve official history and proactive limits.
            runtime.emotion = '平静'
            runtime.emotion_updated = runtime.last_react_ts = 0.0
        return {session: self.private_snapshot()['sessions'][session]}

    async def _resolve_persona_prompt(self, session, conversation=None, *, persona_id='', platform=''):
        def extract(persona):
            if isinstance(persona, dict):
                name = str(persona.get('name') or persona.get('persona_id') or '').strip()
                text = (persona.get('prompt') or persona.get('system_prompt') or '').strip()
                return name, text
            name = str(getattr(persona, 'name', '') or getattr(persona, 'persona_id', '') or '').strip()
            text = (getattr(persona, 'system_prompt', '') or getattr(persona, 'prompt', '') or '').strip()
            return name, text

        async def lookup(manager, pid):
            pid = str(pid or '').strip()
            if not pid or pid == '[%None]':
                return '', ''
            get_v3 = getattr(manager, 'get_persona_v3_by_id', None)
            if get_v3 is not None:
                name, text = extract(get_v3(pid))
                if text:
                    return name or pid, text
            get_persona = getattr(manager, 'get_persona', None)
            if get_persona is not None:
                try:
                    name, text = extract(await get_persona(pid))
                    if text:
                        return name or pid, text
                except (ValueError, LookupError):
                    pass
            return '', ''

        try:
            manager = getattr(self.context, 'persona_manager', None) or getattr(self.context, 'persona_mgr', None)
            if manager is None:
                return '', ''
            if persona_id:
                name, text = await lookup(manager, persona_id)
                if text:
                    return name, text
            conv_pid = getattr(conversation, 'persona_id', None)
            resolve_selected = getattr(manager, 'resolve_selected_persona', None)
            if callable(resolve_selected):
                try:
                    selected_id, selected_obj, _, _ = await resolve_selected(
                        umo=session, conversation_persona_id=conv_pid, platform_name=platform or '',
                    )
                    name, text = extract(selected_obj)
                    if text:
                        return name or str(selected_id or ''), text
                except Exception:
                    pass
            if conv_pid:
                name, text = await lookup(manager, conv_pid)
                if text:
                    return name, text
            get_default = getattr(manager, 'get_default_persona_v3', None)
            if get_default is not None:
                name, text = extract(await get_default(umo=session))
                if text:
                    return name or '默认人格', text
            name, text = extract(getattr(manager, 'selected_default_persona', None))
            return (name or '默认人格', text) if text else ('', '')
        except Exception:
            return '', ''

    def _proactive_runtime_flags(self, session, *, include_inflight=True):
        runtime = self.groups.get(session)
        private_runtime = self._private_runtimes.get(session)
        paused = ((runtime is not None and runtime.paused)
                  or (private_runtime is not None and private_runtime.paused))
        busy = (session in self._private_active or (runtime is not None and runtime.active is not None)
                or (include_inflight and session in self._proactive_inflight))
        return paused, busy

    def _proactive_eligibility(self, session, config, *, now=None, include_inflight=True):
        paused, busy = self._proactive_runtime_flags(session, include_inflight=include_inflight)
        return self.proactive.check_eligibility(
            session, config['proactive'], now=now, paused=paused, busy=busy,
            allowed_groups=config['general']['group_allowlist'], private_config=config['private_chat'],
        )

    def proactive_snapshot(self):
        config = self.config.data
        now = time.time()
        snapshot = self.proactive.snapshot(config['proactive'], now=now, private_config=config['private_chat'])
        for session, state in snapshot['sessions'].items():
            state['paused'], state['busy'] = self._proactive_runtime_flags(session)
            state['eligible'], state['reason'] = self._proactive_eligibility(session, config, now=now)
        return snapshot

    @staticmethod
    def _extract_response_text(response):
        outputs = getattr(response, 'output', None) or ()
        messages = []
        for item in outputs:
            if getattr(item, 'type', None) == 'message':
                parts = []
                for content in getattr(item, 'content', None) or ():
                    piece = getattr(content, 'text', None)
                    if isinstance(piece, str) and piece.strip():
                        parts.append(piece.strip())
                if parts:
                    messages.append('\n'.join(parts))
        if messages:
            return messages[-1]
        return getattr(response, 'output_text', None) or ''

    async def _scout_x_topics(self, settings, *, force_refresh=False, is_private=False):
        provider_id = settings.get('scout_provider_id', '').strip()
        if not provider_id:
            return [], 'disabled'
        legacy_tools = bool(settings.get('scout_enable_x_search', True))
        if is_private:
            cache = self._private_scout_cache
            cache_key = provider_id
            use_web = use_x = legacy_tools
            prompt = f'今天是 {datetime.now():%Y年%m月%d日}。\n{settings["scout_prompt"]}'
            parse_items = parse_private_scout_items
        else:
            cache = self._scout_cache
            use_web = bool(settings.get('scout_enable_web_search', True))
            use_x = bool(settings.get('scout_include_x', False))
            exclude_keywords = tuple(settings.get('feed_exclude_keywords') or ())
            cache_key = (provider_id, use_web, use_x, tuple(settings.get('scout_sources') or ()),
                         tuple(settings.get('feed_prefer_keywords') or ()), exclude_keywords, settings['scout_prompt'])
            prompt = build_scout_prompt(settings)

            def parse_items(raw):
                return parse_scout_items(raw, exclude_keywords=exclude_keywords)

        if cache is not None and not force_refresh:
            cached_at, cached_key, items = cache
            if cached_key == cache_key and time.monotonic() - cached_at < 1800:
                return list(items), 'ok'

        items = []
        responses_succeeded = False
        if use_web or use_x:
            try:
                provider = self.context.get_provider_by_id(provider_id)
                create = getattr(getattr(getattr(provider, 'client', None), 'responses', None), 'create', None)
                if callable(create):
                    model_name = str(provider.meta().model or '')
                    tool_order = []
                    if use_x and 'grok' in model_name.lower():
                        tool_order.append('x_search')
                    if use_web:
                        tool_order.append('web_search')
                    for tool_type in tool_order:
                        try:
                            async with asyncio.timeout(35.0):
                                response = await create(model=model_name, input=prompt, tools=[{'type': tool_type}])
                            responses_succeeded = True
                            items = parse_items(self._extract_response_text(response))
                            if items:
                                break
                        except Exception:
                            continue
            except Exception:
                pass
        if not items and not responses_succeeded:
            try:
                async with asyncio.timeout(35.0):
                    response = await self.context.llm_generate(chat_provider_id=provider_id, prompt=prompt)
                items = parse_items(response.completion_text or '')
            except Exception:
                return [], 'offline_or_empty'
        if not items:
            return [], 'offline_or_empty'
        cache = (time.monotonic(), cache_key, tuple(items))
        if is_private:
            self._private_scout_cache = cache
        else:
            self._scout_cache = cache
        return items, 'ok'

    async def _resolve_proactive_provider_id(self, session, settings):
        provider_id = settings['provider_id'].strip()
        if provider_id:
            return provider_id
        provider = await self.context.get_using_provider_async(umo=session)
        if provider is None:
            raise RuntimeError('该会话未配置聊天模型')
        return provider.meta().id

    async def trigger_proactive(self, session, *, dry_run=False, force=False):
        state = self.proactive.store.sessions.get(session)
        runtime = self.groups.get(session)
        if state is None and runtime is None:
            raise LookupError('未发现该会话')
        if self._closed:
            return {'skipped': True, 'reason': 'disabled'}
        if session in self._proactive_inflight:
            return {'skipped': True, 'reason': 'busy'}
        config = self.config.data
        state = state or {}
        is_private = state.get('is_private', False)
        private_cfg = config['private_chat']
        if not force:
            eligible, reason = self._proactive_eligibility(session, config)
            if not eligible:
                return {'skipped': True, 'reason': reason}

        group_id = state.get('group_id') or (runtime.group_id if runtime is not None else '')
        user_id = state.get('user_id', '')
        target_name = state.get('target_name') or group_id or user_id or session
        platform = state.get('platform') or (runtime.platform if runtime is not None else '')
        result = {'session': session, 'target_name': target_name, 'is_private': is_private,
                  'topic_hint': '', 'content': '', 'segments': [], 'scout_status': 'disabled',
                  'scout_items': [], 'feed_items': []}
        if is_private:
            result.update(mode=private_cfg.get('proactive_mode', 'direct'), opener_kind='', memory_count=0,
                          has_profile=False, group_context_count=0)
        settings = config['proactive']
        use_recent = private_cfg['proactive_use_recent_context'] if is_private else settings['use_recent_context']
        use_memory = private_cfg['proactive_use_livingmemory'] if is_private else settings['use_livingmemory']
        use_feeds = private_cfg['proactive_use_live_feeds'] if is_private else settings.get('use_live_feeds', True)
        self._proactive_inflight.add(session)
        try:
            conversation = await self.store.conversation(session)
            turns = []
            if use_recent:
                turns = self.store.history_turns(conversation, group_id, 8, session=session)
                if not is_private:
                    pending = self.store.pending(session, config['general'], time.monotonic())
                    turns.extend(self.store.to_turn(msg, group_id, session=session, conversation=conversation)
                                 for msg in pending[-8:])
                turns = turns[-8:]
            now_dt = datetime.now()
            scout_items, scout_status = [], 'disabled'
            if not is_private:
                scout_items, scout_status = await self._scout_x_topics(settings)
            elif use_feeds:
                scout_items, scout_status = await self._scout_x_topics(settings, is_private=True)
            result.update(scout_status=scout_status, scout_items=scout_items)
            feed_items = []
            replace_live_feeds = not is_private and scout_items and settings.get('scout_replace_live_feeds', False)
            if use_feeds and not replace_live_feeds:
                try:
                    recent_contents = [r.get('content', '') for r in self.proactive.store.records
                                       if bool(r.get('is_private')) == is_private][-10:]
                    fetched = await self.feeds.fetch_candidates(
                        settings.get('feed_sources', ()),
                        settings.get('custom_rss_urls', ()),
                        limit=5,
                        exclude_titles=recent_contents,
                        prefer_keywords=settings.get('feed_prefer_keywords', ()),
                        exclude_keywords=settings.get('feed_exclude_keywords', ()),
                        timeout=4.0,
                    )
                    feed_items = format_feed_items(fetched)
                except Exception:
                    feed_items = []
            result['feed_items'] = feed_items
            topic_hint = ''
            if not is_private:
                last_human_ts = state.get('last_human_ts', 0)
                idle_minutes = (time.time() - last_human_ts) / 60 if last_human_ts > 0 else None
                topic_hint = pick_topic_hint(
                    now_dt, settings, has_recent_context=bool(turns), has_feeds=bool(feed_items),
                    has_scout=bool(scout_items), idle_minutes=idle_minutes,
                )
            group_blocks, group_user_texts = [], []
            if is_private and private_cfg.get('share_group_context', True):
                group_blocks, _, group_user_texts = await self._collect_group_context_for_user(
                    user_id, limit=private_cfg.get('share_group_context_limit', 10), max_age_seconds=21600.0,
                )
            memories, profile = (), ''
            if use_memory and config['general']['livingmemory_enabled']:
                if is_private:
                    alias = (self.aliases.find(user_id) or {}).get('alias', '')
                    names = ' / '.join(dict.fromkeys(name for name in (target_name, alias) if name))
                    excerpts = [turn.text for turn in turns[-4:]] + group_user_texts[-3:]
                    query = '\n'.join([f'与{names}近期聊过的小事', *(text[-200:] for text in excerpts if text)])
                    bundle = await self._livingmemory_recall_bundle(
                        session, query, 5, user_id=user_id, target_name=target_name, platform=platform,
                        include_recent=True, include_profile=True, timeout=3.0,
                    )
                    memories, profile = bundle['memories'], bundle['profile']
                else:
                    query = '\n'.join(turn.text for turn in turns[-3:])[-400:].strip() or topic_hint or f'与{target_name}近期私聊的小事'
                    memories = await self._livingmemory_recall(session, query, 3)
            prompt_context = dict(history_blocks=self.store.format_turns(turns), memories=memories,
                                  feed_items=[*scout_items, *feed_items], now_dt=now_dt, target_name=target_name)
            provider_id = ''
            status = None
            if is_private:
                private_runtime = self._private_runtimes.get(session)
                emotion = '平静'
                if (config['style']['emotion_enabled'] and private_runtime is not None
                        and time.monotonic() - private_runtime.emotion_updated < 180):
                    emotion = private_runtime.emotion
                today_records = self.proactive.store.today_sent_records(session, now_dt.date().isoformat())
                private_context = dict(
                    history_blocks=prompt_context['history_blocks'], memories=memories, profile=profile,
                    group_blocks=group_blocks, today_history=today_records, emotion=emotion,
                    unanswered_count=state.get('consecutive_unanswered', 0), now_dt=now_dt,
                    target_name=target_name, note=self.aliases.note(user_id),
                )
                result.update(memory_count=len(memories), has_profile=bool(profile),
                              group_context_count=len(group_blocks))
                parsed = None
                if result['mode'] == 'thought':
                    try:
                        thought_system, thought_user = build_private_thought_prompt(
                            private_cfg, feed_items=prompt_context['feed_items'] if use_feeds else (), **private_context,
                        )
                        thought_provider_id = (private_cfg.get('proactive_thought_provider_id') or '').strip()
                        if not thought_provider_id:
                            provider_id = await self._resolve_proactive_provider_id(session, settings)
                            thought_provider_id = provider_id
                        async with asyncio.timeout(25.0):
                            response = await self.context.llm_generate(chat_provider_id=thought_provider_id,
                                                                       prompt=thought_user, system_prompt=thought_system)
                        parsed = parse_private_thought(response.completion_text or '')
                    except Exception:
                        logger.warning('[ChatRhythm 主动聊天] %s | 心念层调用失败，回退到直接模式', session, exc_info=True)
                    else:
                        if parsed is None:
                            logger.warning('[ChatRhythm 主动聊天] %s | 心念层返回无效，回退到直接模式', session)
                    if parsed is not None:
                        result['thought'] = parsed
                if parsed is not None and parsed['decision'] == 'silent':
                    status = 'skipped'
                    result.update(skipped=True, sent=False, reason='thought_silent', opener_kind=parsed['kind'],
                                  topic_hint=parsed['reason'] or '心念层决定保持安静')
                else:
                    opener_kind = parsed['kind'] if parsed is not None else ''
                    if parsed is not None:
                        topic_hint = '｜'.join(part for part in (
                            f"锚点：{parsed['anchor']}" if parsed['anchor'] else '',
                            f"切入角度：{parsed['angle']}" if parsed['angle'] else '',
                        ) if part)
                    if not topic_hint:
                        used_kinds = [r['opener_kind'] for r in today_records if r.get('opener_kind')]
                        fallback_kind, topic_hint = pick_private_opener(
                            now_dt, private_cfg, has_recent_context=bool(turns or group_blocks),
                            has_memories=bool(memories or profile), has_feeds=bool(feed_items),
                            has_scout=bool(scout_items), used_kinds=used_kinds,
                        )
                        opener_kind = opener_kind or fallback_kind
                    private_feeds = prompt_context['feed_items'] if opener_kind == 'live_share' else ()
                    if opener_kind != 'live_share':
                        result.update(scout_items=[], feed_items=[])
                    result.update(opener_kind=opener_kind, topic_hint=topic_hint)
                    system_extra, user_prompt = build_private_proactive_prompt(
                        private_cfg, topic_hint=topic_hint,
                        feed_prompt=settings.get('feed_prompt', '') if private_feeds else '',
                        feed_items=private_feeds, **private_context,
                    )
            else:
                recent_proactive = self.proactive.store.recent_sent_records(session, 5)
                system_extra, user_prompt = build_proactive_prompt(
                    settings, topic_hint=topic_hint, recent_proactive=recent_proactive, **prompt_context,
                )
                result['topic_hint'] = topic_hint
            proactive_vdecision = None
            if status != 'skipped':
                voice_cfg = config.get('voice', {})
                if not dry_run and voice_cfg.get('enabled', False):
                    if not await self.voice.is_service_available(voice_cfg):
                        proactive_vdecision = VoiceDecision(False, 'service_offline')
                    else:
                        proactive_vdecision = self.voice.decide_turn(session, is_private, platform, voice_cfg)
                persona_name, persona_prompt = await self._resolve_persona_prompt(
                    session, conversation, persona_id=settings.get('persona_id', ''), platform=platform,
                )
                result['persona_name'] = persona_name
                voice_cue = VOICE_MODE_CUE if (proactive_vdecision is not None and proactive_vdecision.use_voice) else ''
                system_prompt = '\n\n'.join(
                    filter_text for filter_text in (persona_prompt, system_extra, voice_cue) if filter_text
                )
                provider_id = provider_id or await self._resolve_proactive_provider_id(session, settings)
                async with asyncio.timeout(35.0):
                    response = await self.context.llm_generate(chat_provider_id=provider_id, prompt=user_prompt,
                                                               system_prompt=system_prompt)
                text = clean_proactive_text(response.completion_text or '')
                if is_proactive_skip(text):
                    result.update(content='', segments=[], skipped=True, reason='model_skip')
                    if is_private:
                        result['sent'] = False
                    status = 'skipped'
                    logger.info('[ChatRhythm 主动聊天] %s | 模型自主跳过(SKIP)', target_name)
                else:
                    if not text:
                        raise ValueError('模型未生成可发送的消息')
                    seg_cfg = config['segment']
                    should_segment = (seg_cfg['enabled']
                                      and (not is_private or seg_cfg.get('scope', 'all') == 'all'))
                    segments = (segment_text(text, seg_cfg) or [text]) if should_segment else [text]
                    result.update(content=text, segments=segments)
                    status = 'preview' if dry_run else 'sent'
                    if not dry_run:
                        if self._closed:
                            return {'skipped': True, 'reason': 'disabled'}
                        if not force:
                            eligible, reason = self._proactive_eligibility(session, self.config.data, include_inflight=False)
                            if not eligible:
                                return {'skipped': True, 'reason': reason}
                        conversation = await self.store.conversation(session, create=True)
                        if conversation is None:
                            raise RuntimeError('无法读取或创建官方会话')
                        voice_cfg = config.get('voice', {})
                        proactive_voice_sent = False
                        if voice_cfg.get('enabled', False):
                            vdecision = proactive_vdecision
                            if vdecision is None:
                                vdecision = self.voice.decide(session, text, is_private, platform, voice_cfg)
                                use_proactive_voice = vdecision.use_voice
                                synth_text = vdecision.cleaned_text or text
                            elif vdecision.use_voice:
                                eligible_text, _ = self.voice.is_eligible_text(text, voice_cfg)
                                use_proactive_voice = eligible_text
                                synth_text = clean_voice_text(
                                    text,
                                    strip_stage_directions=bool(voice_cfg.get('strip_stage_directions', True)),
                                ) or text
                                if use_proactive_voice:
                                    self.voice.commit_sent(vdecision.window_key)
                            else:
                                use_proactive_voice = False
                                synth_text = text
                            if use_proactive_voice:
                                t_synth = time.monotonic()
                                try:
                                    audio_path = await self.voice.synthesize(synth_text, voice_cfg)
                                except Exception as exc:
                                    self.voice.rollback_sent(vdecision.window_key)
                                    self.voice.record_event(
                                        session, target_name=target_name, is_private=is_private, source='proactive',
                                        status='fallback', reason=vdecision.reason, text=synth_text,
                                        error=str(exc) or type(exc).__name__,
                                    )
                                    logger.warning('[ChatRhythm 语音模式] 主动消息 %s | 合成失败，降级回文字: %s', session, exc)
                                else:
                                    elapsed_ms = round((time.monotonic() - t_synth) * 1000.0, 1)
                                    size_bytes = audio_path.stat().st_size if audio_path.exists() else 0
                                    audio_file = audio_path.name
                                    _, record_chain = self._make_record_and_chain(audio_path)
                                    if await self.context.send_message(session, record_chain) is False:
                                        self.voice.rollback_sent(vdecision.window_key)
                                        self.voice.record_event(
                                            session, target_name=target_name, is_private=is_private, source='proactive',
                                            status='failed', reason=vdecision.reason, text=synth_text,
                                            elapsed_ms=elapsed_ms, size_bytes=size_bytes,
                                            error='未找到目标平台', audio_file=audio_file,
                                        )
                                        raise RuntimeError('AstrBot 未找到目标平台，消息未发送')
                                    if voice_cfg.get('also_send_text', False):
                                        _, plain_chain = self._make_plain_and_chain(text)
                                        await self.context.send_message(session, plain_chain)
                                    proactive_voice_sent = True
                                    result['voice_sent'] = True
                                    self.voice.record_event(
                                        session, target_name=target_name, is_private=is_private, source='proactive',
                                        status='sent', reason=vdecision.reason, text=synth_text,
                                        elapsed_ms=elapsed_ms, size_bytes=size_bytes, audio_file=audio_file,
                                    )
                                    logger.info('[ChatRhythm 语音模式] 主动消息 %s | 已转为语音发送（%s）', session, vdecision.reason)
                        if not proactive_voice_sent:
                            for index, segment in enumerate(segments):
                                if index:
                                    await asyncio.sleep(calculate_delay(segments[index - 1], segment, seg_cfg))
                                _, chain = self._make_plain_and_chain(segment)
                                if await self.context.send_message(session, chain) is False:
                                    raise RuntimeError('AstrBot 未找到目标平台，消息未发送')
                        # Reload after sending so writes made during generation or delivery are retained.
                        if not await self.store.append_assistant(session, conversation.cid, text):
                            raise RuntimeError('消息已发出，但官方会话已不存在')
                        if not is_private:
                            if runtime is None:
                                runtime = self.ensure_group_runtime(session, state)
                            if runtime is not None:
                                runtime.recent.append(text)
                                proactive_window = max(config['rhythm'].get('after_reply_minutes', 10.0) * 60, 1800.0)
                                self.probability.sent(
                                    runtime.rhythm, time.monotonic(), config['rhythm'],
                                    after_reply_window=proactive_window,
                                )
        except Exception as exc:
            status = 'failed'
            error = str(exc) or ('模型请求超时' if isinstance(exc, TimeoutError) else type(exc).__name__)
            result['error'] = error
            logger.warning('[ChatRhythm 主动聊天] %s | %s', session, error)
        finally:
            self._proactive_inflight.discard(session)
        if is_private and dry_run and status == 'skipped':
            return dict(result, status=status)
        error = result['reason'] if is_private and status == 'skipped' else result.get('error', '')
        record = self.proactive.store.record_result(
            session, content=result['content'], topic_hint=result['topic_hint'], status=status,
            error=error, is_private=is_private, target_name=target_name,
            materials=[*result.get('scout_items', ()), *result.get('feed_items', ())],
            **({'opener_kind': result['opener_kind']} if is_private else {}),
        )
        if is_private and not dry_run and status in {'sent', 'skipped'}:
            store = self.proactive.store
            next_ts = schedule_next_private_ts(private_cfg, store.session_state(session), now=record.timestamp,
                                               reason=status)
            store.set_next_proactive_ts(session, next_ts)
        if status == 'sent':
            if is_private and (private_runtime := self._private_runtimes.get(session)) is not None:
                private_runtime.last_bot_ts = max(private_runtime.last_bot_ts, record.timestamp)
            if not is_private:
                self._remember_group_turn(session, group_id, TurnItem('assistant', '', '你', result['content'], record.timestamp))
            logger.info('[ChatRhythm 主动聊天] %s | %s', target_name, result['content'])
        return dict(result, status=status)

    async def _proactive_loop(self):
        while not self._closed:
            interval = self.config.data['proactive']['check_interval_minutes']
            await asyncio.sleep(max(60.0, interval * 60))
            config = self.config.data
            settings = config['proactive']
            private_cfg = config['private_chat']
            if not (settings['enabled'] or private_cfg['proactive_enabled']):
                continue
            for session in tuple(self.proactive.store.sessions):
                if self._closed:
                    return
                state = self.proactive.store.sessions[session]
                scheduled_private = state.get('is_private') and private_cfg.get('proactive_enabled')
                if scheduled_private:
                    if state.get('user_id') not in private_cfg.get('proactive_users', ()):
                        continue
                    now = time.time()
                    next_ts = float(state.get('next_proactive_ts', 0.0) or 0.0)
                    if next_ts <= 0:
                        next_ts = schedule_next_private_ts(private_cfg, state, now=now, reason='init')
                        self.proactive.store.set_next_proactive_ts(session, next_ts)
                        continue
                    if now < next_ts:
                        continue
                    eligible, reason = self._proactive_eligibility(session, config, now=now)
                    if not eligible:
                        if reason in {'quiet_hours', 'outside_active_hours'}:
                            next_ts = schedule_next_private_ts(private_cfg, state, now=now, reason='skipped')
                            self.proactive.store.set_next_proactive_ts(session, next_ts)
                        continue
                else:
                    eligible, _ = self._proactive_eligibility(session, config)
                    if not eligible:
                        continue
                    probability = (compute_private_trigger_probability(private_cfg, state, now=time.time())
                                   if state.get('is_private') else settings['trigger_probability'])
                    if random.random() >= probability:
                        continue
                try:
                    if scheduled_private:
                        await self.trigger_proactive(session, dry_run=False)
                    else:
                        await self.trigger_proactive(session, dry_run=False, force=False)
                except Exception:
                    logger.warning('[ChatRhythm 主动聊天] %s | 后台触发失败', session, exc_info=True)

    @filter.event_message_type(filter.EventMessageType.ALL, priority=sys.maxsize - 1)
    async def mark_command(self, event: AstrMessageEvent):
        config = self.config.data['private_chat' if event.is_private_chat() else 'filters']
        raw = ''.join(part.text for part in event.get_messages() if type(part).__name__ == 'Plain')
        activated = event.get_extra('activated_handlers', ())
        registered = event.get_extra('handlers_parsed_params', {})
        if activated:
            registered = any(handler.handler_full_name in registered for handler in activated)
        if registered or is_command(raw, config) or is_command(event.get_message_str(), config):
            event.set_extra(COMMAND, True)

    @staticmethod
    def _extract_reply(components):
        for part in components:
            if type(part).__name__ == 'Reply':
                rid = str(getattr(part, 'id', '') or '').strip()
                quoted = ' '.join((getattr(part, 'message_str', '') or getattr(part, 'text', '') or '').split())[:180]
                if not quoted:
                    chain = getattr(part, 'chain', None) or ()
                    quoted = ' '.join(
                        getattr(item, 'text', '') for item in chain if type(item).__name__ == 'Plain'
                    ).strip()[:180]
                return rid, quoted
        return '', ''

    @staticmethod
    def _extract_sender_names(event):
        def read(obj, key):
            return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key, None)

        def name(value):
            return value.strip() if isinstance(value, str) else ''

        raw = read(getattr(event, 'message_obj', None), 'raw_message')
        sender = read(raw, 'sender')
        if sender is None:
            return '', name(event.get_sender_name())
        return name(read(sender, 'card')), name(read(sender, 'nickname'))

    @classmethod
    def _message(cls, event, components, *, nickname=None):
        reply_to_id, reply_to_text = cls._extract_reply(components)
        return ChatMessage(str(event.get_sender_id()), nickname or event.get_sender_name() or '',
                           message_content(event, components), event_timestamp(event), str(event.get_self_id() or ''),
                           message_id=str(getattr(event.message_obj, 'message_id', '') or ''),
                           reply_to_id=reply_to_id, reply_to_text=reply_to_text)

    async def _decision_memories(self, config, event, session, query):
        settings = config['general']
        top_k = settings['livingmemory_top_k']
        if not settings['livingmemory_enabled'] or settings['livingmemory_timing'] != 'pre_decision' or not top_k or not query.strip():
            return ()
        return await self._livingmemory_recall(session, query, top_k, event=event)

    def _make_livingmemory_event_stub(self, session, *, user_id='', target_name='', group_id='', platform=''):
        platform_id, _, suffix = session.partition(':')
        message_type, _, target_id = suffix.partition(':')
        state = self.proactive.store.sessions.get(session, {})
        platform = platform or state.get('platform') or platform_id
        if message_type == 'GroupMessage' and not group_id:
            group_id = state.get('group_id') or target_id
        user_id = user_id or state.get('user_id') or (target_id if not group_id else '')
        target_name = target_name or state.get('target_name') or user_id
        return SimpleNamespace(
            unified_msg_origin=session, get_platform_name=lambda: platform,
            get_platform_id=lambda: platform_id, get_sender_id=lambda: user_id,
            get_sender_name=lambda: target_name, get_group_id=lambda: group_id,
            is_private_chat=lambda: not group_id,
        )

    async def _livingmemory_recall(self, session, query, top_k, *, event=None):
        bundle = await self._livingmemory_recall_bundle(session, query, top_k, event=event)
        return bundle['memories']

    async def _livingmemory_recall_bundle(self, session, query, top_k, *, event=None, user_id='', target_name='',
                                          group_id='', platform='', include_recent=False, include_profile=False,
                                          timeout=1.0):
        memories, profile = [], ''
        seen_ids, seen_texts = set(), set()

        def add_memories(results):
            for memory in results or ():
                if len(memories) >= top_k:
                    break
                if isinstance(memory, str):
                    doc_id, text = None, memory
                elif isinstance(memory, Mapping):
                    doc_id, text = memory.get('doc_id'), memory.get('content')
                else:
                    doc_id, text = getattr(memory, 'doc_id', None), getattr(memory, 'content', None)
                if not isinstance(text, str) or not (text := text.strip()):
                    continue
                key = ' '.join(text.split())
                if key in seen_texts or (doc_id is not None and doc_id in seen_ids):
                    continue
                if doc_id is not None:
                    seen_ids.add(doc_id)
                seen_texts.add(key)
                memories.append(text)

        try:
            star = self.context.get_registered_star('astrbot_plugin_livingmemory')
            plugin_obj = getattr(star, 'star_cls', star)
            initializer = getattr(plugin_obj, 'initializer', None)
            memory_engine = getattr(initializer, 'memory_engine', None)
            if (star is None or not getattr(star, 'activated', True) or memory_engine is None
                    or not getattr(initializer, 'is_initialized', True)):
                return {'memories': (), 'profile': ''}
            lm_config = getattr(initializer, 'config_manager', None)
            if lm_config is None:
                lm_config = getattr(plugin_obj, 'config_manager', None)
            if lm_config is None:
                lm_config = getattr(plugin_obj, 'config', None)
            package_name = getattr(plugin_obj, '__module__', '').rpartition('.')[0]
            scope_module = None
            if package_name:
                try:
                    scope_module = importlib.import_module(f'{package_name}.core.memory_scope')
                except ImportError:
                    pass
            resolve_access = getattr(scope_module, 'resolve_event_memory_access', None)
            adapter_access = getattr(scope_module, 'adapter_access', None)
            event_obj = event if event is not None else self._make_livingmemory_event_stub(
                session, user_id=user_id, target_name=target_name, group_id=group_id, platform=platform,
            )
            adapter_context = adapter_access(lm_config, event_obj) if callable(adapter_access) else nullcontext()
            async with asyncio.timeout(timeout):
                with adapter_context:
                    scope, recall_persona_id, persona_id, extra_scopes = session, None, None, ()
                    search_kwargs = {'query': query, 'k': top_k}
                    if callable(resolve_access):
                        access = await resolve_access(lm_config, self.context, event_obj)
                        if not getattr(access, 'allowed', True):
                            return {'memories': (), 'profile': ''}
                        # An explicit None is an unfiltered scope, not a missing session ID.
                        scope = getattr(access, 'scope', session)
                        persona_id = getattr(access, 'persona_id', None)
                        recall_persona_id = getattr(access, 'recall_persona_id', None)
                        extra_scopes = getattr(access, 'extra_read_scopes', ())
                        search_kwargs['persona_id'] = recall_persona_id
                        if extra_scopes:
                            search_kwargs['extra_scopes'] = extra_scopes
                    if top_k > 0 and query.strip():
                        add_memories(await memory_engine.search_memories(session_id=scope, **search_kwargs))
                    get_recent = getattr(memory_engine, '_get_recent_memory_results', None)
                    if include_recent and len(memories) < top_k and callable(get_recent):
                        try:
                            merge_scopes = getattr(scope_module, 'merge_memory_scopes', None)
                            recent_scope = merge_scopes(scope, extra_scopes) if callable(merge_scopes) else scope
                            add_memories(await get_recent(max(1, top_k - len(memories)), recent_scope, recall_persona_id))
                        except Exception:
                            pass
                    manager = getattr(memory_engine, 'profile_manager', None)
                    get_profile = getattr(manager, 'get_profile', None)
                    if include_profile and getattr(manager, 'enabled', False) and callable(get_profile):
                        data = await get_profile(scope, persona_id)
                        if data:
                            data = data.get('profile', data) if isinstance(data, Mapping) else data
                            try:
                                formatting = importlib.import_module(f'{package_name}.core.utils.formatting')
                                formatter = getattr(formatting, 'format_profile_for_injection', None)
                            except ImportError:
                                formatter = None
                            profile = formatter(data, max_chars=300) if callable(formatter) else str(data)
        except Exception:
            # Recall is optional; keep any useful results gathered before a timeout/failure.
            pass
        return {'memories': tuple(memories), 'profile': (profile or '').strip()[:300]}

    @staticmethod
    async def _reverse_poke(event, poke, group_id, bot_id, probability):
        if event.get_platform_name().lower() != 'aiocqhttp' or not poke.is_bot or not probability:
            return
        if not all(value.isascii() and value.isdecimal() and int(value) > 0 for value in (poke.sender_id, group_id, bot_id)):
            return
        if poke.sender_id == bot_id or random.random() >= probability:
            return
        try:
            async with asyncio.timeout(1.0):
                await event.bot.api.call_action('send_poke', user_id=int(poke.sender_id),
                                                group_id=int(group_id), self_id=int(bot_id))
        except Exception:
            pass

    @staticmethod
    def _important_followup(batch, runtime, rhythm):
        for item in batch:
            message, _, short, _, _ = item.value
            lower = short.casefold()
            if (message.user_id == runtime.active_user_id or has_question(lower, rhythm['question_words'])
                    or matching_interest_words(lower, rhythm['interest_words'])):
                return True
        return False

    def _group_cancelled(self, runtime, revision, cache_revision):
        return (self._closed or runtime.paused or revision != runtime.revision
                or cache_revision != runtime.cache_revision)

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=-1)
    async def group_message(self, event: AstrMessageEvent):
        if self._closed:
            return
        started = time.monotonic()
        session = event.unified_msg_origin
        group_id = str(event.get_group_id())
        runtime = self.groups.setdefault(session, GroupRuntime(group_id, event.get_platform_name(), event.get_platform_id()))
        runtime.last_seen = time.time()
        config = self.config.data
        components = tuple(event.get_messages())
        raw_text = event.get_message_str() or ''
        group_nickname, qq_nickname = self._extract_sender_names(event)
        message = self._message(event, components, nickname=group_nickname or qq_nickname)
        platform = runtime.platform.lower()
        poke = parse_poke(event, components, message.bot_id) if platform == 'aiocqhttp' or 'qq' in platform else None
        if poke is not None:
            if poke.sender_id and poke.sender_id != message.user_id:
                group_nickname, qq_nickname = '', ''
            message = replace(message, user_id=poke.sender_id or message.user_id,
                              nickname=group_nickname or qq_nickname or poke.sender_name)
        if message.user_id and message.user_id != message.bot_id and (poke is None or message.nickname != message.user_id):
            self.aliases.record_seen(message.user_id, message.nickname, group_id, group_nickname=group_nickname,
                                     qq_nickname=qq_nickname, now=runtime.last_seen)
        # At-all has its own policy even when the native wake stage marked the event as addressed.
        addressed = event.is_at_or_wake_command and not any(
            type(part).__name__ == 'AtAll' for part in components
        ) and not self.aliases.parse_mentions(message.text, group_id, message.bot_id).has_at_all
        reply_target = self.store.resolve_reply_sender(
            session, message.reply_to_id, message.reply_to_text, group_id=group_id,
        )
        message = replace(message, reply_to_sender=reply_target)
        result = self.filters.inspect(config, group_id=group_id, user_id=message.user_id, bot_id=message.bot_id,
                                      text=message.text, components=components, command=event.get_extra(COMMAND, False),
                                      addressed=addressed, raw_text=raw_text, platform=runtime.platform, poke=poke,
                                      reply_to_bot=reply_target == '你', reply_to_other=bool(reply_target and reply_target != '你'))
        if (message.user_id and message.user_id != message.bot_id
                and result.reason not in {'disabled', 'group_not_allowed', 'command', 'empty', 'poke_ignored'}):
            self._record_human_activity(session, now=runtime.last_seen, group_id=group_id, target_name=group_id,
                                        is_private=False, platform=runtime.platform)
        if result.reason not in {'disabled', 'group_not_allowed', 'command', 'poke_ignored'}:
            event.should_call_llm(True)
        trace = self.decision.start(group_id, result.placeholder or result.mentions.text, result.reason)
        trace.outcome = result.reason
        if not result.cache:
            return
        revision, cache_revision = runtime.revision, runtime.cache_revision
        short = raw_text.strip()
        if poke is not None:
            message = replace(message, text=result.mentions.text)
            short = message.text
        if result.placeholder:
            message = replace(message, text=result.placeholder, reply_to_id='', reply_to_text='', reply_to_sender='')
        arrival = self.merger.arrival((message, components, short, result, trace))
        message = replace(message, arrival_seq=arrival.arrival_seq)
        arrival = replace(arrival, value=(message, *arrival.value[1:]))
        if not self.store.add(session, message, config['general'], started):
            trace.outcome = 'duplicate_event'
            return
        if poke is None and not result.placeholder and message.user_id and message.user_id != message.bot_id:
            self._remember_group_turn(session, group_id, self.store.to_turn(message, group_id, session=session))
        self.probability.observe(runtime.rhythm, started, config['rhythm'])
        if result.refuses:
            self.probability.refusal(runtime.rhythm, started, config['filters']['refusal_cooldown'])
        if not result.eligible or runtime.paused:
            if runtime.paused and result.eligible:
                trace.outcome = 'paused'
            if result.reason not in {'disabled', 'group_not_allowed', 'command', 'empty'}:
                preview = (result.placeholder or result.mentions.text).replace('\n', ' ')[:40]
                logger.info(f'[ChatRhythm 群聊] 群 {group_id} | {message.nickname or message.user_id}: {preview} -> 跳过({trace.outcome})')
            return
        settings = config['filters']
        if poke is not None:
            await self._reverse_poke(event, poke, group_id, message.bot_id, settings['poke_reverse_probability'])
        smart_wait = settings['smart_wait']
        max_wait = max(smart_wait, min(smart_wait * 2.2, 4.0)) if smart_wait > 0 else 0.0
        if runtime.active is not None and not result.strong:
            batch = (arrival,)
        else:
            batch = await self.merger.offer(session, arrival, wait=smart_wait, limit=settings['smart_max_batch'],
                                            strong=result.strong or poke is not None or not settings['smart_enabled'],
                                            sender_id=message.user_id, max_wait=max_wait)
        if not batch:
            trace.outcome = 'merged'
            return
        trace.batch_size = len(batch)
        latest, _, short, _, _ = batch[-1].value
        batch_strong = result.strong or any(item.value[3].strong for item in batch)
        if self._group_cancelled(runtime, revision, cache_revision):
            trace.outcome = 'cancelled'
            return
        if batch_strong:
            while runtime.active is not None and not self._group_cancelled(runtime, revision, cache_revision):
                await runtime.active.wait()
        elif runtime.active is not None:
            if not self._important_followup(batch, runtime, config['rhythm']):
                trace.outcome = 'reply_in_progress'
                return
            seq = latest.arrival_seq
            if runtime.queued_seq is not None and runtime.queued_seq > seq:
                trace.outcome = 'superseded_during_reply'
                return
            runtime.queued_seq = seq
            try:
                while (runtime.active is not None and runtime.queued_seq == seq
                       and not self._group_cancelled(runtime, revision, cache_revision)):
                    await runtime.active.wait()
                if runtime.queued_seq != seq and not self._group_cancelled(runtime, revision, cache_revision):
                    trace.outcome = 'superseded_during_reply'
                    return
            finally:
                if runtime.queued_seq == seq:
                    runtime.queued_seq = None
        elif runtime.queued_seq is not None:
            trace.outcome = 'reply_in_progress'
            return
        if self._group_cancelled(runtime, revision, cache_revision):
            trace.outcome = 'cancelled'
            return
        # Read live settings after the merge window. The in-flight transaction uses one snapshot.
        config = self.config.data
        if not config['general']['enabled'] or (config['general']['group_allowlist'] and group_id not in config['general']['group_allowlist']):
            trace.outcome = 'disabled_during_merge'
            return
        runtime.active = done = asyncio.Event()
        runtime.active_user_id = latest.user_id
        run = None
        try:
            current = tuple(item.value[0] for item in batch)
            first, through = current[0].arrival_seq, latest.arrival_seq
            pending = self.store.pending(session, config['general'], time.monotonic(), through=through)
            # A bounded/expired cache can still be missing the current batch's messages.
            snapshot = {msg.arrival_seq: msg for msg in (*pending, *current)}
            omitted = max(0, self.store.dropped_count(session) - (len(snapshot) - len(pending)))
            conversation = await self.store.conversation(session)
            if self._group_cancelled(runtime, revision, cache_revision):
                trace.outcome = 'cancelled'
                return
            now = time.monotonic()
            history_limit = max(5, config['general']['reply_context_limit'], config['rhythm']['decision_context_limit'])
            previous_turns = self.store.history_turns(conversation, group_id, history_limit, session=session)
            official_count = len(previous_turns)
            previous_turns.extend(
                self.store.to_turn(msg, group_id, session=session, conversation=conversation)
                for msg in pending if msg.arrival_seq < first
            )
            current_turns = [
                self.store.to_turn(msg, group_id, session=session, conversation=conversation)
                for msg in current
            ]
            # Keep only the latest speaker's trailing burst in [最新发言]; move earlier speakers in the merge window to [近期群聊].
            if len(current_turns) > 1:
                last_turn = current_turns[-1]
                split = len(current_turns) - 1
                while split > 0 and (current_turns[split - 1].user_id == last_turn.user_id
                                     and current_turns[split - 1].speaker == last_turn.speaker):
                    split -= 1
                if split > 0:
                    previous_turns.extend(current_turns[:split])
                    current_turns = current_turns[split:]
            latest_speaker = current_turns[-1].speaker if current_turns else ''
            dialogue_cue = self.store.infer_dialogue_cue(previous_turns, current_turns)
            multiplier = max(item.value[3].multiplier for item in batch)
            cue_tag = ''
            if dialogue_cue and not batch_strong and not latest.reply_to_sender:
                last_turn = current_turns[-1] if current_turns else None
                explicit = bool(last_turn and last_turn.addressee and last_turn.addressee != '你')
                key = 'directed_dialogue_multiplier' if explicit else 'inferred_dialogue_multiplier'
                directed = config['filters'][key]
                if directed <= 0:
                    trace.outcome = 'directed_dialogue'
                    logger.info(f'[ChatRhythm 群聊] 群 {group_id} | {latest_speaker or latest.nickname}: 定向对话本地跳过')
                    return
                multiplier *= directed
                cue_tag = f' | {"@他人定向降权" if explicit else "群友互聊降权"}×{directed:.2f}'
            elif latest.reply_to_sender and latest.reply_to_sender != '你' and not batch_strong:
                cue_tag = f' | 回复他人降权×{config["filters"]["directed_dialogue_multiplier"]:.2f}'
            scoring_text = '\n'.join(item.value[3].mentions.text for item in batch)
            breakdown = self.probability.evaluate(runtime.rhythm, scoring_text, now, config['rhythm'],
                                                   multiplier=multiplier, strong=batch_strong)
            if poke is not None and poke.is_bot and not batch_strong and not breakdown.blocked:
                boost = config['filters']['poke_bot_probability_boost']
                breakdown = replace(breakdown, probability=clamp(breakdown.probability + boost))
            else:
                boost = 0.0
            trace.probability = runtime.probability = asdict(breakdown)
            if boost:
                trace.probability['poke_boost'] = boost
            self.probability.advance(runtime.rhythm, breakdown)
            roll = None if (breakdown.blocked or batch_strong) else random.random()
            passed_prob = not breakdown.blocked and (batch_strong or roll < breakdown.probability)
            preview = scoring_text.replace('\n', ' / ')[:40]
            if breakdown.blocked:
                prob_status = f'拦截({breakdown.blocked})'
            elif batch_strong:
                prob_status = '强触发 -> 直接回复'
            elif passed_prob:
                prob_status = f'命中({roll:.2f}<{breakdown.probability:.2f}) -> 进入读空气'
            else:
                prob_status = f'未命中({roll:.2f}>={breakdown.probability:.2f}) -> 跳过'
            parts = [f'基础{breakdown.base:.0%}']
            for value, name in ((breakdown.after_reply, '回复后'), (breakdown.quality, '质量'), (breakdown.interest, '兴趣'),
                                (breakdown.content, '有内容'), (breakdown.idle, '久未发言'), (-breakdown.fatigue_penalty, '疲劳')):
                if value:
                    parts.append(f'{name}{value:+.0%}')
            factors = [f'×{value:.2f}{name}' for value, name in (
                (breakdown.multiplier, '过滤'), (breakdown.density_factor, '密度'), (breakdown.frequency_factor, '频率'),
            ) if abs(value - 1.0) > 1e-9]
            logger.info(
                f'[ChatRhythm 群聊] 群 {group_id} | {latest_speaker or latest.nickname}: {preview} | '
                f'批={len(batch)} | 概率={breakdown.probability:.1%} = ({" ".join(parts)}){"".join(factors)}'
                f'{cue_tag} | {prob_status}'
            )
            if not passed_prob:
                trace.outcome = breakdown.blocked or 'probability_skip'
                return

            def format_history(limit):
                if not limit:
                    return []
                start = max(0, len(previous_turns) - limit)
                turns = previous_turns[start:]
                if omitted:
                    turns.insert(max(0, official_count - start), f'（中间省略 {omitted} 条群聊消息）')
                return self.store.format_turns(turns)

            last_timestamp = next((item.timestamp for item in reversed(previous_turns) if item.timestamp > 0), 0.0)
            current_blocks = self.store.format_turns(current_turns, previous_timestamp=last_timestamp)
            accepted = batch_strong
            if not accepted:
                memories = await self._decision_memories(config, event, session, short or latest.text)
                if self._group_cancelled(runtime, revision, cache_revision):
                    trace.outcome = 'cancelled'
                    return
                decision_limit = config['rhythm']['decision_context_limit']
                decision_history = format_history(decision_limit)
                prompt = build_decision_prompt(config, decision_history, current_blocks,
                                               interest_hits=breakdown.interest_hits,
                                               fatigue_level=breakdown.fatigue_level, streak=breakdown.fatigue_streak,
                                               recent=self.decision.recent(group_id), memories=memories,
                                               latest_speaker=latest_speaker, dialogue_cue=dialogue_cue,
                                               history_formatted=True)
                accepted = await self.decision.decide(session, config, prompt, trace)
                reason_tag = f', {trace.reason}' if trace.reason else ''
                logger.info(
                    f'[ChatRhythm 群聊] 群 {group_id} | 读空气结果: {"yes" if accepted else "no"} '
                    f'({trace.ai_ms or 0:.0f}ms{reason_tag})'
                )
            if self._group_cancelled(runtime, revision, cache_revision):
                trace.outcome = 'cancelled'
                return
            if trace.ai_result is not None or batch_strong:
                self.probability.decision(runtime.rhythm, time.monotonic(), config['rhythm'], accepted)
            if not accepted:
                trace.outcome = 'decision_no' if trace.ai_result is False else 'decision_unavailable'
                return
            conversation = conversation or await self.store.conversation(session, create=True)
            if self._group_cancelled(runtime, revision, cache_revision):
                trace.outcome = 'cancelled'
                return
            limit = config['general']['reply_context_limit']
            reply_history = format_history(limit)
            emotion = track_emotion(latest.text, config['style'])
            if not config['style']['emotion_enabled']:
                emotion = '平静'
            elif emotion == '平静' and now - runtime.emotion_updated < 60:
                emotion = runtime.emotion
            group_prompt = build_group_prompt(reply_history, current_blocks,
                                              latest_speaker=latest_speaker, dialogue_cue=dialogue_cue)
            if proactive_brief := self.proactive.store.format_topic_brief(session):
                group_prompt = f'{proactive_brief}\n\n{group_prompt}'
            run = GroupRun(runtime, revision, cache_revision, conversation, current, tuple(snapshot.values()),
                           group_prompt,
                           config, trace, emotion,
                           self.aliases.note(latest.user_id, group_id), breakdown.fatigue_level == 'heavy' and
                           random.random() < clamp(config['rhythm']['fatigue_closing_probability']),
                           base_history=list(self.store.history(conversation)))
            event.set_extra(GROUP_RUN, run)
            event.set_extra('enable_streaming', False)
            trace.outcome = 'requesting_reply'
            attachments = tuple(part for item in batch for part in item.value[1])
            yield ReplyBridge.request(event, short or latest.text, conversation=conversation, components=attachments)
            if run.segmented and not run.committed:
                await self._commit(event, run, run.text)
            if not run.committed:
                trace.outcome = 'duplicate_reply' if run.decorated and not run.text else 'reply_not_sent'
        except Exception as exc:
            trace.outcome = 'reply_error'
            trace.reason = type(exc).__name__
            logger.warning('[ChatRhythm] 群聊处理失败', exc_info=True)
        finally:
            if run is not None and not run.committed:
                try:
                    await self.store.restore_if_polluted(
                        session, run.conversation, base_history=run.base_history, run_prompt=run.prompt,
                    )
                except Exception:
                    logger.warning('[ChatRhythm] 恢复未发送回复的官方历史失败', exc_info=True)
            trace.total_ms = round((time.monotonic() - started) * 1000, 2)
            runtime.active = None
            runtime.active_user_id = ''
            done.set()

    @staticmethod
    async def _reverse_private_poke(event, poke, bot_id, probability):
        if event.get_platform_name().lower() != 'aiocqhttp' or not poke.is_bot or not probability:
            return
        if not (poke.sender_id.isascii() and poke.sender_id.isdecimal() and int(poke.sender_id) > 0):
            return
        if poke.sender_id == bot_id or random.random() >= probability:
            return
        try:
            async with asyncio.timeout(1.0):
                await event.bot.api.call_action('send_poke', user_id=int(poke.sender_id))
        except Exception:
            pass

    async def _react_private_emoji(self, event, platform, config):
        message_id = str(getattr(event.message_obj, 'message_id', '') or '').strip()
        digits = message_id.removeprefix('-')
        if platform == 'aiocqhttp' and digits.isascii() and digits.isdecimal():
            try:
                async with asyncio.timeout(1.0):
                    result = await event.bot.api.call_action('set_msg_emoji_like', message_id=int(message_id),
                                                             emoji_id=config['emoji_react_id'], set=True)
                if result is not False and not (isinstance(result, Mapping) and (
                    result.get('status') == 'failed' or result.get('retcode', 0) != 0
                )):
                    return True
            except Exception:
                pass
        if replies := config.get('emoji_react_replies'):
            try:
                reply_text = random.choice(replies)
                _, chain = self._make_plain_and_chain(reply_text)
                return await event.send(chain) is not False
            except Exception:
                logger.warning('[ChatRhythm 私聊] 轻表态发送失败', exc_info=True)
        return False

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=-1)
    async def private_message(self, event: AstrMessageEvent):
        if self._closed:
            return
        config = self.config.data['private_chat']
        platform = str(event.get_platform_name() or '')
        sender = str(event.get_sender_id())
        components = tuple(event.get_messages())
        raw = event.get_message_str() or ''
        if not self.private.permits(config, sender, raw, command=event.get_extra(COMMAND, False), platform=platform):
            return
        session = event.unified_msg_origin
        group_nickname, qq_nickname = self._extract_sender_names(event)
        message = self._message(event, components, nickname=group_nickname or qq_nickname)
        low_platform = platform.strip().lower()
        poke = parse_poke(event, components, message.bot_id) if low_platform == 'aiocqhttp' or 'qq' in low_platform else None
        poke_text = ''
        if poke is not None:
            if not config.get('poke_enabled', True) or not poke.is_bot:
                return
            sender = poke.sender_id or sender
            if sender != message.user_id:
                group_nickname, qq_nickname = '', ''
            poke_text = format_poke_event(poke, self.aliases, '')
            message = replace(message, user_id=sender, nickname=group_nickname or qq_nickname or poke.sender_name,
                              text=poke_text)
        state = self.proactive.store.sessions.get(session, {})
        runtime = self._private_runtimes.get(session)
        if runtime is None:
            runtime = self._private_runtimes[session] = self._restore_private_runtime(session, state)
        prev_ts = max(runtime.last_seen, runtime.last_bot_ts, state.get('last_human_ts', 0.0), state.get('last_bot_ts', 0.0))
        now_wall = time.time()
        now_dt = datetime.fromtimestamp(now_wall)
        runtime.user_id, runtime.nickname, runtime.platform = sender, message.nickname, platform
        runtime.last_seen = now_wall
        revision = runtime.revision
        display_name = self.aliases.display(sender, message.nickname) or sender
        if sender and sender != message.bot_id and low_platform != 'webchat':
            self._record_human_activity(session, now=now_wall, user_id=sender, is_private=True, platform=platform,
                                        target_name=display_name)
            if config.get('proactive_enabled') and sender in config.get('proactive_users', ()):
                store = self.proactive.store
                next_ts = schedule_next_private_ts(config, store.session_state(session), now=now_wall, reason='human')
                try:
                    store.set_next_proactive_ts(session, next_ts)
                except OSError:
                    logger.warning('[ChatRhythm 主动聊天] %s | 保存下次私聊主动时间失败', session, exc_info=True)

        def trace(outcome, *, detail='', preview=raw, batch_size=1, emotion='平静'):
            self._record_private_trace(session, sender, display_name, platform, preview, batch_size=batch_size,
                                       outcome=outcome, detail=detail, emotion=emotion,
                                       quiet=is_in_quiet_hours(now_dt, config))

        if runtime.paused:
            event.should_call_llm(True)
            trace('paused')
            return
        emoji_policy = config.get('emoji_policy') or ('ignore' if config.get('ignore_emoji', True) else 'normal')
        emoji_platform = 'qq' if low_platform == 'aiocqhttp' else low_platform
        if (poke is None and emoji_policy != 'normal' and is_qq_emoji(raw, components, emoji_platform)
                and media_only(message.text, components)):
            event.should_call_llm(True)
            if emoji_policy == 'ignore':
                trace('emoji_ignored', preview='[表情]')
            elif runtime.last_react_ts and now_wall - runtime.last_react_ts < config['emoji_react_cooldown']:
                trace('emoji_ignored', detail='cooldown', preview='[表情]')
            else:
                runtime.last_react_ts = now_wall  # Reserve the cooldown before platform I/O.
                reacted = await self._react_private_emoji(event, low_platform, config)
                if reacted:
                    self._record_private_bot_activity(session)
                trace('emoji_reacted' if reacted else 'emoji_ignored', preview='[表情]')
            return
        if not message.text.strip():
            return
        if sender and sender != message.bot_id and (poke is None or message.nickname != sender):
            self.aliases.record_seen(sender, message.nickname, group_nickname=group_nickname, qq_nickname=qq_nickname)
        self.store.remember(session, message)
        event.should_call_llm(True)
        done = batch = None
        emotion = '平静'
        try:
            if poke is not None:
                await self._reverse_private_poke(event, poke, message.bot_id, config.get('poke_reverse_probability', 0.5))
            while (active := self._private_active.get(session)) is not None and not self._closed:
                await active.wait()
            if runtime.paused or runtime.revision != revision:
                trace('paused' if runtime.paused else 'cancelled')
                return
            if self._closed or not self.config.data['private_chat']['enabled']:
                return
            conversation = await self.store.conversation(session)
            if runtime.paused or runtime.revision != revision:
                trace('paused' if runtime.paused else 'cancelled')
                return
            batch = await self.private.collect(
                session, message, components, config, raw=poke_text if poke is not None else raw,
                strong=poke is not None, conversation=conversation,
            )
            if batch is None:
                return
            while (active := self._private_active.get(session)) is not None and not self._closed:
                await active.wait()
            full_config = self.config.data
            private_cfg = full_config['private_chat']
            if runtime.paused or runtime.revision != revision:
                trace('paused' if runtime.paused else 'cancelled', preview=batch.raw, batch_size=len(batch.messages))
                return
            if self._closed or not private_cfg['enabled']:
                return
            done = self._private_active[session] = asyncio.Event()
            now = time.monotonic()
            if private_cfg.get('style_enabled', True) and full_config['style']['emotion_enabled']:
                emotion = track_private_emotion(batch.raw, full_config['style'])
                if emotion == '平静' and now - runtime.emotion_updated < 180:
                    emotion = runtime.emotion
                runtime.emotion, runtime.emotion_updated = emotion, now
            note = self.aliases.note(sender)
            private_prompt = batch.prompt
            if proactive_brief := self.proactive.store.format_topic_brief(session):
                private_prompt = f'{proactive_brief}\n\n{private_prompt}'
            time_cue = build_time_cue(now_wall, prev_ts, private_cfg)
            group_context_limit = private_cfg.get('share_group_context_limit', 10)
            if private_cfg.get('share_group_context', True) and group_context_limit > 0:
                group_blocks, latest_group_ts, _ = await self._collect_group_context_for_user(
                    sender, limit=group_context_limit, max_age_seconds=10800.0,
                )
                if group_blocks and (latest_group_ts > prev_ts or time_cue):
                    backdrop = '\n'.join(group_blocks)
                    private_prompt = ('[近期群聊背景（仅作参考，对方刚在群里参与过这些公开对话，自然知晓即可，不要生硬提及）]\n'
                                      f'{backdrop}\n\n{private_prompt}')
            conversation = conversation or await self.store.conversation(session, create=True)
            if self._closed or runtime.revision != revision:
                trace('paused' if runtime.paused else 'cancelled', preview=batch.raw, batch_size=len(batch.messages))
                return
            prun = PrivateRun(session, sender, full_config, private_prompt, emotion, note,
                              time_cue=time_cue,
                              quiet_cue=build_quiet_cue(now_dt, private_cfg), conversation=conversation, raw_text=batch.raw,
                              previous_assistant=self._private_history_tail(self.store.history(conversation)))
            event.set_extra(PRIVATE_RUN, prun)
            event.set_extra('enable_streaming', False)
            preview = batch.raw.replace('\n', ' / ')[:40]
            logger.info(f'[ChatRhythm 私聊] {display_name}: {preview} | 批={len(batch.messages)} -> 请求回复')
            yield ReplyBridge.request(event, batch.raw, conversation=conversation, components=batch.components)
            if prun.completed:
                await self._fix_private_segment_history(event, prun)
                trace('poke_replied' if poke is not None else 'replied', preview=batch.raw,
                      batch_size=len(batch.messages), emotion=emotion)
        except Exception as exc:
            trace('reply_error', detail=type(exc).__name__, preview=batch.raw if batch else raw,
                  batch_size=len(batch.messages) if batch else 1, emotion=emotion)
            logger.warning('[ChatRhythm] 私聊处理失败', exc_info=True)
        finally:
            if done is not None:
                if self._private_active.get(session) is done:
                    self._private_active.pop(session, None)
                done.set()

    @staticmethod
    def _event_has_user_voice(event) -> bool:
        try:
            messages = event.get_messages() if hasattr(event, 'get_messages') else None
            if messages and any(type(part).__name__ == 'Record' for part in messages):
                return True
            raw_chain = getattr(getattr(event, 'message_obj', None), 'message', None)
            if raw_chain and any(type(part).__name__ == 'Record' for part in raw_chain):
                return True
        except Exception:
            pass
        return False

    async def _prepare_voice_cue(self, event, active_cfg, *, is_private_hint=None) -> str:
        voice_cfg = (active_cfg or {}).get('voice', {})
        if not voice_cfg.get('enabled', False):
            return ''
        pre_decision = event.get_extra(VOICE_DECISION) if hasattr(event, 'get_extra') else None
        if pre_decision is None:
            if not await self.voice.is_service_available(voice_cfg):
                pre_decision = VoiceDecision(False, 'service_offline')
            else:
                platform = str(event.get_platform_name() or '') if hasattr(event, 'get_platform_name') else ''
                is_private = (
                    bool(event.is_private_chat()) if hasattr(event, 'is_private_chat')
                    else bool(is_private_hint)
                )
                session_key = getattr(event, 'unified_msg_origin', '') or ''
                pre_decision = self.voice.decide_turn(
                    session_key, is_private, platform, voice_cfg,
                    user_sent_voice=self._event_has_user_voice(event),
                )
            if hasattr(event, 'set_extra'):
                event.set_extra(VOICE_DECISION, pre_decision)
        if pre_decision.use_voice:
            return VOICE_MODE_CUE
        if pre_decision.allow_model_tag:
            return VOICE_MODEL_TRIGGER_CUE
        return ''

    @filter.on_llm_request(priority=-1)
    async def restore_request(self, event: AstrMessageEvent, req):
        run = event.get_extra(GROUP_RUN)
        if run is not None:
            voice_cue = await self._prepare_voice_cue(event, run.config, is_private_hint=False)
            ReplyBridge.restore_group(req, run.config, run.prompt, history=self.store.history(req.conversation),
                                      emotion=run.emotion, note=run.note, closing=run.closing, voice_cue=voice_cue)
            return
        prun = event.get_extra(PRIVATE_RUN)
        if prun is not None:
            voice_cue = await self._prepare_voice_cue(event, prun.config, is_private_hint=True)
            ReplyBridge.restore_private(req, prun.config, prun.prompt, emotion=prun.emotion, note=prun.note,
                                        time_cue=prun.time_cue, quiet_cue=prun.quiet_cue, voice_cue=voice_cue)
            return
        if (prompt := event.get_extra(PRIVATE_PROMPT)) is not None:
            req.prompt = prompt
        voice_cue = await self._prepare_voice_cue(event, self.config.data)
        if voice_cue and voice_cue not in (getattr(req, 'system_prompt', '') or ''):
            existing = (getattr(req, 'system_prompt', '') or '').strip()
            req.system_prompt = f'{existing}\n\n{voice_cue}' if existing else voice_cue

    @filter.on_llm_response(priority=-1)
    async def response_complete(self, event: AstrMessageEvent, response):
        is_final = (
            response.role == 'assistant' and not getattr(response, 'is_chunk', False)
            and not getattr(response, 'tools_call_name', ()) and not getattr(response, 'tools_call_ids', ())
        )
        if not is_final:
            return
        run = event.get_extra(GROUP_RUN)
        if run is not None:
            run.completed = True
        prun = event.get_extra(PRIVATE_RUN)
        if prun is not None and not prun.completed:
            prun.completed = True
            _, clean_reply = extract_voice_tag(getattr(response, 'completion_text', '') or '')
            prun.full_reply = clean_reply
            self._record_private_bot_activity(prun.session)
            if prun.full_reply.strip():
                self.store.remember_bot(prun.session, prun.full_reply)

    @staticmethod
    def _cleanup_meme_extras(event, *, clean_temp_files=False):
        event.set_extra('meme_manager_pending_images', None)
        event.set_extra('meme_manager_qq_reply_stickers', None)
        if clean_temp_files:
            temp_files = event.get_extra('meme_manager_temp_files') or ()
            if temp_files:
                event.set_extra('meme_manager_temp_files', None)
                for path in temp_files:
                    try:
                        if isinstance(path, str) and os.path.exists(path):
                            os.remove(path)
                    except OSError:
                        pass

    @staticmethod
    async def _set_typing(event, typing: bool):
        try:
            if event.get_platform_name().lower() != 'aiocqhttp':
                return
            sender = getattr(getattr(event, 'message_obj', None), 'sender', None)
            user_id = getattr(sender, 'user_id', None)
            if not user_id:
                return
            await event.bot.api.call_action('set_input_status', user_id=user_id, event_type=1 if typing else 0)
        except Exception:
            pass

    @staticmethod
    def _make_plain_and_chain(text, sample_plain=None):
        try:
            from astrbot.api.message_components import Plain as AstrPlain
            from astrbot.core.message.message_event_result import MessageChain

            plain = AstrPlain(text)
            return plain, MessageChain([plain])
        except Exception:
            plain = type(sample_plain)(text) if sample_plain is not None else type('Plain', (), {'text': text})()
            return plain, [plain]

    @filter.on_decorating_result(priority=10)
    async def decorate(self, event: AstrMessageEvent):
        result = event.get_result()
        if not result or not result.is_llm_result() or not result.chain:
            return
        plain_parts = [part for part in result.chain if type(part).__name__ == 'Plain']
        raw_plain = ''.join(part.text for part in plain_parts).strip()
        has_voice_tag, stripped_plain = extract_voice_tag(raw_plain)
        if has_voice_tag and hasattr(event, 'set_extra'):
            event.set_extra(VOICE_TAG_SEEN, True)
        if stripped_plain != raw_plain and plain_parts:
            plain_parts[0].text = stripped_plain
            for extra_plain in plain_parts[1:]:
                extra_plain.text = ''
            raw_plain = stripped_plain
        pre_decision = event.get_extra(VOICE_DECISION) if hasattr(event, 'get_extra') else None
        will_voice = bool(
            pre_decision is not None and (
                pre_decision.use_voice or (has_voice_tag and pre_decision.allow_model_tag)
            )
        )
        run = event.get_extra(GROUP_RUN)
        if run is not None and run.completed:
            run.send_before = getattr(event, '_has_send_oper', False)
            seg_cfg = run.config.get('segment', {})
            will_segment = bool(seg_cfg.get('enabled') and raw_plain and len(segment_text(raw_plain, seg_cfg)) > 1)
            style_cfg = {**run.config['style'], 'typo_enabled': False} if will_voice else run.config['style']
            run.text, duplicate = await self.post.decorate(
                result.chain, style_cfg, run.runtime.recent, skip_typing_delay=(will_segment or will_voice),
            )
            run.decorated = True
            run.non_text = tuple(part for part in result.chain if type(part).__name__ != 'Plain')
            if duplicate:
                run.trace.reason = 'similar_reply'
                if not run.text.strip():
                    self._cleanup_meme_extras(event, clean_temp_files=not result.chain)
            return
        prun = event.get_extra(PRIVATE_RUN)
        if prun is not None and prun.completed and prun.config['private_chat'].get('style_enabled', True):
            seg_cfg = prun.config.get('segment', {})
            will_segment = bool(
                seg_cfg.get('enabled') and seg_cfg.get('scope', 'all') == 'all'
                and raw_plain and len(segment_text(raw_plain, seg_cfg)) > 1
            )
            style_cfg = {**prun.config['style'], 'dedupe_enabled': False}
            if will_voice:
                style_cfg['typo_enabled'] = False
            prun.text, _ = await self.post.decorate(
                result.chain, style_cfg, (), skip_typing_delay=(will_segment or will_voice),
            )
            prun.full_reply = prun.text
            prun.decorated = True
            prun.non_text = tuple(part for part in result.chain if type(part).__name__ != 'Plain')

    @staticmethod
    def _make_record_and_chain(audio_path):
        try:
            from astrbot.api.message_components import Record as AstrRecord
            from astrbot.core.message.message_event_result import MessageChain

            record = AstrRecord.fromFileSystem(str(audio_path))
            return record, MessageChain([record])
        except Exception:
            record = type('Record', (), {'file': str(audio_path), 'path': str(audio_path)})()
            return record, [record]

    def voice_known_sessions(self):
        sessions = {}
        for session, state in self.proactive.store.sessions.items():
            is_private = bool(state.get('is_private'))
            label = state.get('target_name') or state.get('user_id') or state.get('group_id') or session
            sessions[session] = {
                'session_key': session,
                'label': f'{"私聊" if is_private else "群聊"} · {label}',
                'is_private': is_private,
                'platform': state.get('platform', ''),
            }
        for session, runtime in self.groups.items():
            if session not in sessions:
                sessions[session] = {
                    'session_key': session,
                    'label': f'群聊 · {runtime.group_id or session}',
                    'is_private': False,
                    'platform': runtime.platform or '',
                }
        for session, prt in self._private_runtimes.items():
            if session not in sessions:
                alias = self.aliases.display(prt.user_id, prt.nickname) if prt.user_id else prt.nickname
                sessions[session] = {
                    'session_key': session,
                    'label': f'私聊 · {alias or prt.user_id or session}',
                    'is_private': True,
                    'platform': prt.platform or '',
                }
        return list(sessions.values())

    async def voice_status_snapshot(self):
        voice_cfg = self.config.data['voice']
        health = await self.voice.check_health(voice_cfg)
        service_online = bool(health.get('online'))
        snapshot = self.voice.status_snapshot(voice_cfg)
        known = self.voice_known_sessions()
        now = time.time()
        probabilities = []
        for item in known:
            prob = self.voice.evaluate_probability(
                item['session_key'], item['is_private'], item.get('platform', ''), voice_cfg,
                now=now, service_online=service_online,
            )
            probabilities.append({**prob, 'label': item['label'], 'is_private': item['is_private'],
                                  'platform': item.get('platform', '')})
        probabilities.sort(key=lambda p: (
            0 if p['phase'] == 'active' else 1 if p['phase'] == 'idle' else 2 if p['phase'] == 'cooldown' else 3,
            -p['probability'], p['label'],
        ))
        return {
            'health': health,
            'sessions': known,
            'probabilities': probabilities,
            **snapshot,
        }

    @filter.on_decorating_result(priority=2)
    async def segment_reply(self, event: AstrMessageEvent):
        if self._closed:
            return
        result = event.get_result()
        if not result or not result.chain or not result.is_llm_result():
            return
        if hasattr(event, 'is_stopped') and event.is_stopped():
            return
        platform = str(event.get_platform_name() or '')
        run = event.get_extra(GROUP_RUN)
        prun = event.get_extra(PRIVATE_RUN)
        active_cfg = run.config if run is not None else prun.config if prun is not None else self.config.data
        plain_parts = [part for part in result.chain if type(part).__name__ == 'Plain']
        non_text = [part for part in result.chain if type(part).__name__ != 'Plain']
        raw_text = ''.join(part.text for part in plain_parts).strip()

        extracted_tag, stripped_raw = extract_voice_tag(raw_text)
        has_voice_tag = bool(event.get_extra(VOICE_TAG_SEEN)) or extracted_tag
        if stripped_raw != raw_text:
            raw_text = stripped_raw
            if plain_parts:
                plain_parts[0].text = raw_text
                for extra_plain in plain_parts[1:]:
                    extra_plain.text = ''
            if run is not None and run.text:
                _, run.text = extract_voice_tag(run.text)
            if prun is not None:
                if prun.text:
                    _, prun.text = extract_voice_tag(prun.text)
                if prun.full_reply:
                    _, prun.full_reply = extract_voice_tag(prun.full_reply)

        voice_cfg = active_cfg.get('voice', {})
        has_existing_record = any(type(part).__name__ == 'Record' for part in non_text)
        if raw_text and voice_cfg.get('enabled', False) and not has_existing_record:
            is_private = (
                bool(event.is_private_chat()) if hasattr(event, 'is_private_chat')
                else (prun is not None and run is None)
            )
            session_key = getattr(event, 'unified_msg_origin', '') or ''
            target_name = ''
            if session_key in self.proactive.store.sessions:
                target_name = self.proactive.store.sessions[session_key].get('target_name', '')
            if not target_name and prun is not None:
                target_name = self.aliases.display(prun.user_id, getattr(event, 'get_sender_name', lambda: '')() or prun.user_id)
            elif not target_name and run is not None:
                target_name = run.runtime.group_id or session_key
            pre_decision = event.get_extra(VOICE_DECISION)
            voice_reason = ''
            if pre_decision is not None:
                decision = pre_decision
                if decision.reason == 'service_offline':
                    use_voice_now = False
                    synth_text = raw_text
                elif decision.use_voice:
                    eligible_text, _ = self.voice.is_eligible_text(raw_text, voice_cfg)
                    if eligible_text:
                        self.voice.commit_sent(decision.window_key)
                        use_voice_now = True
                        voice_reason = decision.reason
                        synth_text = clean_voice_text(
                            raw_text,
                            strip_stage_directions=bool(voice_cfg.get('strip_stage_directions', True)),
                        ) or raw_text
                    else:
                        use_voice_now = False
                        synth_text = raw_text
                elif has_voice_tag and decision.allow_model_tag:
                    eligible_text, _ = self.voice.is_eligible_text(raw_text, voice_cfg)
                    if eligible_text:
                        self.voice.mark_model_triggered(decision.window_key)
                        self.voice.commit_sent(decision.window_key)
                        use_voice_now = True
                        voice_reason = 'model_trigger'
                        synth_text = clean_voice_text(
                            raw_text,
                            strip_stage_directions=bool(voice_cfg.get('strip_stage_directions', True)),
                        ) or raw_text
                    else:
                        use_voice_now = False
                        synth_text = raw_text
                else:
                    use_voice_now = False
                    synth_text = raw_text
            else:
                if has_voice_tag and self.voice.can_model_trigger(session_key, is_private, platform, voice_cfg):
                    eligible_text, _ = self.voice.is_eligible_text(raw_text, voice_cfg)
                    wkey = self.voice.window_key_for(session_key, voice_cfg)
                    decision = VoiceDecision(eligible_text, 'model_trigger', window_key=wkey)
                    if eligible_text:
                        self.voice.mark_model_triggered(wkey)
                        self.voice.commit_sent(wkey)
                        use_voice_now = True
                        voice_reason = 'model_trigger'
                        synth_text = clean_voice_text(
                            raw_text,
                            strip_stage_directions=bool(voice_cfg.get('strip_stage_directions', True)),
                        ) or raw_text
                    else:
                        use_voice_now = False
                        synth_text = raw_text
                else:
                    decision = self.voice.decide(
                        session_key, raw_text, is_private, platform, voice_cfg,
                        user_sent_voice=self._event_has_user_voice(event),
                    )
                    use_voice_now = decision.use_voice
                    voice_reason = decision.reason
                    synth_text = decision.cleaned_text or raw_text
            if use_voice_now:
                t_synth = time.monotonic()
                try:
                    audio_path = await self.voice.synthesize(synth_text, voice_cfg)
                except Exception as exc:
                    self.voice.rollback_sent(decision.window_key)
                    self.voice.record_event(
                        session_key, target_name=target_name, is_private=is_private, source='reply',
                        status='fallback', reason=voice_reason or decision.reason, text=synth_text,
                        error=str(exc) or type(exc).__name__,
                    )
                    logger.warning('[ChatRhythm 语音模式] %s | 合成失败，静默降级回原文字流程: %s', session_key, exc)
                else:
                    elapsed_ms = round((time.monotonic() - t_synth) * 1000.0, 1)
                    size_bytes = audio_path.stat().st_size if audio_path.exists() else 0
                    audio_file = audio_path.name
                    record_comp, record_chain = self._make_record_and_chain(audio_path)
                    also_text = bool(voice_cfg.get('also_send_text', False))
                    if also_text or non_text:
                        # QQ/OneBot does not allow Record mixed with Plain/Image in one packet:
                        # send pure Record first, then let the trailing attachments/text follow cleanly.
                        try:
                            await event.send(record_chain)
                            result.chain[:] = [*plain_parts, *non_text] if also_text else [*non_text]
                        except Exception as exc:
                            self.voice.rollback_sent(decision.window_key)
                            self.voice.record_event(
                                session_key, target_name=target_name, is_private=is_private, source='reply',
                                status='fallback', reason=voice_reason or decision.reason, text=synth_text,
                                elapsed_ms=elapsed_ms, size_bytes=size_bytes,
                                error=str(exc) or type(exc).__name__, audio_file=audio_file,
                            )
                            logger.warning('[ChatRhythm 语音模式] %s | 语音分包发送失败，降级回文字: %s', session_key, exc)
                            record_comp = None
                    else:
                        result.chain[:] = [record_comp]
                    if record_comp is not None:
                        if run is not None:
                            run.voice_sent = True
                        if prun is not None:
                            prun.voice_sent = True
                            prun.full_reply = prun.full_reply or raw_text
                        self.voice.record_event(
                            session_key, target_name=target_name, is_private=is_private, source='reply',
                            status='sent', reason=voice_reason or decision.reason, text=synth_text,
                            elapsed_ms=elapsed_ms, size_bytes=size_bytes, audio_file=audio_file,
                        )
                        logger.info('[ChatRhythm 语音模式] %s | 已转为语音发送（%s）', session_key, voice_reason or decision.reason)
                        return

        seg_cfg = active_cfg.get('segment', {})
        if not seg_cfg.get('enabled', False):
            return
        if seg_cfg.get('scope', 'all') == 'group_only' and run is None:
            return
        if not raw_text:
            return
        segments = segment_text(raw_text, seg_cfg)
        if len(segments) <= 1:
            return
        sample_plain = plain_parts[0] if plain_parts else None
        try:
            await self._set_typing(event, True)
            for idx, seg in enumerate(segments[:-1]):
                if idx > 0:
                    await self._set_typing(event, True)
                    await asyncio.sleep(calculate_delay(segments[idx - 1], seg, seg_cfg))
                _, msg_chain = self._make_plain_and_chain(seg, sample_plain)
                await event.send(msg_chain)
                await self._set_typing(event, False)
            await self._set_typing(event, True)
            await asyncio.sleep(calculate_delay(segments[-2], segments[-1], seg_cfg))
            await self._set_typing(event, False)
            last_plain, _ = self._make_plain_and_chain(segments[-1], sample_plain)
            result.chain[:] = [last_plain, *non_text]
            if run is not None:
                run.segmented = True
                run.segments = tuple(segments)
            if prun is not None:
                prun.segmented = True
                prun.segments = tuple(segments)
                prun.full_reply = raw_text
                prun.segment_tail = segments[-1]
            logger.info(f'[ChatRhythm {"私聊" if prun is not None else "群聊"}] 智能分段发送完成，共 {len(segments)} 段')
        except Exception:
            await self._set_typing(event, False)
            logger.warning('[ChatRhythm] 内置分段发送异常，保留原消息链', exc_info=True)

    @filter.on_decorating_result(priority=-1)
    async def retain_segmented_attachments(self, event: AstrMessageEvent):
        run = event.get_extra(GROUP_RUN)
        result = event.get_result()
        if (run is not None and run.decorated and run.text.strip() and result is not None and not result.chain
                and not event.is_stopped() and getattr(event, '_has_send_oper', False)):
            # The local segmenter sends text itself and replaces the result with an empty chain.
            run.segmented = True
            result.chain.extend(run.non_text)

    @filter.after_message_sent()
    async def after_sent(self, event: AstrMessageEvent):
        run = event.get_extra(GROUP_RUN)
        result = event.get_result()
        if (run is not None and run.completed and run.decorated and result is not None and result.is_llm_result()
                and getattr(event, '_has_send_oper', False)):
            text = run.text if run.segmented else result.get_plain_text() or run.text
            await self._commit(event, run, text)
        if (prun := event.get_extra(PRIVATE_RUN)) is not None:
            await self._fix_private_segment_history(event, prun)

    @staticmethod
    def _private_history_tail(history):
        if history and isinstance(entry := history[-1], dict) and entry.get('role') == 'assistant':
            return len(history), ContextStore._text(entry.get('content'))
        return ()

    async def _fix_private_segment_history(self, event, prun):
        if not (prun.completed and (prun.segmented or prun.voice_sent)
                and not prun.committed_segment_fix and prun.conversation is not None):
            return
        full_reply = (prun.full_reply or prun.text).strip()
        result = event.get_result()
        tail = prun.segment_tail or (result.get_plain_text().strip() if result is not None else '')
        if not full_reply:
            return
        if not prun.voice_sent and (not tail or full_reply == tail):
            return
        try:
            # AstrBot owns the private turn. Repair only the persisted tail, not the native user message or other turns.
            updated_history = None

            def mutate(_current, history):
                nonlocal updated_history
                saved = self._private_history_tail(history)
                if not saved or saved == prun.previous_assistant:
                    return None
                if prun.voice_sent:
                    if saved[1].strip() and saved[1].strip() == full_reply:
                        return None
                    if saved[1].strip() and saved[1].strip() not in {'[语音]', '[Record]', '[audio]'}:
                        return None
                elif saved[1] != tail.strip():
                    return None
                content = history[-1].get('content')
                if isinstance(content, list):
                    parts = []
                    inserted = False
                    for part in content:
                        if (isinstance(part, dict) and part.get('type') in {'text', 'input_text', 'output_text'}
                                and isinstance(part.get('text'), str)):
                            if not inserted:
                                parts.append(dict(part, text=full_reply))
                                inserted = True
                        else:
                            parts.append(part)
                    content = parts
                else:
                    content = full_reply
                history[-1] = dict(history[-1], content=content)
                updated_history = history
                return history

            current, wrote = await self.store.update_history(prun.session, prun.conversation.cid, mutate)
            if wrote and updated_history is not None:
                prun.committed_segment_fix = True
                for conversation in (current, prun.conversation):
                    if conversation is not None:
                        conversation.history = (
                            json.dumps(updated_history, ensure_ascii=False)
                            if isinstance(conversation.history, str)
                            else updated_history
                        )
        except Exception:
            prun.committed_segment_fix = False
            logger.warning('[ChatRhythm 私聊] 修复分段对话历史失败', exc_info=True)

    async def _commit(self, event, run, text):
        if run.committed or run.revision != run.runtime.revision or self._closed:
            return
        text = text.strip()
        result = event.get_result()
        if not text and (result is None or not result.chain):
            return
        run.committed = True
        runtime = run.runtime
        self._remember_group_turn(event.unified_msg_origin, runtime.group_id,
                                  TurnItem('assistant', '', '你', text or '[媒体回复]', time.time()))
        messages = run.pending if run.cache_revision == runtime.cache_revision else run.current
        try:
            recorded = await self.store.promote(event.unified_msg_origin, run.conversation, messages,
                                                text or '[媒体回复]', runtime.group_id,
                                                through=run.current[-1].arrival_seq,
                                                segment_text=text if run.segmented else '',
                                                segment_user=event.get_message_str(),
                                                base_history=run.base_history,
                                                run_prompt=run.prompt)
        except Exception:
            recorded = False
            logger.warning('[ChatRhythm] 写入官方对话历史失败，保留待同步消息', exc_info=True)
        now = time.monotonic()
        if text:
            runtime.recent.append(text)
        self.probability.sent(runtime.rhythm, now, run.config['rhythm'])
        runtime.emotion = run.emotion
        runtime.emotion_updated = now
        run.trace.outcome = 'replied' if recorded else 'replied_history_pending'

    def group_action(self, identifier, action):
        sessions = {key: group for key, group in self.groups.items() if key == identifier}
        if not sessions:
            sessions = {key: group for key, group in self.groups.items() if group.group_id == identifier}
        if not sessions:
            raise LookupError('未发现该群')
        if action not in {'pause', 'resume', 'clear_cache', 'reset'}:
            raise ValueError('未知群操作')
        for key, group in sessions.items():
            if action in {'pause', 'resume'}:
                group.paused = action == 'pause'
                if group.paused:
                    group.revision += 1
            else:
                self.store.clear(key)
                group.cache_revision += 1
            if action == 'reset':
                group.revision += 1
                group.paused = False
                group.rhythm = RhythmState()
                group.recent.clear()
                group.emotion = '平静'
                group.emotion_updated = 0.0
                group.probability = None
            self.merger.flush(key)
        return {key: self.group_status(key, group) for key, group in sessions.items()}

    def group_status(self, session, group):
        now = time.monotonic()
        config = self.config.data
        rhythm = group.rhythm
        current = self.probability.evaluate(rhythm, '', now, config['rhythm'])
        return {'session': session, 'group_id': group.group_id, 'platform': group.platform,
                'platform_id': group.platform_id, 'last_seen': group.last_seen, 'paused': group.paused,
                'in_flight': group.active is not None, 'probability': group.probability,
                'current_probability': asdict(current), 'silence_seconds': current.silence_seconds,
                'density_count': current.density_count, 'fatigue_level': current.fatigue_level,
                'after_turns_left': current.after_turns_left,
                'emotion': group.emotion if config['style']['emotion_enabled'] and now - group.emotion_updated < 60 else '平静',
                'cached': len(self.store.pending(session, config['general'], now))}

    @filter.command('cr_reset')
    async def reset_command(self, event: AstrMessageEvent):
        try:
            self.group_action(event.unified_msg_origin, 'reset')
        except LookupError:
            yield event.plain_result('当前会话没有群聊节奏运行状态。')
        else:
            yield event.plain_result('已重置当前群的群聊节奏状态和待同步缓存。')
        event.stop_event()

    @filter.command('cr_status')
    async def status_command(self, event: AstrMessageEvent):
        group = self.groups.get(event.unified_msg_origin)
        if group is None:
            yield event.plain_result('当前会话没有群聊节奏运行状态。')
        else:
            status = self.group_status(event.unified_msg_origin, group)
            state = '已暂停' if status['paused'] else '运行中'
            yield event.plain_result(f'群聊节奏{state}｜缓存 {status["cached"]} 条｜情绪 {status["emotion"]}')
        event.stop_event()
