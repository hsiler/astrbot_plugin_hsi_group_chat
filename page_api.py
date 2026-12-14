"""Native AstrBot Plugin View API for the group chat console."""

import base64
import math
import time
from collections import deque
from dataclasses import asdict
from datetime import datetime
from functools import wraps

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request

from .core.config import Config, SCHEMA
from .core.decision_ai import build_decision_prompt
from .core.probability_engine import RhythmState
from .core.reply_bridge import build_group_prompt, preview_private_prompt, preview_reply_prompt

PREFIX = '/astrbot_plugin_hsi_group_chat'


def _endpoint(handler):
    @wraps(handler)
    async def handle(self):
        try:
            return json_response(await handler(self))
        except (ValueError, OverflowError) as exc:
            return error_response(str(exc), status_code=400)
        except LookupError as exc:
            return error_response(str(exc), status_code=404)
        except OSError:
            logger.exception('[ChatRhythm] 控制台读写失败')
            return error_response('读取或保存失败，请查看 AstrBot 日志', status_code=500)
    return handle


async def _payload():
    data = await request.json(default={})
    if not isinstance(data, dict):
        raise ValueError('请求体必须是 JSON 对象')
    return data


def _read(data, key, default, valid):
    value = data.get(key, default)
    if not valid(value):
        raise ValueError(f'{key} 格式或范围无效')
    return value


def _text(data, key, default=''):
    return _read(data, key, default, lambda value: isinstance(value, str))


def _flag(data, key, default=False):
    return _read(data, key, default, lambda value: isinstance(value, bool))


def _strings(data, key, default=None):
    return _read(data, key, [] if default is None else default, lambda value: (
        isinstance(value, list) and all(isinstance(item, str) for item in value)
    ))


def _number(value):
    return type(value) in (int, float) and 0 <= value < math.inf


def _seconds(data, key, default=0.0):
    return _read(data, key, default, _number)


def _count(data, key, default=0):
    return _read(data, key, default, lambda value: type(value) is int and value >= 0)


def _timestamps(data, key, now, *, default_count=0):
    ages = _read(data, key, [0] * default_count, lambda value: (
        isinstance(value, list) and len(value) <= 10_000 and all(_number(age) for age in value)
    ))
    return deque(now - age for age in sorted(ages, reverse=True))


def _prompt_preview(prompt):
    # A rough estimate for mixed Chinese and ASCII text without a provider tokenizer.
    ascii_count = sum(char.isascii() for char in prompt)
    return {'prompt': prompt, 'chars': len(prompt),
            'estimated_tokens': len(prompt) - ascii_count + math.ceil(ascii_count / 4)}


def _providers(context):
    try:
        providers = context.get_all_providers()
    except Exception:
        providers = None
    if providers is None:
        manager = getattr(context, 'provider_manager', None)
        providers = getattr(manager, 'provider_insts', None)
    result = {}
    for provider in providers or ():
        try:
            meta = provider.meta()
            if meta.id:
                result[meta.id] = {'id': meta.id, 'model': meta.model, 'type': meta.type}
        except Exception:
            # A provider may be unavailable while AstrBot reloads its configuration.
            continue
    return list(result.values())


def _personas(context):
    manager = getattr(context, 'persona_manager', None) or getattr(context, 'persona_mgr', None)
    if manager is None:
        return []
    result = {}
    for item in getattr(manager, 'personas_v3', None) or ():
        name = (item.get('name') if isinstance(item, dict) else getattr(item, 'name', '')) or ''
        name = str(name).strip()
        if name and name != '[%None]':
            result[name] = {'id': name, 'name': name}
    return list(result.values())


def _segment_conflicts(context):
    conflicts = []
    try:
        cfg = context.get_config() if callable(getattr(context, 'get_config', None)) else getattr(context, '_config', None)
        if isinstance(cfg, dict):
            seg = (cfg.get('platform_settings') or {}).get('segmented_reply') or {}
            if seg.get('enable'):
                conflicts.append('AstrBot 自带分段回复')
    except Exception:
        pass
    for name, title in (
        ('astrbot_plugin_custome_segment_reply', '外部插件 custome_segment_reply'),
        ('astrbot_plugin_smart_segment_reply', '外部插件 smart_segment_reply'),
    ):
        try:
            star = context.get_registered_star(name) if callable(getattr(context, 'get_registered_star', None)) else None
            if star is not None and getattr(star, 'activated', True):
                conflicts.append(title)
        except Exception:
            pass
    return conflicts


