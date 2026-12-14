"""AstrBot schema-backed configuration validation and hot-reload management."""

import json
import math
import re
from collections.abc import Mapping
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

SCHEMA_PATH = Path(__file__).parents[1] / '_conf_schema.json'
_SCHEMA_CACHE: tuple[tuple[int, int] | None, dict | None] = (None, None)


def load_schema():
    global _SCHEMA_CACHE
    try:
        stat = SCHEMA_PATH.stat()
        sig = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        sig = None
    if sig is not None and _SCHEMA_CACHE[0] == sig and _SCHEMA_CACHE[1] is not None:
        return deepcopy(_SCHEMA_CACHE[1])
    parsed = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
    _SCHEMA_CACHE = (sig, parsed)
    return deepcopy(parsed)


SCHEMA = load_schema()
DEFAULTS = {
    group: {name: field['default'] for name, field in spec['items'].items()}
    for group, spec in SCHEMA.items()
}
UNIT_INTERVAL_FILTERS = {
    'emoji_probability_decay', 'poke_bot_probability_boost', 'poke_reverse_probability',
    'directed_dialogue_multiplier', 'inferred_dialogue_multiplier',
}
PRIVATE_CLOCK_FIELDS = {'quiet_start_time', 'quiet_end_time', 'proactive_active_start_time', 'proactive_active_end_time'}
VOICE_UNIT_INTERVAL_FIELDS = {'window_trigger_probability', 'in_window_probability', 'per_reply_probability'}


def _value(field, value, *, preserve_whitespace=False):
    kind = field['type']
    if kind == 'list' and isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = value if preserve_whitespace else (item.strip() for item in value)
        return list(dict.fromkeys(item for item in items if item))
    if kind in {'text', 'string'} and isinstance(value, str):
        if 'options' not in field or value in field['options']:
            return value
    if kind == 'bool' and type(value) is bool:
        return value
    if kind == 'int' and type(value) is int and value >= 0:
        return value
    if kind == 'float' and type(value) in {float, int} and 0 <= value < math.inf:
        return float(value)
    raise ValueError('值与配置类型或范围不符')


@lru_cache(maxsize=8)
def _homophones(value):
    table = json.loads(value)
    if not isinstance(table, dict) or any(
        len(key) != 1 or not isinstance(choices, list)
        or any(not isinstance(choice, str) or len(choice) != 1 for choice in choices)
        for key, choices in table.items()
    ):
        raise ValueError('同音表须为单字到单字列表的 JSON 对象')
    return table


