"""Voice mode decision state machine and OpenAI-compatible TTS HTTP client."""

from __future__ import annotations

import asyncio
import json
import random
import re
import tempfile
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse
from uuid import uuid4

if TYPE_CHECKING:
    import aiohttp

from .config import DEFAULTS

_TEMP_AUDIO_NAME_RE = re.compile(r'^voice_[A-Za-z0-9_.-]+\.(mp3|wav|opus)$')

_MEME_TAG_RE = re.compile(r'&&[^&\n]{1,40}&&')
_AT_TAG_RE = re.compile(r'\[[Aa][Tt]:[^\]]*\]')
_FENCED_CODE_RE = re.compile(r'(```|~~~)[\s\S]*?\1')
_INLINE_CODE_RE = re.compile(r'`[^`\n]+`')
_MD_LINK_RE = re.compile(r'\[([^\[\]\n]{1,80})\]\((https?://[^)\s]+)\)', re.IGNORECASE)
_MD_EMPH_RE = re.compile(r'(\*\*|__|~~)(.+?)\1')
_URL_RE = re.compile(r'https?://\S+', re.IGNORECASE)
_LIST_LINE_RE = re.compile(r'^\s*(?:[-*•·]|\d+[.)、])\s+\S')
_STAGE_DIR_RE = re.compile(r'（[^（）\n]{1,30}）|\([^()\n]{1,30}\)')
_PUNCT_ONLY_RE = re.compile(r'[\s\W_]+', re.UNICODE)
_VOICE_TAG_RE = re.compile(r'^\s*[\[【]\s*voice\s*[\]】]\s*[:：]?\s*', re.IGNORECASE)
_ANY_VOICE_TAG_RE = re.compile(r'[\[【]\s*voice\s*[\]】]', re.IGNORECASE)

_MIME_TYPES = {
    'mp3': 'audio/mpeg',
    'wav': 'audio/wav',
    'opus': 'audio/ogg',
}

VOICE_MODE_CUE = (
    '[当前语音模式已开启：本条回复会直接转成语音条发给对方，'
    '请像发 QQ/微信 语音一样用自然简短的口语说话（一般 1~3 句、控制在 80 字内），'
    '不要说“我发不了语音/没开麦”，不要用括号动作描写、Markdown 格式或分点列表]'
)

VOICE_MODEL_TRIGGER_CUE = (
    '[语音技能提示：你拥有主动发语音的能力。平时请正常打字回复；'
    '仅当对方明确想听你说话，或某句简短口语（80字内）用语音说特别亲切自然时，'
    '可以在整条回复最开头加上 [VOICE]（不要加括号动作描写或 Markdown），'
    '系统会自动把这句话转成语音条发送。不要频繁使用]'
)


def extract_voice_tag(text: str) -> tuple[bool, str]:
    """Detect and strip a leading [VOICE] tag from model output."""
    if not isinstance(text, str) or not text:
        return False, ''
    matched = bool(_VOICE_TAG_RE.match(text))
    if matched:
        stripped = _VOICE_TAG_RE.sub('', text, count=1)
        stripped = _ANY_VOICE_TAG_RE.sub('', stripped).strip()
        return True, stripped
    if _ANY_VOICE_TAG_RE.search(text):
        return False, _ANY_VOICE_TAG_RE.sub('', text).strip()
    return False, text


@dataclass
class VoiceWindowState:
    active_until: float = 0.0
    cooldown_until: float = 0.0
    started_at: float = 0.0
    window_replies: int = 0
    daily_date: str = ''
    daily_count: int = 0
    manual: bool = False
    last_model_trigger_ts: float = 0.0


@dataclass
class VoiceDecision:
    use_voice: bool
    reason: str
    cleaned_text: str = ''
    window_key: str = ''
    window_state: VoiceWindowState | None = None
    allow_model_tag: bool = False


@dataclass
class VoiceRecord:
    timestamp: float
    session_key: str
    target_name: str
    is_private: bool
    source: str
    status: str
    reason: str
    text_preview: str
    elapsed_ms: float = 0.0
    size_bytes: int = 0
    error: str = ''
    audio_file: str = ''


def _clock(now=None, dt=None):
    if now is None:
        now = time.time() if dt is None else dt.timestamp()
    return now, datetime.fromtimestamp(now) if dt is None else dt


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or '').strip().lower()
    return host in {'127.0.0.1', 'localhost', '::1', '0.0.0.0'}


def _health_url(api_base_url: str) -> str:
    base = (api_base_url or '').strip().rstrip('/')
    if not base:
        return ''
    if base.endswith('/audio/speech'):
        base = base[:-len('/audio/speech')].rstrip('/')
    if base.endswith('/v1'):
        base = base[:-3].rstrip('/')
    return f'{base}/health'


def _models_url(api_base_url: str) -> str:
    base = (api_base_url or '').strip().rstrip('/')
    if not base:
        return ''
    if base.endswith('/audio/speech'):
        base = base[:-len('/audio/speech')].rstrip('/')
    return f'{base}/models'