class GroupChatPageApi:
    def __init__(self, plugin):
        self.plugin = plugin

    def _preview_config(self, data):
        current = self.plugin.config.data
        return Config(current).update(data['config']) if 'config' in data else current

    @_endpoint
    async def status(self):
        plugin = self.plugin
        config = plugin.config.data
        store = plugin.proactive.store
        for session, state in store.sessions.items():
            if not state.get('is_private') and session not in plugin.groups:
                plugin.ensure_group_runtime(session, state)
        today = datetime.now().date().isoformat()
        private_ids = set(getattr(plugin, '_private_runtimes', ())) | {
            session for session, state in store.sessions.items() if state.get('is_private')
        }
        summary = {
            'private_sessions': len(private_ids),
            'group_today_total': store.group_daily_count(today),
            'private_today_total': store.private_daily_count(today),
            'proactive_enabled': bool(config['proactive']['enabled']),
            'scout_enabled': bool(config['proactive'].get('scout_provider_id', '').strip()),
            'private_proactive_enabled': bool(config['private_chat'].get('proactive_enabled', False)),
        }
        groups = {session: plugin.group_status(session, group) for session, group in plugin.groups.items()}
        discovered = [
            {key: group[key] for key in ('session', 'group_id', 'platform', 'platform_id', 'last_seen')}
            for group in sorted(groups.values(), key=lambda group: group['last_seen'], reverse=True)
        ]
        return {'groups': groups, 'discovered_groups': discovered, 'providers': _providers(plugin.context),
                'summary': summary, 'personas': _personas(plugin.context),
                'segment_conflicts': _segment_conflicts(plugin.context),
                'config': {'enabled': config['general']['enabled'], 'group_allowlist': config['general']['group_allowlist'],
                           'base_probability': config['rhythm']['base_probability'],
                           'decision_provider_id': config['rhythm']['decision_provider_id'],
                           'smart_enabled': config['filters']['smart_enabled'],
                           'segment_enabled': config['segment']['enabled'],
                           'private_chat_enabled': config['private_chat']['enabled']}}

    @_endpoint
    async def traces(self):
        return {'traces': self.plugin.decision.snapshot()[:50]}

    @_endpoint
    async def get_config(self):
        schema = self.plugin.config.schema
        return {'config': self.plugin.config.data, 'schema': schema}

    @_endpoint
    async def update_config(self):
        return {'config': self.plugin.config.update(await _payload())}

    @_endpoint
    async def simulate_probability(self):
        data = await _payload()
        config = self._preview_config(data)['rhythm']
        now = time.monotonic()
        turns = _count(data, 'after_turns_left')
        streak = _count(data, 'fatigue_streak')
        density = _count(data, 'density_count')
        if density > 10_000 or ('density_count' in data and 'reply_ages' in data):
            raise ValueError('density_count 须在 0 至 10000 之间，并与 reply_ages 二选一')
        replies = _timestamps(data, 'reply_ages', now, default_count=density)
        arrivals = _timestamps(data, 'arrival_ages', now)
        last_reply = replies[-1] if replies else now if turns or streak else None
        if 'last_reply_age' in data:
            last_reply = now - _seconds(data, 'last_reply_age')
        silence = _seconds(data, 'silence_seconds')
        state = RhythmState(
            last_reply=last_reply,
            last_candidate=now - _seconds(data, 'candidate_age') if 'candidate_age' in data else None,
            after_turns_left=turns, streak=streak,
            silence_until=now + silence,
            silence_left=_count(data, 'silence_messages', config['silence_messages'] if silence else 0),
            refusal_until=now + _seconds(data, 'refusal_seconds'),
            arrivals=arrivals, replies=replies,
        )
        breakdown = self.plugin.probability.evaluate(
            state, _text(data, 'text'), now, config,
            multiplier=_seconds(data, 'multiplier', 1.0), strong=_flag(data, 'strong'),
        )
        return {'breakdown': asdict(breakdown)}

    @_endpoint
    async def aliases(self):
        manager = self.plugin.aliases
        snapshot = manager.snapshot()
        unaliased = [
            {**member, 'user_id': uid} for uid, member in snapshot['seen_members'].items()
            if manager.find(uid) is None
        ]
        unaliased.sort(key=lambda member: member['last_seen'], reverse=True)
        return {'aliases': snapshot['aliases'], 'unaliased_members': unaliased}

    @_endpoint
    async def upsert_alias(self):
        record = await _payload()
        allowed = {'key', 'user_id', 'alias', 'alt_aliases', 'nicknames', 'group_nicknames', 'qq_nicknames',
                   'note', 'group_overrides'}
        if not record or record.keys() - allowed:
            raise ValueError('别名记录为空或包含未知字段')
        return {'alias': self.plugin.aliases.upsert_alias(record)}

    @_endpoint
    async def delete_alias(self):
        data = await _payload()
        deleted = self.plugin.aliases.delete_alias(_text(data, 'user_id'), key=_text(data, 'key'))
        if not deleted:
            raise LookupError('找不到该别名记录')
        return {'deleted': True}

    @_endpoint
    async def reset_presets(self):
        return {'aliases': self.plugin.aliases.reset_presets()}

    @_endpoint
    async def export_livingmemory(self):
        platform = request.query.get('platform', 'qq_official')
        return {'platform': platform, 'identity_aliases': self.plugin.aliases.export_livingmemory(platform)}

    @_endpoint
    async def group_action(self):
        data = await _payload()
        session = _text(data, 'session').strip()
        identifier = session or _text(data, 'group_id').strip()
        if not identifier:
            raise ValueError('请提供 session 或 group_id')
        groups = self.plugin.groups
        if identifier not in groups:
            if session:
                raise LookupError('未发现该会话')
            matches = [key for key, group in groups.items() if group.group_id == identifier]
            if len(matches) > 1:
                raise ValueError('有多个群使用该 group_id，请提供 session')
            if matches:
                identifier = matches[0]
        return {'groups': self.plugin.group_action(identifier, _text(data, 'action').strip())}

    @_endpoint
    async def preview_prompts(self):
        data = await _payload()
        config = self._preview_config(data)
        history = _strings(data, 'history', ['08:50 Alice(Alice_01) 说：梦到回去上课了', '08:51 你 说：梦到考数学了吗'])
        current = _strings(data, 'current')
        latest = _text(data, 'latest', current[-1] if current else '08:53 Bob(Bob_02) 说：你们中午吃什么')
        if not current:
            current = [latest]
        latest_speaker = _text(data, 'latest_speaker')
        dialogue_cue = _text(data, 'dialogue_cue')
        recent = _read(data, 'recent', [], lambda value: (
            isinstance(value, list) and all(isinstance(item, bool) for item in value)
        ))
        fatigue = _read(data, 'fatigue_level', 'none', lambda value: value in ('none', 'light', 'medium', 'heavy'))
        decision = build_decision_prompt(
            config, [*history, *current[:-1]], latest, recent=recent,
            interest_hits=_strings(data, 'interest_hits'), fatigue_level=fatigue, streak=_count(data, 'fatigue_streak'),
            latest_speaker=latest_speaker, dialogue_cue=dialogue_cue,
        )
        limit = config['general']['reply_context_limit']
        reply_user = build_group_prompt(
            history[-limit:] if limit else [], current, latest=latest,
            latest_speaker=latest_speaker, dialogue_cue=dialogue_cue,
        )
        reply_system = preview_reply_prompt(config, _text(data, 'existing'), emotion=_text(data, 'emotion', '平静'),
                                            note=_text(data, 'note'), closing=_flag(data, 'closing'))
        private_system = preview_private_prompt(config, _text(data, 'existing'), emotion=_text(data, 'emotion', '平静'),
                                                note=_text(data, 'note'), time_cue=_text(data, 'time_cue'),
                                                quiet_cue=_text(data, 'quiet_cue'))
        return {'decision': _prompt_preview(decision), 'reply_system': _prompt_preview(reply_system),
                'reply_user': _prompt_preview(reply_user), 'private_system': _prompt_preview(private_system)}

    @_endpoint
    async def private_status(self):
        snapshot = self.plugin.private_snapshot()
        snapshot['proactive_records'] = snapshot['proactive_records'][:10]
        return snapshot

    @_endpoint
    async def private_action(self):
        data = await _payload()
        session = _text(data, 'session').strip()
        if not session:
            raise ValueError('请提供 session')
        action = _text(data, 'action').strip()
        if action not in {'pause', 'resume', 'reset'}:
            raise ValueError('未知私聊操作')
        self.plugin.private_action(session, action)
        return {'session': session, 'status': self.plugin.private_snapshot()}

    @_endpoint
    async def proactive_status(self):
        return self.plugin.proactive_snapshot()

    @_endpoint
    async def proactive_trigger(self):
        data = await _payload()
        session = _text(data, 'session').strip()
        if not session:
            raise ValueError('请提供 session')
        dry_run = _flag(data, 'dry_run', False)
        force = _flag(data, 'force', True)
        result = await self.plugin.trigger_proactive(session, dry_run=dry_run, force=force)
        return {'result': result, 'status': self.plugin.proactive_snapshot()}

    @_endpoint
    async def voice_status(self):
        return await self.plugin.voice_status_snapshot()

    @_endpoint
    async def voice_window(self):
        data = await _payload()
        action = _text(data, 'action', 'activate').strip()
        if action not in {'activate', 'deactivate'}:
            raise ValueError('action 须为 activate 或 deactivate')
        session_key = _text(data, 'session_key', 'global').strip() or 'global'
        if action == 'activate':
            minutes = _seconds(data, 'minutes', 15.0)
            if minutes <= 0 or minutes > 480:
                raise ValueError('minutes 须在 1 至 480 之间')
            self.plugin.voice.activate_window(session_key, minutes, manual=True)
        else:
            self.plugin.voice.deactivate_window(session_key)
        return {'action': action, 'session_key': session_key, 'status': await self.plugin.voice_status_snapshot()}

    @_endpoint
    async def voice_test(self):
        data = await _payload()
        text = _text(data, 'text').strip()
        if not text:
            raise ValueError('请输入测试台词')
        if len(text) > 500:
            raise ValueError('测试台词请控制在 500 字以内')
        voice_cfg = self.plugin.config.data['voice']
        try:
            audio, mime_type, elapsed_ms = await self.plugin.voice.synthesize_bytes(text, voice_cfg)
        except Exception as exc:
            return {'ok': False, 'error': str(exc) or type(exc).__name__}
        return {
            'ok': True,
            'mime_type': mime_type,
            'audio_base64': base64.b64encode(audio).decode('ascii'),
            'size_bytes': len(audio),
            'elapsed_ms': elapsed_ms,
        }

    @_endpoint
    async def voice_audio(self):
        filename = str(request.query.get('file', '') or '').strip()
        if not filename:
            raise ValueError('请提供 file 参数')
        audio, mime_type = self.plugin.voice.read_temp_audio(filename)
        return {
            'ok': True,
            'file': filename,
            'mime_type': mime_type,
            'audio_base64': base64.b64encode(audio).decode('ascii'),
            'size_bytes': len(audio),
        }