def _merge(config, patch, *, strict):
    if not isinstance(patch, Mapping):
        raise ValueError('配置须为对象')
    for group, values in patch.items():
        if group not in SCHEMA or not isinstance(values, Mapping):
            if strict:
                raise ValueError(f'无效配置分组 {group}')
            continue
        for key, value in values.items():
            try:
                preserve_whitespace = group == 'segment' and key in {'force_split_symbols', 'split_symbols', 'discard_symbols'}
                if (group == 'private_chat' and key == 'proactive_unanswered_backoff_factor'
                        and type(value) in {float, int} and value < 1):
                    raise ValueError('值须不小于 1')
                value = _value(SCHEMA[group]['items'][key], value, preserve_whitespace=preserve_whitespace)
                if ((group == 'filters' and key in UNIT_INTERVAL_FILTERS)
                        or (group == 'private_chat' and key in {'poke_reverse_probability', 'proactive_trigger_probability'})
                        or (group == 'proactive' and key == 'trigger_probability')
                        or (group == 'voice' and key in VOICE_UNIT_INTERVAL_FIELDS)) and value > 1:
                    raise ValueError('值须在 0 至 1 之间')
                if group == 'voice' and key == 'speed' and not (0.75 <= value <= 1.35):
                    raise ValueError('语速须在 0.75 至 1.35 之间')
                if group == 'voice' and key == 'reply_to_voice_boost' and not (1.0 <= value <= 5.0):
                    raise ValueError('语音呼应倍率须在 1 至 5 之间')
                if group == 'voice' and key == 'timeout_sec' and value <= 0:
                    raise ValueError('超时时间须大于 0')
                if group == 'proactive' and key in {'active_start_hour', 'active_end_hour'} and value > 23:
                    raise ValueError('值须在 0 至 23 之间')
                if ((group == 'proactive' and key in {'active_start_time', 'active_end_time'})
                        or (group == 'private_chat' and key in PRIVATE_CLOCK_FIELDS)):
                    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value.strip(), re.ASCII):
                        raise ValueError('时间格式须为 HH:MM（如 10:30）')
                    value = value.strip()
                if key == 'typo_homophones':
                    _homophones(value)
            except (ValueError, KeyError) as exc:
                if strict:
                    raise ValueError(f'无效配置 {group}.{key} · {exc}') from exc
                continue
            config[group][key] = value
            if group == 'private_chat':
                if key == 'ignore_emoji' and 'emoji_policy' not in values:
                    config[group]['emoji_policy'] = 'ignore' if value else 'normal'
            elif group == 'proactive':
                if key == 'active_start_hour' and 'active_start_time' not in values:
                    config[group]['active_start_time'] = f'{value:02d}:00'
                elif key == 'active_end_hour' and 'active_end_time' not in values:
                    config[group]['active_end_time'] = f'{value:02d}:00'
                elif key == 'active_start_time':
                    config[group]['active_start_hour'] = int(value.split(':')[0])
                elif key == 'active_end_time':
                    config[group]['active_end_hour'] = int(value.split(':')[0])
        if group == 'private_chat':
            private = config[group]
            if 'emoji_policy' in private:
                private['ignore_emoji'] = private['emoji_policy'] == 'ignore'
            if ('proactive_max_interval_hours' in private and 'proactive_min_interval_hours' in private
                    and private['proactive_max_interval_hours'] < private['proactive_min_interval_hours']):
                if strict:
                    raise ValueError('无效配置 private_chat.proactive_max_interval_hours · 最大间隔不能小于最小间隔')
                private['proactive_max_interval_hours'] = private['proactive_min_interval_hours']
        if group == 'voice':
            voice = config[group]
            if ('window_duration_max_minutes' in voice and 'window_duration_min_minutes' in voice
                    and voice['window_duration_max_minutes'] < voice['window_duration_min_minutes']):
                if strict:
                    raise ValueError('无效配置 voice.window_duration_max_minutes · 最长时长不能小于最短时长')
                voice['window_duration_max_minutes'] = voice['window_duration_min_minutes']
            if ('cooldown_max_minutes' in voice and 'cooldown_min_minutes' in voice
                    and voice['cooldown_max_minutes'] < voice['cooldown_min_minutes']):
                if strict:
                    raise ValueError('无效配置 voice.cooldown_max_minutes · 最长冷却不能小于最短冷却')
                voice['cooldown_max_minutes'] = voice['cooldown_min_minutes']
            if ('max_chars' in voice and 'min_chars' in voice
                    and voice['max_chars'] > 0 and voice['max_chars'] < voice['min_chars']):
                if strict:
                    raise ValueError('无效配置 voice.max_chars · 最大字数不能小于最小字数')
                voice['max_chars'] = voice['min_chars']
    return config


class Config:
    def __init__(self, backing=None):
        self.backing = backing
        self.reload_schema()

    @staticmethod
    def reload_schema():
        global SCHEMA, DEFAULTS
        fresh = load_schema()
        SCHEMA.clear()
        SCHEMA.update(fresh)
        DEFAULTS.clear()
        DEFAULTS.update({
            group: {name: field['default'] for name, field in spec['items'].items()}
            for group, spec in SCHEMA.items()
        })
        return SCHEMA

    @property
    def schema(self):
        return self.reload_schema()

    @property
    def data(self):
        # AstrBot reloads native settings by mutating the shared AstrBotConfig object.
        return _merge(deepcopy(DEFAULTS), self.backing or {}, strict=False)

    def update(self, patch):
        updated = _merge(self.data, patch, strict=True)
        if self.backing is None:
            self.backing = {}
        previous = {group: deepcopy(self.backing[group]) for group in DEFAULTS if group in self.backing}
        self.backing.update(deepcopy(updated))
        try:
            save = getattr(self.backing, 'save_config', None)
            if save is not None:
                save()
        except Exception:
            for group in DEFAULTS:
                if group in previous:
                    self.backing[group] = previous[group]
                else:
                    self.backing.pop(group, None)
            raise
        return updated
