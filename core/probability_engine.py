"""Per-group, local-only conversation rhythm and explainable probability."""

from collections import deque
import re
from dataclasses import dataclass, field


def clamp(value):
    return max(0.0, min(1.0, value))


def has_question(lower, words):
    return '?' in lower or '？' in lower or any(word.casefold() in lower for word in words)


def matching_interest_words(lower, words):
    return tuple(word for word in words if word.casefold() in lower)


@dataclass
class RhythmState:
    last_reply: float | None = None
    last_candidate: float | None = None
    after_turns_left: int = 0
    after_reply_hold_until: float = 0.0
    after_reply_until: float = 0.0
    after_reply_decay_duration: float = 0.0
    streak: int = 0
    rejected: int = 0
    silence_until: float = 0.0
    silence_left: int = 0
    refusal_until: float = 0.0
    arrivals: deque = field(default_factory=deque)
    replies: deque = field(default_factory=deque)


@dataclass(frozen=True)
class ProbabilityBreakdown:
    base: float
    after_reply: float
    after_turns_left: int
    quality: float
    interest: float
    interest_hits: tuple[str, ...]
    multiplier: float
    density_count: int
    density_factor: float
    fatigue_level: str
    fatigue_streak: int
    fatigue_penalty: float
    frequency_factor: float
    observed_rate: float | None
    silence_seconds: float
    silence_messages: int
    blocked: str | None
    strong: bool
    probability: float
    content: float = 0.0
    idle: float = 0.0


_SYMBOLS = re.compile(r'[\s\W_]+', re.UNICODE)


def content_length(text):
    """Rough count of meaningful characters, ignoring punctuation, emoji and placeholders."""
    text = re.sub(r'\[[^\]]{1,12}\]|@\S+', '', text)
    return len(_SYMBOLS.sub('', text))