def register_pages(plugin):
    api = GroupChatPageApi(plugin)
    routes = (
        ('GET', '/status', api.status, '群聊运行状态'),
        ('GET', '/traces', api.traces, '最近决策追踪'),
        ('GET', '/config', api.get_config, '读取配置与配置结构'),
        ('POST', '/config', api.update_config, '保存并热更新配置'),
        ('POST', '/probability/simulate', api.simulate_probability, '模拟回复概率'),
        ('GET', '/aliases', api.aliases, '别名与未设置别名的群友'),
        ('POST', '/aliases/upsert', api.upsert_alias, '新增或更新别名'),
        ('POST', '/aliases/delete', api.delete_alias, '删除别名'),
        ('POST', '/aliases/reset_presets', api.reset_presets, '重置预设别名'),
        ('GET', '/aliases/export_livingmemory', api.export_livingmemory, '导出 LivingMemory 别名'),
        ('POST', '/group/action', api.group_action, '执行单群操作'),
        ('POST', '/prompts/preview', api.preview_prompts, '预览决策与回复提示词'),
        ('GET', '/private/status', api.private_status, '读取私聊运行状态'),
        ('POST', '/private/action', api.private_action, '执行单个私聊会话操作'),
        ('GET', '/proactive/status', api.proactive_status, '读取主动聊天状态与记录'),
        ('POST', '/proactive/trigger', api.proactive_trigger, '手动预览或试发主动聊天'),
        ('GET', '/voice/status', api.voice_status, '读取语音模式与 TTS 服务状态'),
        ('POST', '/voice/window', api.voice_window, '手动开启或关闭语音窗口'),
        ('POST', '/voice/test', api.voice_test, '调用 OpenAI 兼容 TTS 在线试音'),
        ('GET', '/voice/audio', api.voice_audio, '读取最近临时语音音频供控制台回放'),
    )
    for method, route, handler, description in routes:
        plugin.context.register_web_api(PREFIX + route, handler, [method], description)