def _speech_url(api_base_url: str) -> str:
    base = (api_base_url or '').strip().rstrip('/')
    if not base:
        return ''
    if base.endswith('/audio/speech'):
        return base
    return f'{base}/audio/speech'


def clean_voice_text(text: str, *, strip_stage_directions: bool = False) -> str:
    """Strip non-spoken tokens such as meme tags, mentions, code blocks, Markdown, and URLs."""
    if not isinstance(text, str):
        return ''
    cleaned = _FENCED_CODE_RE.sub(' ', text)
    cleaned = _MEME_TAG_RE.sub(' ', cleaned)
    cleaned = _AT_TAG_RE.sub(' ', cleaned)
    cleaned = _MD_LINK_RE.sub(r'\1', cleaned)
    cleaned = _URL_RE.sub(' ', cleaned)
    cleaned = _INLINE_CODE_RE.sub(lambda m: m.group(0).strip('`'), cleaned)
    cleaned = _MD_EMPH_RE.sub(r'\2', cleaned)
    if strip_stage_directions:
        cleaned = _STAGE_DIR_RE.sub(' ', cleaned)
    cleaned = re.sub(r'[ \t]+', ' ', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()


class VoiceEngine:
    """Pure state machine for voice windows plus async OpenAI-compatible TTS client."""

    def __init__(self, data_dir: str | Path | None = None, *, temp_ttl_seconds: float = 1800.0):
        base = Path(data_dir) if data_dir is not None else Path(tempfile.gettempdir()) / 'astrbot_plugin_hsi_group_chat'
        self.data_dir = base
        self.state_path = base / 'voice_state.json'
        self.temp_dir = base / 'voice_tmp'
        self.temp_ttl_seconds = float(temp_ttl_seconds)
        self.windows: dict[str, VoiceWindowState] = {}
        self.records: list[dict] = []
        self.daily_date: str = ''
        self.daily_count: int = 0
        self._health_cache: tuple[str, float, bool] | None = None
        self._health_cache_ttl: float = 15.0
        self._loopback_session: aiohttp.ClientSession | None = None
        self._remote_session: aiohttp.ClientSession | None = None
        self._load_state()

    def _load_state(self):
        if not self.state_path.exists():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding='utf-8'))
            if not isinstance(raw, dict):
                return
            self.daily_date = str(raw.get('daily_date') or '')
            self.daily_count = max(0, int(raw.get('daily_count') or 0))
            for key, item in (raw.get('windows') or {}).items():
                if isinstance(key, str) and isinstance(item, dict):
                    self.windows[key] = VoiceWindowState(
                        active_until=float(item.get('active_until') or 0.0),
                        cooldown_until=float(item.get('cooldown_until') or 0.0),
                        started_at=float(item.get('started_at') or 0.0),
                        window_replies=max(0, int(item.get('window_replies') or 0)),
                        daily_date=str(item.get('daily_date') or ''),
                        daily_count=max(0, int(item.get('daily_count') or 0)),
                        manual=bool(item.get('manual', False)),
                        last_model_trigger_ts=float(item.get('last_model_trigger_ts') or 0.0),
                    )
            loaded_records = raw.get('records')
            if isinstance(loaded_records, list):
                self.records = [item for item in loaded_records if isinstance(item, dict)][-30:]
        except (OSError, ValueError, TypeError):
            return

    def _save_state(self):
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                'daily_date': self.daily_date,
                'daily_count': self.daily_count,
                'windows': {key: asdict(state) for key, state in self.windows.items()},
                'records': self.records[-30:],
            }
            with tempfile.NamedTemporaryFile(dir=self.data_dir, encoding='utf-8', mode='w', delete=False) as file:
                tmp = Path(file.name)
                try:
                    json.dump(payload, file, ensure_ascii=False)
                    file.close()
                    tmp.replace(self.state_path)
                finally:
                    tmp.unlink(missing_ok=True)
        except OSError:
            return

    def _rollover_daily(self, today: str):
        if self.daily_date != today:
            self.daily_date = today
            self.daily_count = 0
        for state in self.windows.values():
            if state.daily_date != today:
                state.daily_date = today
                state.daily_count = 0

    @staticmethod
    def window_key_for(session_key: str, cfg: Mapping) -> str:
        if cfg.get('window_scope', 'per_session') == 'global':
            return 'global'
        return session_key or 'global'

    @staticmethod
    def is_eligible_text(text: str, cfg: Mapping) -> tuple[bool, str]:
        """Validate whether text is suitable for voice synthesis."""
        if not isinstance(text, str) or not text.strip():
            return False, 'empty_text'
        if cfg.get('skip_structured_list', True):
            if _FENCED_CODE_RE.search(text):
                return False, 'code_block'
            urls = _URL_RE.findall(text)
            if any(len(url) >= 35 for url in urls):
                return False, 'long_url'
            list_lines = sum(1 for line in text.splitlines() if _LIST_LINE_RE.match(line))
            if list_lines >= 3:
                return False, 'structured_list'
        strip_stage = bool(cfg.get('strip_stage_directions', True))
        spoken = clean_voice_text(text, strip_stage_directions=strip_stage)
        if not spoken or not _PUNCT_ONLY_RE.sub('', spoken):
            return False, 'empty_or_punctuation'
        char_count = len(re.sub(r'\s+', '', spoken))
        min_chars = int(cfg.get('min_chars', DEFAULTS['voice']['min_chars']))
        max_chars = int(cfg.get('max_chars', DEFAULTS['voice']['max_chars']))
        if min_chars > 0 and char_count < min_chars:
            return False, 'too_short'
        if max_chars > 0 and char_count > max_chars:
            return False, 'too_long'
        return True, 'ok'

    def can_model_trigger(
        self,
        session_key: str,
        is_private: bool,
        platform: str,
        cfg: Mapping,
        *,
        now: float | None = None,
        dt: datetime | None = None,
    ) -> bool:
        """Return whether the model is allowed to self-trigger voice via [VOICE] right now."""
        now, dt = _clock(now, dt)
        today = dt.date().isoformat()
        self._rollover_daily(today)
        defaults = DEFAULTS['voice']
        if not cfg.get('enabled', False) or not cfg.get('allow_model_trigger', True):
            return False
        excluded = {str(p).strip().lower() for p in (cfg.get('exclude_platforms') or ()) if str(p).strip()}
        if platform and platform.strip().lower() in excluded:
            return False
        scope = cfg.get('scope', defaults['scope'])
        if (scope == 'private_only' and not is_private) or (scope == 'group_only' and is_private):
            return False
        daily_limit = int(cfg.get('daily_limit', defaults['daily_limit']))
        if daily_limit > 0 and self.daily_count >= daily_limit:
            return False
        cooldown_min = max(0, int(cfg.get('model_trigger_cooldown_minutes', defaults['model_trigger_cooldown_minutes'])))
        if cooldown_min > 0:
            wkey = self.window_key_for(session_key, cfg)
            state = self.windows.get(wkey)
            if state is not None and state.last_model_trigger_ts > 0 and (now - state.last_model_trigger_ts) < cooldown_min * 60.0:
                return False
        return True

    def mark_model_triggered(self, window_key: str, *, now: float | None = None):
        now = time.time() if now is None else float(now)
        today = datetime.fromtimestamp(now).date().isoformat()
        self._rollover_daily(today)
        state = self.windows.setdefault(window_key or 'global', VoiceWindowState(daily_date=today))
        state.last_model_trigger_ts = now
        self._save_state()

    def _decide_core(
        self,
        session_key: str,
        is_private: bool,
        platform: str,
        cfg: Mapping,
        *,
        text: str | None = None,
        now: float | None = None,
        dt: datetime | None = None,
        rng=None,
        count_on_use: bool = False,
        compute_model_tag: bool = False,
        user_sent_voice: bool = False,
    ) -> VoiceDecision:
        """Unified state-machine evaluator shared by decide_turn() and decide()."""
        rng = random if rng is None else rng
        now, dt = _clock(now, dt)
        today = dt.date().isoformat()
        dirty = self.daily_date != today
        self._rollover_daily(today)

        defaults = DEFAULTS['voice']
        wkey = self.window_key_for(session_key, cfg)
        state = self.windows.get(wkey)

        if not cfg.get('enabled', False):
            return VoiceDecision(False, 'disabled', window_key=wkey, window_state=state)

        excluded = {str(p).strip().lower() for p in (cfg.get('exclude_platforms') or ()) if str(p).strip()}
        if platform and platform.strip().lower() in excluded:
            return VoiceDecision(False, 'platform_excluded', window_key=wkey, window_state=state)

        scope = cfg.get('scope', defaults['scope'])
        if (scope == 'private_only' and not is_private) or (scope == 'group_only' and is_private):
            return VoiceDecision(False, 'scope_excluded', window_key=wkey, window_state=state)

        daily_limit = int(cfg.get('daily_limit', defaults['daily_limit']))
        mode = cfg.get('mode', defaults['mode'])
        global_state = self.windows.get('global') if wkey != 'global' else None
        manual_local_active = state is not None and state.manual and state.active_until > now
        manual_global_active = global_state is not None and global_state.manual and global_state.active_until > now
        high_priority_override = manual_local_active or manual_global_active or mode == 'always'

        if not high_priority_override and daily_limit > 0 and self.daily_count >= daily_limit:
            return VoiceDecision(False, 'daily_limit_reached', window_key=wkey, window_state=state)

        cleaned = ''
        if text is not None:
            eligible, text_reason = self.is_eligible_text(text, cfg)
            if not eligible:
                return VoiceDecision(False, text_reason, window_key=wkey, window_state=state)
            cleaned = clean_voice_text(
                text,
                strip_stage_directions=bool(cfg.get('strip_stage_directions', defaults['strip_stage_directions'])),
            )

        created_state = state is None
        if state is None:
            state = VoiceWindowState(daily_date=today)
            self.windows[wkey] = state
        elif state.daily_date != today:
            state.daily_date = today
            state.daily_count = 0
            dirty = True

        before_snapshot = (state.active_until, state.cooldown_until, state.started_at, state.manual, state.window_replies)
        boost = max(1.0, float(cfg.get('reply_to_voice_boost', defaults['reply_to_voice_boost']))) if user_sent_voice else 1.0
        use_voice = False
        reason = 'mode_off'
        active_window_owner = state

        # Highest priority: active manual window (local or global) and 'always' mode bypass daily limit.
        if manual_local_active:
            use_voice = True
            reason = 'manual_window'
        elif manual_global_active:
            use_voice = True
            reason = 'manual_window'
            active_window_owner = global_state
        elif mode == 'always':
            use_voice = True
            reason = 'always'
        elif mode == 'off':
            if state.manual and state.active_until > 0 and now >= state.active_until:
                state.active_until = 0.0
                state.manual = False
            use_voice = False
            reason = 'mode_off'
        elif mode == 'per_reply_prob':
            prob = min(1.0, float(cfg.get('per_reply_probability', defaults['per_reply_probability'])) * boost)
            if rng.random() < prob:
                use_voice = True
                reason = 'reply_to_voice_hit' if user_sent_voice and boost > 1.0 else 'per_reply_hit'
            else:
                use_voice = False
                reason = 'per_reply_miss'
        elif mode == 'random_window':
            use_voice, reason = self._decide_random_window(
                state, cfg, now, rng, prob_multiplier=boost, user_sent_voice=user_sent_voice,
            )

        if use_voice and count_on_use:
            self.daily_count += 1
            state.daily_count += 1
            if active_window_owner.active_until > now:
                active_window_owner.window_replies += 1
            dirty = True

        after_snapshot = (state.active_until, state.cooldown_until, state.started_at, state.manual, state.window_replies)
        if dirty or after_snapshot != before_snapshot:
            self._save_state()
        elif created_state and not use_voice and state.active_until == 0.0 and state.cooldown_until == 0.0:
            # Avoid persisting empty idle shell entries on pure misses.
            self.windows.pop(wkey, None)

        owner_key = 'global' if active_window_owner is global_state else wkey
        allow_tag = (
            False if (use_voice or not compute_model_tag)
            else self.can_model_trigger(session_key, is_private, platform, cfg, now=now, dt=dt)
        )
        return VoiceDecision(
            use_voice, reason, cleaned_text=cleaned, window_key=owner_key,
            window_state=active_window_owner, allow_model_tag=allow_tag,
        )

    def decide_turn(
        self,
        session_key: str,
        is_private: bool,
        platform: str,
        cfg: Mapping,
        *,
        now: float | None = None,
        dt: datetime | None = None,
        rng=None,
        user_sent_voice: bool = False,
    ) -> VoiceDecision:
        """Pre-LLM turn decision (no text check yet, no daily count increment yet)."""
        return self._decide_core(
            session_key, is_private, platform, cfg, text=None, now=now, dt=dt, rng=rng,
            count_on_use=False, compute_model_tag=True, user_sent_voice=user_sent_voice,
        )

    def commit_sent(self, window_key: str, *, now: float | None = None, dt: datetime | None = None):
        """Increment daily and window counters when synthesis is actually attempted."""
        now, dt = _clock(now, dt)
        today = dt.date().isoformat()
        self._rollover_daily(today)
        self.daily_count += 1
        state = self.windows.setdefault(window_key or 'global', VoiceWindowState(daily_date=today))
        if state.daily_date != today:
            state.daily_date = today
            state.daily_count = 0
        state.daily_count += 1
        if state.active_until > now:
            state.window_replies += 1
        self._save_state()

    def decide(
        self,
        session_key: str,
        text: str,
        is_private: bool,
        platform: str,
        cfg: Mapping,
        *,
        now: float | None = None,
        dt: datetime | None = None,
        rng=None,
        count_on_use: bool = True,
        user_sent_voice: bool = False,
    ) -> VoiceDecision:
        """Decide whether a reply should be sent as voice, updating window state."""
        return self._decide_core(
            session_key, is_private, platform, cfg, text=text, now=now, dt=dt, rng=rng,
            count_on_use=count_on_use, compute_model_tag=False, user_sent_voice=user_sent_voice,
        )

    def _decide_random_window(
        self,
        state: VoiceWindowState,
        cfg: Mapping,
        now: float,
        rng,
        *,
        prob_multiplier: float = 1.0,
        user_sent_voice: bool = False,
    ) -> tuple[bool, str]:
        defaults = DEFAULTS['voice']
        in_window_prob = min(1.0, float(cfg.get('in_window_probability', defaults['in_window_probability'])) * prob_multiplier)
        trigger_prob = min(1.0, float(cfg.get('window_trigger_probability', defaults['window_trigger_probability'])) * prob_multiplier)
        dur_min = max(1, int(cfg.get('window_duration_min_minutes', defaults['window_duration_min_minutes'])))
        dur_max = max(dur_min, int(cfg.get('window_duration_max_minutes', defaults['window_duration_max_minutes'])))
        cd_min = max(0, int(cfg.get('cooldown_min_minutes', defaults['cooldown_min_minutes'])))
        cd_max = max(cd_min, int(cfg.get('cooldown_max_minutes', defaults['cooldown_max_minutes'])))

        # 1. Currently inside an active window.
        if state.active_until > 0 and now < state.active_until:
            if rng.random() < in_window_prob:
                return True, 'in_window_hit'
            return False, 'in_window_miss'

        # 2. Active window just expired -> enter cooldown.
        if state.active_until > 0 and now >= state.active_until:
            expired_at = state.active_until
            state.active_until = 0.0
            state.manual = False
            cd_minutes = cd_min if cd_max <= cd_min else (cd_min + rng.random() * (cd_max - cd_min))
            cooldown_until = expired_at + cd_minutes * 60.0
            if now < cooldown_until:
                state.cooldown_until = cooldown_until
                return False, 'window_expired_cooldown'
            state.cooldown_until = 0.0

        # 3. Currently inside cooldown.
        if state.cooldown_until > 0 and now < state.cooldown_until:
            return False, 'cooldown'
        state.cooldown_until = 0.0

        # 4. Cooldown finished or fresh session -> roll to open a new window.
        if rng.random() < trigger_prob:
            dur_minutes = dur_min if dur_max <= dur_min else (dur_min + rng.random() * (dur_max - dur_min))
            state.started_at = now
            state.active_until = now + dur_minutes * 60.0
            state.window_replies = 0
            state.manual = False
            return True, 'reply_to_voice_triggered' if user_sent_voice and prob_multiplier > 1.0 else 'window_triggered'
        return False, 'window_trigger_miss'

    def rollback_sent(self, window_key: str):
        """Undo count increments when synthesis fails and falls back to text."""
        if self.daily_count > 0:
            self.daily_count -= 1
        state = self.windows.get(window_key)
        if state is not None:
            if state.daily_count > 0:
                state.daily_count -= 1
            if state.window_replies > 0:
                state.window_replies -= 1
        self._save_state()

    def activate_window(
        self,
        session_key: str,
        minutes: float = 15.0,
        *,
        now: float | None = None,
        manual: bool = True,
    ) -> VoiceWindowState:
        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now).date().isoformat()
        self._rollover_daily(today)
        key = session_key.strip() or 'global'
        duration = max(1.0, float(minutes)) * 60.0
        state = self.windows.setdefault(key, VoiceWindowState(daily_date=today))
        state.started_at = now
        state.active_until = now + duration
        state.cooldown_until = 0.0
        state.window_replies = 0
        state.manual = manual
        self._save_state()
        return state

    def deactivate_window(self, session_key: str, *, now: float | None = None) -> VoiceWindowState:
        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now).date().isoformat()
        self._rollover_daily(today)
        key = session_key.strip() or 'global'
        state = self.windows.setdefault(key, VoiceWindowState(daily_date=today))
        state.active_until = 0.0
        state.cooldown_until = 0.0
        state.manual = False
        self._save_state()
        return state

    def record_event(
        self,
        session_key: str,
        *,
        target_name: str = '',
        is_private: bool = False,
        source: str = 'reply',
        status: str = 'sent',
        reason: str = '',
        text: str = '',
        elapsed_ms: float = 0.0,
        size_bytes: int = 0,
        error: str = '',
        audio_file: str = '',
        now: float | None = None,
    ) -> dict:
        preview = ' '.join((text or '').split())[:80]
        safe_audio = Path(audio_file).name if audio_file else ''
        if safe_audio and not _TEMP_AUDIO_NAME_RE.fullmatch(safe_audio):
            safe_audio = ''
        entry = asdict(VoiceRecord(
            timestamp=time.time() if now is None else float(now),
            session_key=session_key or 'global',
            target_name=target_name or session_key or 'global',
            is_private=bool(is_private),
            source=source,
            status=status,
            reason=reason,
            text_preview=preview,
            elapsed_ms=round(float(elapsed_ms or 0.0), 1),
            size_bytes=max(0, int(size_bytes or 0)),
            error=str(error or '')[:200],
            audio_file=safe_audio,
        ))
        self.records.append(entry)
        self.records = self.records[-30:]
        self._save_state()
        return entry

    def evaluate_probability(
        self,
        session_key: str,
        is_private: bool,
        platform: str,
        cfg: Mapping,
        *,
        now: float | None = None,
        dt: datetime | None = None,
        service_online: bool | None = None,
    ) -> dict:
        """Pure read-only calculation of the current voice probability and breakdown."""
        now, dt = _clock(now, dt)
        today = dt.date().isoformat()
        daily_count = self.daily_count if self.daily_date == today else 0
        defaults = DEFAULTS['voice']
        mode = cfg.get('mode', defaults['mode'])
        scope = cfg.get('scope', defaults['scope'])
        wkey = self.window_key_for(session_key, cfg)
        state = self.windows.get(wkey)
        global_state = self.windows.get('global') if wkey != 'global' else None

        daily_limit = int(cfg.get('daily_limit', defaults['daily_limit']))
        daily_remaining = max(0, daily_limit - daily_count) if daily_limit > 0 else -1
        allow_model = bool(cfg.get('allow_model_trigger', defaults['allow_model_trigger']))
        mt_cd_min = max(0, int(cfg.get('model_trigger_cooldown_minutes', defaults['model_trigger_cooldown_minutes'])))
        mt_cd_rem = 0.0
        if mt_cd_min > 0 and state is not None and state.last_model_trigger_ts > 0:
            mt_cd_rem = max(0.0, state.last_model_trigger_ts + mt_cd_min * 60.0 - now)

        base_info = {
            'session_key': session_key or 'global',
            'window_key': wkey,
            'mode': mode,
            'scope': scope,
            'daily_count': daily_count,
            'daily_limit': daily_limit,
            'daily_remaining': daily_remaining,
            'manual': False,
            'override_by_global': False,
            'priority_override': False,
            'remaining_seconds': 0.0,
            'cooldown_remaining_seconds': 0.0,
            'window_replies': state.window_replies if state is not None else 0,
            'window_trigger_probability': float(cfg.get('window_trigger_probability', defaults['window_trigger_probability'])),
            'in_window_probability': float(cfg.get('in_window_probability', defaults['in_window_probability'])),
            'per_reply_probability': float(cfg.get('per_reply_probability', defaults['per_reply_probability'])),
            'reply_to_voice_boost': float(cfg.get('reply_to_voice_boost', defaults['reply_to_voice_boost'])),
            'allow_model_trigger': allow_model,
            'model_trigger_ready': False,
            'model_trigger_cooldown_remaining_seconds': mt_cd_rem,
        }

        if not cfg.get('enabled', False):
            return {**base_info, 'probability': 0.0, 'phase': 'blocked', 'reason': 'disabled', 'blocked': 'disabled'}
        excluded = {str(p).strip().lower() for p in (cfg.get('exclude_platforms') or ()) if str(p).strip()}
        if platform and platform.strip().lower() in excluded:
            return {**base_info, 'probability': 0.0, 'phase': 'blocked', 'reason': 'platform_excluded', 'blocked': 'platform_excluded'}
        if (scope == 'private_only' and not is_private) or (scope == 'group_only' and is_private):
            return {**base_info, 'probability': 0.0, 'phase': 'blocked', 'reason': 'scope_excluded', 'blocked': 'scope_excluded'}
        if service_online is False:
            return {**base_info, 'probability': 0.0, 'phase': 'blocked', 'reason': 'service_offline', 'blocked': 'service_offline'}

        mt_ready = allow_model and (daily_limit <= 0 or daily_count < daily_limit) and mt_cd_rem <= 0.0
        base_info['model_trigger_ready'] = mt_ready

        # Highest priority: manual active window (local or global) and 'always' mode bypass daily limit.
        if state is not None and state.manual and state.active_until > now:
            return {
                **base_info, 'probability': 1.0, 'phase': 'active', 'reason': 'manual_window',
                'manual': True, 'priority_override': True, 'remaining_seconds': max(0.0, state.active_until - now),
            }
        if global_state is not None and global_state.manual and global_state.active_until > now:
            return {
                **base_info, 'probability': 1.0, 'phase': 'active', 'reason': 'manual_window',
                'manual': True, 'override_by_global': True, 'priority_override': True,
                'remaining_seconds': max(0.0, global_state.active_until - now),
                'window_replies': global_state.window_replies,
            }
        if mode == 'always':
            return {**base_info, 'probability': 1.0, 'phase': 'active', 'reason': 'always', 'priority_override': True}

        if daily_limit > 0 and daily_count >= daily_limit:
            return {**base_info, 'probability': 0.0, 'phase': 'blocked', 'reason': 'daily_limit_reached', 'blocked': 'daily_limit_reached'}

        if mode == 'off':
            return {**base_info, 'probability': 0.0, 'phase': 'blocked', 'reason': 'mode_off', 'blocked': 'mode_off'}
        if mode == 'per_reply_prob':
            prob = base_info['per_reply_probability']
            return {**base_info, 'probability': prob, 'phase': 'idle', 'reason': 'per_reply_prob'}

        # random_window
        if state is not None and state.active_until > now:
            return {
                **base_info, 'probability': base_info['in_window_probability'], 'phase': 'active',
                'reason': 'in_window', 'remaining_seconds': max(0.0, state.active_until - now),
            }
        if state is not None and state.cooldown_until > now:
            return {
                **base_info, 'probability': 0.0, 'phase': 'cooldown', 'reason': 'cooldown',
                'blocked': 'cooldown', 'cooldown_remaining_seconds': max(0.0, state.cooldown_until - now),
            }
        return {
            **base_info, 'probability': base_info['window_trigger_probability'], 'phase': 'idle',
            'reason': 'ready_to_trigger',
        }

    def read_temp_audio(self, filename: str) -> tuple[bytes, str]:
        """Safely read a retained temporary audio clip by basename for Console replay."""
        name = Path(filename or '').name
        match = _TEMP_AUDIO_NAME_RE.fullmatch(name)
        if not match:
            raise ValueError('无效的语音文件名')
        path = self.temp_dir / name
        if not path.is_file():
            raise LookupError('该临时语音文件已过期清理')
        fmt = match.group(1).lower()
        return path.read_bytes(), _MIME_TYPES.get(fmt, 'audio/mpeg')

    def status_snapshot(self, cfg: Mapping, *, now: float | None = None) -> dict:
        now, dt = _clock(now, None)
        today = dt.date().isoformat()
        self._rollover_daily(today)
        windows = []
        for key, state in self.windows.items():
            if state.active_until > now:
                phase = 'active'
            elif state.cooldown_until > now:
                phase = 'cooldown'
            else:
                phase = 'idle'
            windows.append({
                'session_key': key,
                'phase': phase,
                'manual': state.manual,
                'started_at': state.started_at,
                'active_until': state.active_until if phase == 'active' else 0.0,
                'remaining_seconds': max(0.0, state.active_until - now) if phase == 'active' else 0.0,
                'cooldown_until': state.cooldown_until if phase == 'cooldown' else 0.0,
                'cooldown_remaining_seconds': max(0.0, state.cooldown_until - now) if phase == 'cooldown' else 0.0,
                'window_replies': state.window_replies,
                'daily_count': state.daily_count,
            })
        windows.sort(key=lambda item: (0 if item['phase'] == 'active' else 1 if item['phase'] == 'cooldown' else 2,
                                       -item['remaining_seconds'], item['session_key']))
        enriched_records = []
        for rec in reversed(self.records[-30:]):
            audio_file = str(rec.get('audio_file') or '')
            available = bool(audio_file and _TEMP_AUDIO_NAME_RE.fullmatch(audio_file)
                             and (self.temp_dir / audio_file).is_file())
            enriched_records.append({**rec, 'audio_available': available})
        return {
            'daily_date': self.daily_date,
            'daily_count': self.daily_count,
            'daily_limit': int(cfg.get('daily_limit', DEFAULTS['voice']['daily_limit'])),
            'windows': windows,
            'records': enriched_records,
        }

    def _get_session(self, url: str = '') -> aiohttp.ClientSession:
        import aiohttp

        if not url or _is_loopback_url(url):
            # Explicit trust_env=False for loopback addresses so local TTS bypasses system HTTP proxies.
            if self._loopback_session is None or self._loopback_session.closed:
                self._loopback_session = aiohttp.ClientSession(trust_env=False)
            return self._loopback_session
        if self._remote_session is None or self._remote_session.closed:
            self._remote_session = aiohttp.ClientSession(trust_env=True)
        return self._remote_session

    def _referenced_audio_files(self) -> set[str]:
        return {str(rec.get('audio_file') or '') for rec in self.records[-30:] if rec.get('audio_file')}

    def cleanup_expired_files(self, *, now: float | None = None):
        if not self.temp_dir.exists():
            return
        now = time.time() if now is None else now
        referenced = self._referenced_audio_files()
        for path in self.temp_dir.glob('voice_*'):
            try:
                if not path.is_file():
                    continue
                if path.name in referenced:
                    continue
                if now - path.stat().st_mtime > self.temp_ttl_seconds:
                    path.unlink(missing_ok=True)
            except OSError:
                continue

    async def synthesize_bytes(self, text: str, cfg: Mapping) -> tuple[bytes, str, float]:
        defaults = DEFAULTS['voice']
        fmt = str(cfg.get('response_format', defaults['response_format']) or 'mp3').strip().lower()
        if fmt not in _MIME_TYPES:
            fmt = 'mp3'
        api_base = str(cfg.get('api_base_url', defaults['api_base_url']) or '').strip()
        url = _speech_url(api_base)
        if not url:
            raise RuntimeError('尚未配置 OpenAI 兼容 TTS API 地址')
        api_key = str(cfg.get('api_key', defaults['api_key']) or '').strip()
        timeout_sec = max(1.0, float(cfg.get('timeout_sec', defaults['timeout_sec'])))
        spoken_text = clean_voice_text(
            text,
            strip_stage_directions=bool(cfg.get('strip_stage_directions', defaults['strip_stage_directions'])),
        ) or text
        payload = {
            'model': str(cfg.get('model', defaults['model']) or 'tts-1'),
            'voice': str(cfg.get('voice', defaults['voice']) or 'alloy'),
            'input': spoken_text,
            'response_format': fmt,
            'speed': float(cfg.get('speed', defaults['speed'])),
        }
        headers = {'Content-Type': 'application/json'}
        if api_key:
            headers['Authorization'] = f'Bearer {api_key}'

        import aiohttp

        started = time.monotonic()
        session = self._get_session(url)
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        async with session.post(url, json=payload, headers=headers, timeout=timeout) as resp:
            if resp.status >= 400:
                detail = (await resp.text())[:240].strip()
                raise RuntimeError(f'TTS HTTP {resp.status}: {detail or resp.reason}')
            audio = await resp.read()
        if not audio:
            raise RuntimeError('TTS 服务返回了空音频数据')
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
        return audio, _MIME_TYPES[fmt], elapsed_ms

    async def synthesize(self, text: str, cfg: Mapping) -> Path:
        defaults = DEFAULTS['voice']
        fmt = str(cfg.get('response_format', defaults['response_format']) or 'mp3').strip().lower()
        if fmt not in _MIME_TYPES:
            fmt = 'mp3'
        audio, _, _ = await self.synthesize_bytes(text, cfg)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.cleanup_expired_files()
        out_path = self.temp_dir / f'voice_{int(time.time() * 1000)}_{uuid4().hex[:8]}.{fmt}'
        out_path.write_bytes(audio)
        return out_path

    async def is_service_available(self, cfg: Mapping, *, force: bool = False, timeout_sec: float = 0.8) -> bool:
        """Fast cached connectivity probe so prompts never claim voice mode when TTS is offline."""
        api_base = str(cfg.get('api_base_url', DEFAULTS['voice']['api_base_url']) or '').strip()
        url = _health_url(api_base)
        if not url:
            return False
        now_mono = time.monotonic()
        if not force and self._health_cache is not None:
            cached_url, cached_ts, cached_online = self._health_cache
            if cached_url == api_base and (now_mono - cached_ts) < self._health_cache_ttl:
                return cached_online
        import aiohttp

        online = False
        session = self._get_session(url)
        effective_timeout = timeout_sec if _is_loopback_url(url) else max(timeout_sec, 3.0)
        timeout = aiohttp.ClientTimeout(total=effective_timeout)
        headers = {}
        api_key = str(cfg.get('api_key', DEFAULTS['voice']['api_key']) or '').strip()
        if api_key:
            headers['Authorization'] = f'Bearer {api_key}'
        try:
            async with session.get(url, headers=headers, timeout=timeout) as resp:
                if resp.status < 400:
                    online = True
                elif resp.status in {404, 405} and (models_url := _models_url(api_base)):
                    async with session.get(models_url, headers=headers, timeout=timeout) as mresp:
                        online = mresp.status < 400
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            online = False
        self._health_cache = (api_base, time.monotonic(), online)
        return online

    async def check_health(self, cfg: Mapping) -> dict:
        api_base = str(cfg.get('api_base_url', DEFAULTS['voice']['api_base_url']) or '').strip()
        url = _health_url(api_base)
        if not url:
            return {'online': False, 'url': '', 'latency_ms': 0.0, 'error': '尚未配置 TTS API 地址'}
        import aiohttp

        started = time.monotonic()
        headers = {}
        api_key = str(cfg.get('api_key', DEFAULTS['voice']['api_key']) or '').strip()
        if api_key:
            headers['Authorization'] = f'Bearer {api_key}'
        try:
            session = self._get_session(url)
            timeout = aiohttp.ClientTimeout(total=4.0)
            async with session.get(url, headers=headers, timeout=timeout) as resp:
                latency_ms = round((time.monotonic() - started) * 1000.0, 1)
                if resp.status in {404, 405} and (models_url := _models_url(api_base)):
                    async with session.get(models_url, headers=headers, timeout=timeout) as mresp:
                        latency_ms = round((time.monotonic() - started) * 1000.0, 1)
                        if mresp.status < 400:
                            self._health_cache = (api_base, time.monotonic(), True)
                            return {
                                'online': True,
                                'url': models_url,
                                'latency_ms': latency_ms,
                                'status': 'ok',
                                'configured_model': str(cfg.get('model', DEFAULTS['voice']['model']) or ''),
                            }
                        detail = (await mresp.text())[:180].strip()
                        self._health_cache = (api_base, time.monotonic(), False)
                        return {'online': False, 'url': models_url, 'latency_ms': latency_ms,
                                'error': f'HTTP {mresp.status}: {detail or mresp.reason}'}
                if resp.status >= 400:
                    detail = (await resp.text())[:180].strip()
                    self._health_cache = (api_base, time.monotonic(), False)
                    return {'online': False, 'url': url, 'latency_ms': latency_ms,
                            'error': f'HTTP {resp.status}: {detail or resp.reason}'}
                try:
                    data = await resp.json(content_type=None)
                except ValueError:
                    data = {'status': 'ok'}
                if not isinstance(data, dict):
                    data = {'status': str(data)}
                self._health_cache = (api_base, time.monotonic(), True)
                return {
                    'online': True,
                    'url': url,
                    'latency_ms': latency_ms,
                    'status': data.get('status', 'ok'),
                    'configured_model': str(data.get('configured_model') or cfg.get('model', DEFAULTS['voice']['model']) or ''),
                }
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            self._health_cache = (api_base, time.monotonic(), False)
            return {
                'online': False,
                'url': url,
                'latency_ms': round((time.monotonic() - started) * 1000.0, 1),
                'error': str(exc) or type(exc).__name__,
            }

    async def close(self):
        for attr in ('_loopback_session', '_remote_session'):
            session = getattr(self, attr, None)
            setattr(self, attr, None)
            if session is not None and not session.closed:
                await session.close()
        if self.temp_dir.exists():
            referenced = self._referenced_audio_files()
            for path in self.temp_dir.glob('voice_*'):
                try:
                    if path.is_file() and path.name not in referenced:
                        path.unlink(missing_ok=True)
                except OSError:
                    continue
