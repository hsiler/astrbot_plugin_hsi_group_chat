"""Local state and rules for proactive chat."""

import json
import random
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from math import fsum
from pathlib import Path
from time import time

from .config import DEFAULTS
from .topic_feeds import is_casual_topic


PRIVATE_OPENER_KINDS = ('casual_ping', 'follow_up', 'memory_checkin', 'daily_slice', 'live_share')
PRIVATE_THOUGHT_SYSTEM_PROMPT = (
    '你是私聊主动消息的「心念层」，只负责安静判断此刻该不该开口、以及只挑哪一件最自然的事开口，不写最终台词。\n\n'
    '判断准则：\n'
    '1. 选 silent 的情况：近期私聊里对方刚说去忙/开会/洗澡/睡觉/别烦，或上一轮刚聊完收尾没多久、此刻硬找话题会显得刻意打扰。\n'
    '2. 选 speak 的情况：有顺理成章的唯一切入点——可以是极简随口搭话（casual_ping，如“在干嘛/忙完没”）、顺着没聊完的小事或刚在群里聊过的话接一句（follow_up）、想起记忆/印象里对方提过的具体小事（memory_checkin）、随口碎念一件具体生活切片（daily_slice），或把[顺手刷到的素材]里真有意思的 1 条私发分享（live_share，仅当提供了素材时可选）。\n'
    '3. 严格单锚点：只能选 1 个具体锚点，禁止把两件事混在一起；避开[今天已主动找过对方]里刚用过的同类开场或重复话题。\n'
    '4. 若未回复次数 > 0：必须换一个完全轻松无压力的新角度，严禁暗示对方没回上一条。\n\n'
    '只输出一段合法 JSON，不要输出任何额外文字或解释：\n'
    '{"decision":"speak或silent","kind":"casual_ping|follow_up|memory_checkin|daily_slice|live_share","reason":"15字内简短理由","anchor":"触发念头的唯一具体锚点（silent时留空）","angle":"一句话说明自然切入角度（silent时留空）"}'
)


@dataclass
class ProactiveRecord:
    timestamp: float
    session: str
    target_name: str
    is_private: bool
    topic_hint: str
    content: str
    status: str
    error: str = ''
    opener_kind: str | None = None


def _trim_records(records, limit=10):
    """Retain the latest ``limit`` group records and latest ``limit`` private records in order."""
    kept, counts = [], {False: 0, True: 0}
    for record in reversed(records):
        private = bool(record.get('is_private'))
        if counts[private] < limit:
            counts[private] += 1
            kept.append(record)
    kept.reverse()
    return kept


