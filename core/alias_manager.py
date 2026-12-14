"""Local alias registry and mention rendering."""

import json
import re
import time
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from uuid import uuid4

PRESETS = ()
MENTION = re.compile(
    r'<@!?(?P<angle>[\w-]+)>|<qqbot-at-user\s+id\s*=\s*["\'](?P<qq>[\w-]+)["\']\s*/\s*>'
    r'|\[At:(?P<chain>[\w-]+)\]|\[AtAll\]', re.IGNORECASE,
)
OPEN_ID = re.compile(r'\b[0-9a-fA-F]{32}\b')
AT_ALL = {'all', 'atall', 'everyone', '全体成员', '全体', '全员'}


def _user_id(value):
    value = str(value or '').strip()
    return value.upper() if OPEN_ID.fullmatch(value) else value


@dataclass(frozen=True)
class Mentions:
    text: str
    has_at_bot: bool = False
    has_at_others: bool = False
    has_at_all: bool = False
    others: tuple[str, ...] = ()


class AliasManager:
    def __init__(self, data_dir=None):
        if data_dir is None:
            from astrbot.api.star import StarTools

            data_dir = StarTools.get_data_dir('astrbot_plugin_hsi_group_chat')
        self._lock = RLock()
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.aliases_path = self.data_dir / 'aliases.json'
        self.seen_path = self.data_dir / 'seen_members.json'
        self.members = self._load(self.seen_path, None)
        if self.members is None:
            self.members = {}
            self._save(self.seen_path, self.members)
        for member in self.members.values():
            for observation in (member, *member.get('groups', {}).values()):
                observation.setdefault('group_nickname', '')
                observation.setdefault('qq_nickname', '')
        self.entries = self._load(self.aliases_path, None)
        self._uid_index = {}
        if self.entries is None:
            self.reset_presets()
        else:
            migrated = [self._with_nicknames(dict(entry)) for entry in self.entries]
            if migrated != self.entries:
                self._save(self.aliases_path, migrated)
                self.entries = migrated
            self._rebuild_index()

    def _rebuild_index(self):
        index = {}
        for entry in self.entries or ():
            uid = _user_id(entry.get('user_id', ''))
            if uid and uid not in index:
                index[uid] = entry
        self._uid_index = index

    @staticmethod
    def _load(path, default):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return default

    @staticmethod
    def _save(path, data):
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write('\n')
                stream.close()
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)

    @staticmethod
    def _with_nicknames(entry):
        if 'group_nicknames' not in entry and 'qq_nicknames' not in entry:
            entry['qq_nicknames'] = list(dict.fromkeys(entry.get('nicknames', ())))
        entry.setdefault('group_nicknames', [])
        entry.setdefault('qq_nicknames', [])
        entry['nicknames'] = list(dict.fromkeys((*entry['group_nicknames'], *entry['qq_nicknames'])))
        return entry

    def reset_presets(self):
        entries = [
            self._with_nicknames(dict(key=f'preset-{n}', user_id=uid, alias=alias, alt_aliases=list(alt),
                                      group_nicknames=list(nicks) if not uid else [], qq_nicknames=list(nicks),
                                      note=note, group_overrides={}))
            for n, (uid, alias, alt, nicks, note) in enumerate(PRESETS, 1)
        ]
        with self._lock:
            self._save(self.aliases_path, entries)
            self.entries = entries
            self._rebuild_index()
        return deepcopy(entries)

    def upsert_alias(self, record=None, **fields):
        with self._lock:
            return self._upsert({**(record or {}), **fields})

    def _upsert(self, record):
        key, uid = record.get('key', ''), record.get('user_id')
        if not isinstance(key, str) or (uid is not None and not isinstance(uid, str)):
            raise ValueError('ID 须为字符串')
        uid = _user_id(uid) if uid is not None else None
        entries = deepcopy(self.entries)
        existing = next((entry for entry in entries if (key and entry['key'] == key)
                         or (not key and uid and _user_id(entry['user_id']) == uid)), None)
        if key and existing is None:
            raise ValueError('找不到该别名记录')
        entry = dict(existing or dict(key=uuid4().hex, user_id='', alias='', note='',
                                      alt_aliases=[], group_nicknames=[], qq_nicknames=[], group_overrides={}))
        if uid is not None:
            entry['user_id'] = uid
        if entry['user_id'] and any(_user_id(other['user_id']) == _user_id(entry['user_id']) and other is not existing for other in entries):
            raise ValueError('该用户 ID 已存在')
        for field in ('alias', 'note'):
            if field in record:
                if not isinstance(record[field], str):
                    raise ValueError(f'{field} 须为字符串')
                entry[field] = record[field].strip()
        if 'nicknames' in record and not {'group_nicknames', 'qq_nicknames'} & record.keys():
            record['qq_nicknames'] = record['nicknames']
        for field in ('alt_aliases', 'group_nicknames', 'qq_nicknames'):
            if field in record:
                values = record[field]
                if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                    raise ValueError(f'{field} 须为字符串数组')
                entry[field] = list(dict.fromkeys(item.strip() for item in values if item.strip()))
        if 'group_overrides' in record:
            overrides = record['group_overrides']
            if not isinstance(overrides, dict):
                raise ValueError('群覆盖须为对象')
            entry['group_overrides'] = {}
            for group, override in overrides.items():
                if isinstance(override, str):
                    override = {'alias': override}
                if not isinstance(override, dict) or any(
                    field not in {'alias', 'note'} or not isinstance(value, str) for field, value in override.items()
                ):
                    raise ValueError('群覆盖须填写有效的称呼或备注')
                entry['group_overrides'][group] = {field: value.strip() for field, value in override.items()}
        self._with_nicknames(entry)
        if not entry['alias'] or not (entry['user_id'] or entry['group_nicknames'] or entry['qq_nicknames']):
            raise ValueError('须填写默认称呼，以及用户 ID、群昵称或 QQ 昵称')
        if existing is None:
            entries.append(entry)
        else:
            entries[entries.index(existing)] = entry
        self._save(self.aliases_path, entries)
        self.entries = entries
        self._rebuild_index()
        return deepcopy(entry)

    def delete_alias(self, user_id='', *, key=''):
        uid = _user_id(user_id)
        if not (key or uid):
            raise ValueError('须填写 key 或 user_id')
        with self._lock:
            entries = [entry for entry in self.entries if not (
                entry['key'] == key if key else _user_id(entry['user_id']) == uid
            )]
            if len(entries) == len(self.entries):
                return False
            self._save(self.aliases_path, entries)
            self.entries = entries
            self._rebuild_index()
            return True

    def record_seen(self, user_id, nickname='', group_id='', *, group_nickname='', qq_nickname='', now=None):
        uid = _user_id(user_id)
        if not uid:
            return
        nickname, group_nickname, qq_nickname = (
            (name or '').strip() for name in (nickname, group_nickname, qq_nickname)
        )
        now = time.time() if now is None else now
        with self._lock:
            prev_member = self._member(uid)
            member = deepcopy(prev_member) or {'groups': {}}
            known_qq = qq_nickname or member.get('qq_nickname', '')
            effective = group_nickname or qq_nickname or nickname or known_qq
            new_top_nick = effective or ('' if member.get('group_nickname') else member.get('nickname', ''))
            unchanged = (
                bool(prev_member)
                and prev_member.get('group_nickname', '') == group_nickname
                and prev_member.get('qq_nickname', '') == known_qq
                and prev_member.get('nickname', '') == new_top_nick
            )
            prev_last_seen = float(prev_member.get('last_seen', 0.0) or 0.0) if prev_member else 0.0
            member.update(group_nickname=group_nickname, qq_nickname=known_qq, nickname=new_top_nick, last_seen=now)
            if group_id:
                old = member['groups'].get(group_id, {})
                fallback = '' if old.get('group_nickname') else old.get('nickname', '')
                new_group_nick = effective or fallback
                unchanged = (
                    unchanged
                    and bool(old)
                    and old.get('group_nickname', '') == group_nickname
                    and old.get('qq_nickname', '') == known_qq
                    and old.get('nickname', '') == new_group_nick
                )
                member['groups'][group_id] = dict(group_nickname=group_nickname, qq_nickname=known_qq,
                                                  nickname=new_group_nick, last_seen=now)
            members = {**self.members, uid: member}
            # Skip redundant synchronous disk writes when the same speaker talks repeatedly within 60s.
            if not (unchanged and 0 <= (now - prev_last_seen) < 60.0):
                self._save(self.seen_path, members)
            self.members = members
            if (nickname or group_nickname or qq_nickname) and self.find(uid) is None:
                candidates = [entry for entry in self.entries if not entry['user_id'] and (
                    (group_nickname and group_nickname in entry['group_nicknames'])
                    or (qq_nickname and qq_nickname in entry['qq_nicknames'])
                    or (not group_nickname and not qq_nickname and nickname in entry['nicknames'])
                )]
                if len(candidates) == 1:
                    self._upsert({'key': candidates[0]['key'], 'user_id': uid})

    def find(self, user_id):
        uid = _user_id(user_id)
        return self._uid_index.get(uid) if uid else None

    def _member(self, user_id):
        uid = _user_id(user_id)
        member = self.members.get(uid)
        if member is None and OPEN_ID.fullmatch(uid):
            member = self.members.get(uid.lower())
        return member or {}

    def _profile(self, user_id, group_id):
        entry = self.find(user_id)
        if entry is None:
            return {}
        profile = {**entry, **entry['group_overrides'].get(group_id, {})}
        profile['alias'] = profile['alias'] or entry['alias']
        return profile

    def display(self, user_id, nickname=None, group_id=''):
        profile = self._profile(user_id, group_id)
        if nickname is None:
            member = self._member(user_id)
            group = member.get('groups', {}).get(group_id, {})
            nickname = (group.get('group_nickname') or member.get('qq_nickname') or group.get('qq_nickname')
                        or group.get('nickname') or member.get('nickname')
                        or next(iter(profile.get('nicknames', ())), ''))
        nickname = (nickname or '').strip()
        alias = profile.get('alias', '')
        if alias and nickname and nickname != alias:
            return f'{alias}({nickname})'
        return alias or nickname

    def note(self, user_id, group_id=''):
        return self._profile(user_id, group_id).get('note', '')

    def parse_mentions(self, text, group_id='', bot_id='', components=()):
        kinds = set()
        other_ids = []
        bot = _user_id(bot_id).casefold()
        component_names = {}
        component_ids = []
        for component in components:
            kind = type(component).__name__
            if kind == 'At' or kind == 'AtAll':
                uid = _user_id(getattr(component, 'qq', '')) if kind == 'At' else 'all'
                if uid:
                    component_ids.append(uid)
                    name = getattr(component, 'name', None)
                    if name:
                        component_names[uid.casefold()] = name

        def render(uid):
            if uid.casefold() in AT_ALL:
                kinds.add('all')
                return '@全体成员'
            if bot and uid.casefold() == bot:
                kinds.add('bot')
                return '@你'
            kinds.add('others')
            if uid not in other_ids:
                other_ids.append(uid)
            nickname = component_names.get(uid.casefold())
            return '@' + (self.display(uid, nickname, group_id) or uid)

        def target(match):
            return next((piece for piece in match.groups() if piece), 'all')

        def mention_key(uid):
            uid = uid.casefold()
            return 'all' if uid in AT_ALL else uid

        text_ids = {mention_key(target(match)) for match in MENTION.finditer(text)}
        prefix = [render(uid) for uid in component_ids if mention_key(uid) not in text_ids]
        body = MENTION.sub(lambda match: render(target(match)), text)
        result = ' '.join((*prefix, body)).rstrip() if prefix else body
        return Mentions(result, 'bot' in kinds, 'others' in kinds, 'all' in kinds, tuple(other_ids))

    def export_livingmemory(self, platform='qq_official'):
        if not re.fullmatch(r'[\w.-]+', platform):
            raise ValueError('无效平台名')
        return '\n'.join(f"{platform}:{entry['user_id']}={entry['alias']}" for entry in self.entries if entry['user_id'])

    upsert = upsert_alias
    delete = delete_alias
    observe = record_seen
    export_livingmemory_aliases = export_livingmemory

    def snapshot(self):
        with self._lock:
            return {'aliases': deepcopy(self.entries), 'seen_members': deepcopy(self.members)}