class ProbabilityEngine:
    @staticmethod
    def _prune(state, now, config):
        window = max(config['frequency_window'], config['density_window'], 1.0)
        for timestamps in (state.arrivals, state.replies):
            while timestamps and timestamps[0] <= now - window:
                timestamps.popleft()

    def observe(self, state, now, config):
        self._prune(state, now, config)
        state.arrivals.append(now)
        if state.last_reply is not None and now - state.last_reply >= config['fatigue_reset_seconds']:
            state.streak = 0
        if state.after_reply_until and now >= state.after_reply_until:
            state.after_turns_left = 0
            state.after_reply_hold_until = 0.0
            state.after_reply_until = 0.0
            state.after_reply_decay_duration = 0.0
        if now >= state.silence_until:
            state.silence_left = 0

    def sent(self, state, now, config, *, after_reply_window=None, after_reply_decay_window=None):
        self._prune(state, now, config)
        if state.last_reply is None or now - state.last_reply >= config['fatigue_reset_seconds']:
            state.streak = 0
        state.last_reply = now
        state.replies.append(now)
        state.streak += 1
        state.after_turns_left = config['after_reply_turns']
        default_hold = config.get('after_reply_minutes', 10.0) * 60
        default_decay = config.get('after_reply_decay_minutes', 20.0) * 60
        hold = default_hold if after_reply_window is None else max(float(after_reply_window), 0.0)
        decay = default_decay if after_reply_decay_window is None else max(float(after_reply_decay_window), 0.0)
        total = hold + decay
        state.after_reply_hold_until = now + hold if total > 0 else 0.0
        state.after_reply_until = now + total if total > 0 else 0.0
        state.after_reply_decay_duration = decay if total > 0 else 0.0
        state.rejected = state.silence_left = 0
        state.silence_until = 0.0

    @staticmethod
    def refusal(state, now, seconds):
        state.refusal_until = max(state.refusal_until, now + seconds)

    @staticmethod
    def decision(state, now, config, accepted):
        state.last_candidate = now
        if accepted:
            state.rejected = 0
            return
        state.rejected += 1
        if config['silence_enabled'] and state.rejected >= max(1, config['silence_after']):
            state.silence_until = now + config['silence_seconds']
            state.silence_left = config['silence_messages']
            state.rejected = 0

    @staticmethod
    def advance(state, breakdown):
        state.after_turns_left = max(0, state.after_turns_left - 1)
        if breakdown.blocked == 'silence':
            state.silence_left = max(0, state.silence_left - 1)

    def evaluate(self, state, text, now, config, *, multiplier=1.0, strong=False):
        lower = text.strip().casefold()
        quality = 0.0
        water = False
        if config['quality_enabled'] and lower:
            if has_question(lower, config['question_words']):
                quality += config['question_boost']
            elif len(lower) <= 2 or lower.strip('，。！？!?.,~～ ') in {word.casefold() for word in config['water_words']}:
                quality -= config['water_penalty']
                water = True
        # Substantive chatter (not water, enough real characters) is a little more worth joining.
        content = (config.get('content_boost', 0.0)
                   if not water and content_length(lower) >= max(1, config.get('content_min_chars', 6)) else 0.0)
        # A bot that has been quiet in this group for a while may chime in a bit more readily on real chatter.
        idle_after = config.get('idle_boost_minutes', 0.0) * 60
        idle = (config.get('idle_boost', 0.0)
                if not water and lower and idle_after > 0
                and (state.last_reply is None or now - state.last_reply >= idle_after) else 0.0)
        hits = matching_interest_words(lower, config['interest_words'])
        interest = config['interest_boost'] if hits else 0.0
        base = clamp(config['base_probability'])
        recent_reply = state.last_reply is not None and now - state.last_reply < config['fatigue_reset_seconds']
        default_hold = config.get('after_reply_minutes', 10.0) * 60
        default_decay = config.get('after_reply_decay_minutes', 20.0) * 60
        if state.after_reply_until > 0:
            hold_until = state.after_reply_hold_until
            total_until = state.after_reply_until
            decay_duration = state.after_reply_decay_duration
        elif state.last_reply is not None and (default_hold + default_decay) > 0:
            hold_until = state.last_reply + default_hold
            total_until = hold_until + default_decay
            decay_duration = default_decay
        else:
            hold_until = total_until = decay_duration = 0.0
        time_active = total_until > 0 and now < total_until
        turns_left = state.after_turns_left if time_active else 0
        if turns_left > 0:
            if now <= hold_until:
                ratio = 1.0
            elif decay_duration > 0:
                ratio = clamp((total_until - now) / decay_duration)
            else:
                ratio = 0.0
            after_reply = max(0.0, clamp(config['after_reply_probability']) - base) * ratio
        else:
            after_reply = 0.0
        streak = state.streak if recent_reply else 0
        fatigue, penalty = 'none', 0.0
        if config['fatigue_enabled']:
            for level in ('heavy', 'medium', 'light'):
                if streak >= max(1, config[f'fatigue_{level}']):
                    fatigue, penalty = level, config[f'fatigue_{level}_penalty']
                    break
        density_count = sum(ts > now - config['density_window'] for ts in state.replies)
        density_factor = 1.0
        density_cap = max(1, config['density_max_replies'])
        if config['density_enabled']:
            soft = min(density_cap - 1, density_cap * clamp(config['density_soft_ratio']))
            density_factor = clamp((density_cap - density_count) / (density_cap - soft))
        frequency_factor, observed = 1.0, None
        if config['frequency_enabled']:
            since = now - config['frequency_window']
            arrivals = sum(ts > since for ts in state.arrivals)
            if arrivals >= max(1, config['frequency_min_messages']):
                observed = sum(ts > since for ts in state.replies) / arrivals
                target = clamp(config['frequency_target'])
                if observed > target * 1.25:
                    frequency_factor = min(1.0, config['frequency_decrease_factor'])
                elif observed < target * 0.75:
                    frequency_factor = max(1.0, config['frequency_increase_factor'])
        silence_seconds = max(0.0, state.silence_until - now) if config['silence_enabled'] and state.silence_left else 0.0
        blocked = None
        if now < state.refusal_until:
            blocked = 'refusal_cooldown'
        elif density_factor == 0:
            blocked = 'density_cap'
        elif not strong:
            if silence_seconds:
                blocked = 'silence'
            elif state.last_candidate is not None and now - state.last_candidate < config['candidate_cooldown']:
                blocked = 'candidate_cooldown'
        factor = clamp(multiplier)
        probability = (base + after_reply + quality + interest + content + idle - penalty) * factor * density_factor * frequency_factor
        final = 0.0 if blocked else 1.0 if strong else clamp(probability)
        return ProbabilityBreakdown(base, after_reply, turns_left, quality, interest, hits, factor, density_count,
                                    density_factor, fatigue, streak, penalty, frequency_factor, observed,
                                    silence_seconds, state.silence_left if silence_seconds else 0, blocked, strong, final,
                                    content, idle)