class ProactiveStore:
    def __init__(self, data_dir=None):
        if data_dir is None:
            from astrbot.api.star import StarTools

            data_dir = StarTools.get_data_dir('astrbot_plugin_hsi_group_chat')
        self.path = Path(data_dir) / 'proactive_state.json'
        if self.path.exists():
            state = json.loads(self.path.read_text(encoding='utf-8'))
            self.sessions = state['sessions']
            self.records = _trim_records(state['records'])
        else:
            self.sessions = {}
            self.records = []
            self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, encoding='utf-8', mode='w', delete=False) as file:
            temporary_path = Path(file.name)
            try:
                json.dump({'sessions': self.sessions, 'records': self.records}, file, ensure_ascii=False)
                file.close()
                temporary_path.replace(self.path)
            finally:
                temporary_path.unlink(missing_ok=True)

    def session_state(self, session):
        state = self.sessions.setdefault(session, {
            'group_id': '', 'user_id': '', 'target_name': '', 'is_private': False, 'platform': '',
            'last_human_ts': 0.0, 'last_proactive_ts': 0.0, 'consecutive_unanswered': 0,
            'daily_date': '', 'daily_count': 0,
        })
        state.setdefault('last_bot_ts', 0.0)
        state.setdefault('next_proactive_ts', 0.0)
        return state

    def set_next_proactive_ts(self, session, ts):
        self.session_state(session)['next_proactive_ts'] = float(ts)
        self.save()

    def mark_human_activity(self, session, *, now=None, group_id='', user_id='', target_name='',
                            is_private=False, platform=''):
        state = self.session_state(session)
        state.update(last_human_ts=time() if now is None else now, consecutive_unanswered=0, is_private=is_private)
        for key, value in (('group_id', group_id), ('user_id', user_id), ('target_name', target_name), ('platform', platform)):
            if value:
                state[key] = value
        self.save()

    def mark_bot_activity(self, session, *, now=None):
        state = self.session_state(session)
        now = time() if now is None else now
        if now > state['last_bot_ts']:
            state['last_bot_ts'] = now
            self.save()

    def daily_sent_count(self, session, today_str):
        state = self.sessions.get(session, {})
        return state.get('daily_count', 0) if state.get('daily_date') == today_str else 0

    def today_sent_records(self, session, today_str):
        """Return retained sends for this session on the given local date, in log order."""
        return [
            record.copy() for record in self.records
            if record['session'] == session and record['status'] == 'sent'
            and datetime.fromtimestamp(record['timestamp']).date().isoformat() == today_str
        ]

    def recent_sent_records(self, session, limit=5):
        """Return recent sends in log order, preferring records with content."""
        if limit <= 0:
            return []
        sent = [record for record in self.records if record['session'] == session and record['status'] == 'sent']
        with_content, without_content = [], []
        for index, record in enumerate(sent):
            bucket = with_content if (record.get('content') or '').strip() else without_content
            bucket.append(index)
        selected = with_content[-limit:]
        if remaining := limit - len(selected):
            selected.extend(without_content[-remaining:])
        return [sent[index].copy() for index in sorted(selected)]

    def global_daily_count(self, today_str):
        return sum(self.daily_sent_count(session, today_str) for session in self.sessions)

    def group_daily_count(self, today_str):
        return sum(self.daily_sent_count(session, today_str) for session, state in self.sessions.items()
                   if not state.get('is_private'))

    def private_daily_count(self, today_str):
        return sum(self.daily_sent_count(session, today_str) for session, state in self.sessions.items()
                   if state.get('is_private'))

    def record_result(self, session, *, content, topic_hint, status, error='', now=None, dt=None,
                      is_private=False, target_name='', materials=(), opener_kind=None):
        if status not in {'sent', 'preview', 'failed', 'skipped'}:
            raise ValueError(f'Invalid proactive status: {status}')
        now, dt = _clock(now, dt)
        state = self.sessions.get(session, {})
        record = ProactiveRecord(now, session, target_name or state.get('target_name', ''),
                                 is_private or state.get('is_private', False), topic_hint, content, status, error,
                                 opener_kind)
        if status == 'sent':
            state = self.session_state(session)
            today = dt.date().isoformat()
            cleaned_materials = [str(item).strip() for item in materials if str(item or '').strip()][:8]
            state.update(last_proactive_ts=now, daily_date=today,
                         daily_count=self.daily_sent_count(session, today) + 1,
                         consecutive_unanswered=state['consecutive_unanswered'] + 1,
                         target_name=record.target_name, is_private=record.is_private)
            if record.is_private:
                state['last_bot_ts'] = max(state['last_bot_ts'], now)
            if cleaned_materials:
                state['last_topic_brief'] = {'ts': now, 'content': content, 'materials': cleaned_materials}
        row = asdict(record)
        if opener_kind is None:
            del row['opener_kind']
        self.records.append(row)
        self.records = _trim_records(self.records)
        self.save()
        return record

    def format_topic_brief(self, session, *, now=None, max_age_seconds=1800.0):
        state = self.sessions.get(session)
        if not isinstance(state, dict):
            return ''
        brief = state.get('last_topic_brief')
        if not isinstance(brief, dict):
            return ''
        ts = brief.get('ts', 0)
        materials = brief.get('materials') or ()
        if not materials or not isinstance(ts, (int, float)):
            return ''
        now = time() if now is None else now
        if now - ts > max_age_seconds:
            return ''
        content = str(brief.get('content') or '').strip()
        lines = [
            '[你刚才主动冒泡时看到的背景素材（仅当群友追问或吐槽你刚发的话题时用来准确解释，没问到就不要主动背诵）]',
        ]
        if content:
            lines.append(f'你刚发的消息：{content}')
        lines.append('参考素材：')
        lines.extend(f'- {item}' for item in materials)
        return '\n'.join(lines)


def _clock(now, dt):
    if now is None:
        now = time() if dt is None else dt.timestamp()
    return now, datetime.fromtimestamp(now) if dt is None else dt


_CLOCK_RE = re.compile(r'^(?P<h>[01]\d|2[0-3]):(?P<m>[0-5]\d)$')


def parse_clock_minutes(value, fallback_hour=0):
    if isinstance(value, str):
        match = _CLOCK_RE.fullmatch(value.strip())
        if match:
            return int(match.group('h')) * 60 + int(match.group('m'))
    return max(0, min(23, int(fallback_hour))) * 60


def is_in_active_hours(hour, start_hour, end_hour):
    if start_hour <= end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


def is_in_active_window(dt, start_minutes, end_minutes):
    current = dt.hour * 60 + dt.minute
    if start_minutes <= end_minutes:
        return start_minutes <= current < end_minutes
    return current >= start_minutes or current < end_minutes


def pick_topic_hint(dt, config, *, has_recent_context=False, has_feeds=False, has_scout=False, idle_minutes=None, rng=None):
    rng = rng if rng is not None else random
    roll = rng.random()
    feeds_ready = has_feeds and config.get('use_live_feeds', True)
    has_any_live = has_scout or feeds_ready
    if has_any_live and roll < 0.85:
        if has_scout and (not feeds_ready or roll < 0.595):
            return ('全网实时冲浪搬屎：优先从下方[实时冲浪素材]的联网侦察结果里挑 1 条最有梗的，'
                    '用自己的话简洁交代核心前因再补一句群友锐评（绝不照抄标题、不当新闻主播）')
        return ('实时冲浪搬屎：从下方[实时冲浪素材]里挑 1 条最有梗、最抽象或二次元/动画/AI 向的内容，'
                '用自己的话简洁交代是什么事再随口吐槽（绝不照抄标题、不当新闻主播）')
    hour = dt.hour
    if 11 <= hour < 13 or 17 <= hour < 19:
        timed_topic = '个人日常碎片：饭点犯饿，纠结自己做饭还是点外卖（写得具体克制，别编离奇剧情）'
    elif 22 <= hour < 24:
        timed_topic = '个人日常碎片：深夜刚看完一集番、刷到个有意思的梗，或者随口吐槽一句夜猫子日常（具体小切片，别像写日记）'
    else:
        timed_topic = '个人日常碎片：随口分享刚才摸鱼看视频、听歌或日常小发现的轻松切片（克制自然，禁止编造夸张事件）'
    return rng.choice([timed_topic, *config['topics']])


def build_proactive_prompt(config, *, history_blocks=(), memories=(), feed_items=(), topic_hint='', now_dt=None,
                           is_private=False, target_name='', recent_proactive=()):
    now_dt = datetime.now() if now_dt is None else now_dt
    weekday = '一二三四五六日'[now_dt.weekday()]
    audience = '私聊' if is_private else '群聊'
    if target_name:
        audience += f'（{target_name}）'
    blocks = [f'当前时间：周{weekday} {now_dt:%H:%M}\n场景：{audience}']
    if history_blocks:
        header = '[近期聊天]' if is_private else '[近期聊天（仅作背景参考、避免撞车，不要突然翻旧账续聊）]'
        blocks.append(f'{header}\n' + '\n'.join(history_blocks))
    if memories:
        blocks.append('[相关记忆]\n' + '\n'.join(memories))
    if not is_private:
        summaries = []
        for entry in recent_proactive:
            content = entry.get('content') if isinstance(entry, dict) else getattr(entry, 'content', entry)
            if isinstance(content, str) and (summary := ' '.join(content.split())[:60].rstrip()):
                summaries.append(f'- {summary}')
        if summaries:
            blocks.append('[近期你在群里刚发过的冒泡（严禁再聊同一件事，也不要重复相似的开头或固定吐槽句式）]\n'
                          + '\n'.join(summaries))
    if feed_items:
        feed_guide = str(config.get('feed_prompt') or '').strip()
        feed_body = '\n'.join(f'- {item}' for item in feed_items)
        if feed_guide:
            blocks.append(f'[实时冲浪素材]\n{feed_guide}\n\n候选素材：\n{feed_body}')
        else:
            blocks.append('[实时冲浪素材（任选 1 条最合胃口的用群友口吻吐槽，都不感兴趣就忽略）]\n' + feed_body)
    if topic_hint:
        blocks.append(f'[本次冒泡方向]\n{topic_hint}')
    if is_private:
        blocks.append('直接输出你要发的消息正文（1~3 句自然口语，可用空行拆成 2 条连续气泡；不要解释、不要播报腔、不要引号包裹）。')
    else:
        blocks.append('直接输出你要发的消息正文（可用空行拆成 2~3 条连续气泡；若实在没意思或会撞话题则单独输出 SKIP；不要解释、不要播报腔、不要引号包裹）。')
    return config['prompt'].strip(), '\n\n'.join(blocks)


def compute_private_trigger_probability(private_cfg, state, *, now=None, dt=None):
    """Compute the private trigger chance after eligibility has been checked."""
    now, dt = _clock(now, dt)
    base = private_cfg.get('proactive_trigger_probability', DEFAULTS['private_chat']['proactive_trigger_probability'])
    min_idle = private_cfg.get('proactive_idle_min_minutes', DEFAULTS['private_chat']['proactive_idle_min_minutes']) * 60
    idle = now - state.get('last_human_ts', 0)
    daily_count = state.get('daily_count', 0) if state.get('daily_date') == dt.date().isoformat() else 0
    probability = base
    if min_idle > 0 and idle >= 2 * min_idle:
        probability *= min(1.75, 1 + 0.25 * ((idle - min_idle) / min_idle))
    if daily_count == 0 and idle >= 1.5 * min_idle:
        probability += 0.05
    return max(0.0, min(probability, 1.0, 0.65, max(base, base * 1.75)))


def _advance_to_allowed_private_window(target_ts, private_cfg, rng):
    from .private_chat import is_in_quiet_hours

    defaults = DEFAULTS['private_chat']
    start = parse_clock_minutes(private_cfg.get('proactive_active_start_time', defaults['proactive_active_start_time']))
    end = parse_clock_minutes(private_cfg.get('proactive_active_end_time', defaults['proactive_active_end_time']))

    def allowed(ts):
        dt = datetime.fromtimestamp(ts)
        return is_in_active_window(dt, start, end) and not is_in_quiet_hours(dt, private_cfg)

    if allowed(target_ts):
        return target_ts
    next_minute = (int(target_ts // 60) + 1) * 60.0
    for offset in range(48 * 60):
        first = next_minute + offset * 60
        if allowed(first):
            jitter_minutes = 5 + int(rng.random() * 31)
            candidate = first
            for _ in range(jitter_minutes):
                if not allowed(candidate + 60):
                    break
                candidate += 60
            return candidate
    # The eligibility check still blocks sends if the configured windows never overlap.
    return target_ts


def schedule_next_private_ts(private_cfg, state, *, now=None, reason='init', rng=None) -> float:
    rng = random if rng is None else rng
    now = time() if now is None else now
    defaults = DEFAULTS['private_chat']
    min_h = max(0.0, float(private_cfg.get('proactive_min_interval_hours', defaults['proactive_min_interval_hours'])))
    max_h = max(min_h, float(private_cfg.get('proactive_max_interval_hours', defaults['proactive_max_interval_hours'])))
    idle_sec = max(60.0, float(private_cfg.get('proactive_idle_min_minutes', defaults['proactive_idle_min_minutes'])) * 60.0)
    unanswered = int(state.get('consecutive_unanswered', 0) or 0)
    backoff = max(1.0, float(private_cfg.get('proactive_unanswered_backoff_factor', 1.5))) ** unanswered if unanswered > 0 else 1.0
    low_sec, high_sec = min_h * 3600.0 * backoff, max_h * 3600.0 * backoff
    u = rng.random() ** 0.85
    if reason == 'human':
        last_sent = float(state.get('last_proactive_ts', 0.0) or 0.0)
        earliest = max(now + idle_sec, last_sent + low_sec if last_sent > 0 else now + idle_sec)
        latest = max(earliest, now + max(idle_sec * 1.5, high_sec))
        raw_ts = earliest + (latest - earliest) * u
    elif reason == 'skipped':
        retry_low = max(1800.0, low_sec * 0.5)
        retry_high = max(retry_low + 1800.0, low_sec)
        raw_ts = now + retry_low + (retry_high - retry_low) * u
    else:
        anchor = now if reason == 'sent' else max(now, float(state.get('last_proactive_ts', 0.0) or 0.0))
        raw_ts = anchor + low_sec + (high_sec - low_sec) * u
        if reason == 'init' and (last_human := float(state.get('last_human_ts', 0.0) or 0.0)) > 0:
            raw_ts = max(raw_ts, last_human + idle_sec)
    return _advance_to_allowed_private_window(raw_ts, private_cfg, rng)


def pick_private_opener(dt, private_cfg, *, has_recent_context=False, has_memories=False,
                        has_feeds=False, has_scout=False, used_kinds=(), rng=None):
    """Return (kind, hint), with the same weights at every hour."""
    rng = random if rng is None else rng
    candidates = []
    if has_recent_context and private_cfg.get('proactive_use_recent_context', True):
        candidates.append(('follow_up', 0.25, '顺着近期私聊里没聊完的一件小事，自然补一句或问个后续。'))
    if has_memories and private_cfg.get('proactive_use_livingmemory', True):
        candidates.append(('memory_checkin', 0.25, '像忽然想起对方提过的一件小事那样自然接话，不要提到记忆或资料。'))
    candidates.append(('casual_ping', 0.20, '像熟人随口找对方聊天那样极简开场（比如“在干嘛”“忙完没”“摸鱼呢”或随口戳一下），1~2 句轻松自然，不端着。'))
    topics = private_cfg.get('proactive_topics')
    if topics:
        candidates.append(('daily_slice', 0.15, None))
    if (has_scout or has_feeds) and private_cfg.get('proactive_use_live_feeds', False):
        candidates.append(('live_share', 0.15, '只挑一件对方可能感兴趣的小事，像“刚刷到个有意思的顺手发你”那样随口分享。'))
    used_kinds = set(used_kinds)
    weights = [weight * (0.15 if kind in used_kinds else 1.0) for kind, weight, _ in candidates]
    roll = rng.random() * fsum(weights)
    for index, (kind, _, hint) in enumerate(candidates, 1):
        if roll < fsum(weights[:index]):
            break
    return kind, rng.choice(topics) if kind == 'daily_slice' else hint


def pick_private_topic_hint(dt, private_cfg, *, has_recent_context=False, has_memories=False,
                            has_feeds=False, has_scout=False, used_kinds=(), rng=None):
    return pick_private_opener(
        dt, private_cfg, has_recent_context=has_recent_context, has_memories=has_memories,
        has_feeds=has_feeds, has_scout=has_scout, used_kinds=used_kinds, rng=rng,
    )[1]


def _private_context_blocks(*, history_blocks, group_blocks, memories, profile, today_history, emotion,
                            now_dt, target_name, note):
    now_dt = datetime.now() if now_dt is None else now_dt
    weekday = '一二三四五六日'[now_dt.weekday()]
    target = f'（{target_name}）' if target_name else ''
    blocks = [f'当前时间：周{weekday} {now_dt:%H:%M}\n场景：一对一私聊{target}']
    if note := ' '.join((note or '').split()):
        blocks.append(f'[对方备注：{note}]')
    if emotion and emotion != '平静':
        blocks.append(f'[对方最近情绪余温：{emotion}]')
    if history_blocks:
        blocks.append('[近期私聊]\n' + '\n'.join(history_blocks))
    if memories:
        blocks.append('[相关记忆]\n' + '\n'.join(memories))
    if profile:
        blocks.append(f'[关于对方的长期印象]\n{profile}')
    if group_blocks:
        blocks.append('[对方近期在群里的公开聊天（仅作背景参考，自然知晓即可，不要生硬提及）]\n'
                      + '\n'.join(group_blocks))
    if isinstance(today_history, str):
        today_history = (today_history,)
    history_lines = []
    for item in today_history:
        if isinstance(item, dict):
            item = item.get('content') or item.get('topic_hint', '')
        elif isinstance(item, ProactiveRecord):
            item = item.content or item.topic_hint
        if item:
            history_lines.append(f'- {item}')
    if history_lines:
        blocks.append('[今天已主动找过对方（避免重复相似开场或话题，可自然承接）]\n' + '\n'.join(history_lines))
    return blocks


def build_private_thought_prompt(private_cfg, *, history_blocks=(), group_blocks=(), memories=(), profile='',
                                 feed_items=(), today_history=(), unanswered_count=0, emotion='平静', now_dt=None,
                                 target_name='', note='') -> tuple[str, str]:
    if not isinstance(today_history, str):
        history_lines = []
        for item in today_history:
            if isinstance(item, (dict, ProactiveRecord)):
                record = asdict(item) if isinstance(item, ProactiveRecord) else item
                text = record.get('content') or record.get('topic_hint', '')
                kind = record.get('opener_kind')
                item = f'（{kind}）{text}' if kind in PRIVATE_OPENER_KINDS else text
            history_lines.append(item)
        today_history = history_lines
    blocks = _private_context_blocks(
        history_blocks=history_blocks, group_blocks=group_blocks, memories=memories, profile=profile,
        today_history=today_history, emotion=emotion, now_dt=now_dt, target_name=target_name, note=note,
    )
    blocks.append(f'[未回复次数：{unanswered_count}]')
    if feed_items:
        blocks.append('[顺手刷到的素材]\n' + '\n'.join(f'- {item}' for item in feed_items))
    return PRIVATE_THOUGHT_SYSTEM_PROMPT, '\n\n'.join(blocks)


def build_private_proactive_prompt(private_cfg, *, history_blocks=(), memories=(), feed_items=(), topic_hint='',
                                   now_dt=None, target_name='', note='', feed_prompt='', group_blocks=(),
                                   profile='', today_history=(), unanswered_count=0, emotion='平静'):
    blocks = _private_context_blocks(
        history_blocks=history_blocks, group_blocks=group_blocks, memories=memories, profile=profile,
        today_history=today_history, emotion=emotion, now_dt=now_dt, target_name=target_name, note=note,
    )
    if feed_items:
        blocks.append('\n'.join(part for part in (
            '[顺手刷到的素材]', feed_prompt.strip(), *(f'- {item}' for item in feed_items),
        ) if part))
    if topic_hint:
        blocks.append(f'[本次联系方向]\n{topic_hint}')
    if unanswered_count > 0:
        blocks.append('[上一条对方可能正忙没空回，这次换个完全轻松无压力的新话题，绝不要提“怎么没回我”或暗示对方有义务回复]')
    blocks.append('直接输出你要发的消息正文（1~2 条简短口语气泡，一次只聊一件事；若此刻不适合打扰则单独输出 SKIP；不要解释、不要引号包裹）。')
    return private_cfg['proactive_prompt'].strip(), '\n\n'.join(blocks)


def clean_proactive_text(raw: str) -> str:
    text = re.sub(r'<think\b[^>]*>.*?</think\s*>', '', raw, flags=re.IGNORECASE | re.DOTALL).strip()
    quotes = {'"': '"', "'": "'", '“': '”', '‘': '’', '「': '」', '『': '』', '＂': '＂', '＇': '＇'}
    while text:
        fenced = re.fullmatch(r'(```|~~~)(?:[a-zA-Z0-9_+-]*[ \t]*\r?\n)?(.*?)\1', text, flags=re.DOTALL)
        if fenced:
            text = fenced[2].strip()
        elif len(text) > 1 and quotes.get(text[0]) == text[-1]:
            text = text[1:-1].strip()
        else:
            break
    return text


def parse_private_thought(raw: str) -> dict | None:
    text = clean_proactive_text(raw)
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{', text):
        try:
            data, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        break
    else:
        return None

    def field(name):
        value = data.get(name, '')
        return '' if value is None else str(value).strip()

    decision = field('decision').casefold()
    if decision not in {'speak', 'silent'}:
        return None
    kind = field('kind').casefold()
    return {'decision': decision, 'kind': kind if kind in PRIVATE_OPENER_KINDS else 'casual_ping',
            'reason': field('reason'), 'anchor': field('anchor'), 'angle': field('angle')}


def is_proactive_skip(text: str) -> bool:
    cleaned = clean_proactive_text(text) if isinstance(text, str) else ''
    token = cleaned.strip(' \t\r\n\v\f　.!。！？?~～…,:;、，：；`“”‘’「」『』＂＇"\'')
    return token.casefold() in {'skip', '[skip]', 'silent'}


def build_scout_prompt(settings, *, today_str=None) -> str:
    if today_str is None:
        today_str = datetime.now().strftime('%Y年%m月%d日')
    prompt = f'今天是 {today_str}。\n{settings["scout_prompt"].strip()}'
    sources = list(settings.get('scout_sources') or ())
    include_x = settings.get('scout_include_x', False)
    if include_x and not any(source.strip().casefold() in {'x', 'x (twitter)'} for source in sources):
        sources.append('X (Twitter)')
    lines = []
    if sources:
        lines.append(f'重点平台/媒体：{"、".join(sources)}')
    if not include_x:
        lines.append('当前无需检索 X (Twitter)，请聚焦上述全网平台与媒体。')
    if preferred := settings.get('feed_prefer_keywords'):
        lines.append(f'优先关注方向：{"、".join(preferred[:15])}')
    if excluded := settings.get('feed_exclude_keywords'):
        lines.append(f'严格屏蔽方向：{"、".join(excluded[:20])}')
    if lines:
        prompt += '\n\n[检索范围与口味]\n' + '\n'.join(lines)
    return prompt


def parse_scout_items(raw: str, *, exclude_keywords=()) -> list[str]:
    return _parse_scout_items(raw, '全网热议', exclude_keywords=exclude_keywords)


def parse_private_scout_items(raw: str) -> list[str]:
    return _parse_scout_items(raw, 'X热议')


def _parse_scout_items(raw: str, default_source: str, *, exclude_keywords=()) -> list[str]:
    text = clean_proactive_text(raw) if isinstance(raw, str) else ''
    if not text or re.search(
        r'^\s*(?:(?:[-*]|\d+\.)\s+)?none[.!。！]?\s*$|'
        r'无法联网|不能联网|无法访问|无法实时|未搜到|未找到符合|cannot browse|unable to browse|no internet|no results',
        text, re.IGNORECASE | re.MULTILINE,
    ):
        return []
    bullet_lines = [
        line.strip() for line in text.splitlines()
        if re.match(r'^(?:[-*•]|\d+[.、)])\s+\S', line.strip()) or line.strip().startswith('[')
    ]
    source_lines = bullet_lines if bullet_lines else [line.strip() for line in text.splitlines() if line.strip()]
    items = []
    for line in source_lines:
        item = re.sub(r'^(?:[-*•]|\d+[.、)])\s*', '', line).strip()
        if item and (not exclude_keywords or is_casual_topic(item, exclude_keywords=exclude_keywords)):
            items.append(item if item.startswith('[') else f'[{default_source}] {item}')
            if len(items) == 5:
                break
    return items


class ProactiveEngine:
    def __init__(self, data_dir=None, *, store=None):
        self.store = ProactiveStore(data_dir) if store is None else store

    def check_eligibility(self, session, config, *, now=None, dt=None, paused=False, busy=False, allowed_groups=(),
                          private_config=None):
        state = self.store.sessions.get(session, {})
        if state.get('is_private') and private_config is not None:
            from .private_chat import is_in_quiet_hours

            if private_config.get('proactive_enabled'):
                if paused:
                    return False, 'paused'
                if busy:
                    return False, 'busy'
                if state.get('user_id') not in private_config.get('proactive_users', ()):
                    return False, 'private_disabled'
                now, dt = _clock(now, dt)
                if is_in_quiet_hours(dt, private_config):
                    return False, 'quiet_hours'
                settings = {
                    key: private_config.get(f'proactive_{key}', DEFAULTS['private_chat'][f'proactive_{key}'])
                    for key in ('active_start_time', 'active_end_time', 'daily_max', 'min_interval_hours',
                                'max_consecutive_unanswered', 'idle_min_minutes', 'idle_max_hours')
                }
                backoff = max(1.0, private_config.get('proactive_unanswered_backoff_factor', 1.5))
                return self._check_limits(session, state, settings, now, dt, unanswered_backoff=backoff)
            if not (config.get('enabled') and config.get('allow_private')
                    and state.get('user_id') in config.get('target_private_users', ())):
                return False, 'private_disabled'
            if paused:
                return False, 'paused'
            if busy:
                return False, 'busy'
            now, dt = _clock(now, dt)
            if private_config.get('quiet_enabled') and is_in_quiet_hours(dt, private_config):
                return False, 'quiet_hours'
        if not config['enabled']:
            return False, 'disabled'
        if paused:
            return False, 'paused'
        if busy:
            return False, 'busy'
        if state.get('is_private'):
            if not config['allow_private'] or state['user_id'] not in config['target_private_users']:
                return False, 'private_disabled'
        else:
            targets = config['target_groups'] or allowed_groups
            if targets and state.get('group_id') not in targets:
                return False, 'group_not_targeted'
        now, dt = _clock(now, dt)
        return self._check_limits(session, state, config, now, dt)

    def _check_limits(self, session, state, config, now, dt, *, unanswered_backoff=1.0):
        start_min = parse_clock_minutes(config.get('active_start_time'), config.get('active_start_hour', 10))
        end_min = parse_clock_minutes(config.get('active_end_time'), config.get('active_end_hour', 23))
        if not is_in_active_window(dt, start_min, end_min):
            return False, 'outside_active_hours'
        if self.store.daily_sent_count(session, dt.date().isoformat()) >= config['daily_max']:
            return False, 'daily_limit_reached'
        last_sent = state.get('last_proactive_ts', 0)
        limit = config['max_consecutive_unanswered']
        unanswered = state.get('consecutive_unanswered', 0)
        capped = limit > 0 and unanswered >= limit
        min_interval = config['min_interval_hours'] * 3600
        if not capped and min_interval > 0 and unanswered_backoff > 1:
            try:
                min_interval *= unanswered_backoff ** unanswered
            except OverflowError:
                min_interval = float('inf')
        if (last_sent or state.get('daily_date')) and now - last_sent < min_interval:
            return False, 'min_interval_not_met'
        if capped:
            return False, 'unanswered_limit'
        last_human = state.get('last_human_ts', 0)
        idle = now - last_human
        if idle < config['idle_min_minutes'] * 60:
            return False, 'not_idle_enough'
        max_idle = config['idle_max_hours']
        if max_idle > 0 and idle > max_idle * 3600:
            return False, 'too_stale'
        return True, 'ok'

    def snapshot(self, config, *, now=None, dt=None, private_config=None):
        now, dt = _clock(now, dt)
        today = dt.date().isoformat()
        sessions = {}
        for session, state in self.store.sessions.items():
            eligible, reason = self.check_eligibility(session, config, now=now, dt=dt, private_config=private_config)
            sessions[session] = dict(state, daily_date=today, daily_count=self.store.daily_sent_count(session, today),
                                     eligible=eligible, reason=reason)
        return {'sessions': sessions, 'today_total': self.store.global_daily_count(today),
                'group_today_total': self.store.group_daily_count(today),
                'private_today_total': self.store.private_daily_count(today),
                'records': [record.copy() for record in self.store.records]}
