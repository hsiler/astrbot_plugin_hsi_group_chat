"""Local emotion, similarity filtering, typo simulation, and typing delay."""

import asyncio
import json
import random
import re
import unicodedata
from functools import lru_cache
from itertools import groupby

MEME = re.compile(r'&&[^\r\n]*?&&')
PROTECTED = re.compile(
    r'&&[^\r\n]*?&&'
    r'|^[ \t]*(?P<fence>(?P<backtick>`){3,}|~{3,})(?(backtick)(?!`)|(?!~))[^\r\n]*(?:\r?\n|\Z)'
    r'[\s\S]*?(?:^[ \t]*(?P=fence)(?(backtick)`*|~*)[ \t]*(?=\r?$)|\Z)'
    r'|(?<!`)(?P<inline>`+)(?!`)[^\r\n]*?(?:(?<!`)(?P=inline)(?!`)|(?=\r?$))'
    r'|(?:https?://|ftp://|www\.)[^\s<>`，。！？、；（）]+',
    re.I | re.M,
)
CLAUSE = re.compile(r'[，。！？、,.!?;；\n]|但是|不过|然而')
HAN = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')


def normalize(text):
    plain = unicodedata.normalize('NFKC', MEME.sub('', text)).casefold()
    return ''.join(ch for ch in plain if unicodedata.category(ch)[0] in {'L', 'N'})


def similarity(left, right):
    left, right = normalize(left), normalize(right)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    a = {left[i:i + 2] for i in range(len(left) - 1)}
    b = {right[i:i + 2] for i in range(len(right) - 1)}
    return len(a & b) / len(a | b) if a or b else 0.0


@lru_cache(maxsize=16)
def _negation_regex(words: tuple[str, ...]):
    negations = '|'.join(re.escape(word.casefold()) for word in words if word)
    if not negations:
        return None
    return re.compile(
        rf'(?:{negations})\s*(?:(?:觉得|感到|感觉|很|太|特别|十分|非常|怎么|那么|有点)\s*)*$'
    )


@lru_cache(maxsize=8)
def _parse_homophones(raw: str):
    return json.loads(raw)


def track_emotion(text, config):
    if not config['emotion_enabled']:
        return '平静'
    scores = {'开心': 0, '难过': 0, '生气': 0}
    negated = _negation_regex(tuple(config['emotion_negations']))
    for clause in CLAUSE.split(PROTECTED.sub(' ', text).casefold()):
        for emotion, field in (('开心', 'happy'), ('难过', 'sad'), ('生气', 'angry')):
            for keyword in config[f'emotion_{field}_words']:
                for match in re.finditer(re.escape(keyword.casefold()), clause):
                    if negated is None or not negated.search(clause[:match.start()]):
                        scores[emotion] += 1
    best = max(scores, key=scores.get)
    return best if scores[best] else '平静'


def insert_typos(text, config, rng=random):
    if not config['typo_enabled'] or not config['typo_rate'] or not config['typo_max_count']:
        return text
    if len(text) < config['typo_min_length'] or len(HAN.findall(PROTECTED.sub('', text))) < config['typo_min_chinese_chars']:
        return text
    homophones = _parse_homophones(config['typo_homophones'])
    candidates = []
    end = 0
    for protected in (*PROTECTED.finditer(text), None):
        boundary = len(text) if protected is None else protected.start()
        candidates.extend(index for index in range(end, boundary)
                          if homophones.get(text[index]))
        if protected is not None:
            end = protected.end()
    selected = [index for index in candidates if rng.random() < min(1.0, config['typo_rate'])]
    if not selected:
        return text
    limit = config['typo_max_count']
    selected_set = set(selected)
    if len(selected) < min(config['typo_min_count'], limit):
        remaining = [index for index in candidates if index not in selected_set]
        selected.extend(rng.sample(remaining, min(len(remaining), config['typo_min_count'] - len(selected))))
    if len(selected) > limit:
        selected = rng.sample(selected, limit)
    chars = list(text)
    for index in selected:
        chars[index] = rng.choice(homophones[chars[index]])
    return ''.join(chars)


class PostProcessor:
    async def decorate(self, chain, config, recent, *, skip_typing_delay=False):
        original = ''.join(part.text for part in chain if type(part).__name__ == 'Plain')
        text_key = normalize(original)
        count = config['dedupe_recent']
        duplicate = bool(config['dedupe_enabled'] and count and text_key and any(
            similarity(original, previous) >= config['dedupe_threshold'] for previous in list(recent)[-count:]
        ))
        kept = []
        for plain, members in groupby(chain, key=lambda part: type(part).__name__ == 'Plain'):
            parts = list(members)
            if not plain:
                kept.extend(parts)
                continue
            combined = ''.join(part.text for part in parts)
            spans = [match.span() for match in MEME.finditer(combined)] if duplicate else ()
            transformed = combined if duplicate else insert_typos(combined, config)
            start = 0
            for part in parts:
                end = start + len(part.text)
                part.text = (''.join(combined[max(start, a):min(end, b)] for a, b in spans if a < end and b > start)
                             if duplicate else transformed[start:end])
                if part.text:
                    kept.append(part)
                start = end
        chain[:] = kept
        text = ''.join(part.text for part in chain if type(part).__name__ == 'Plain')
        visible = MEME.sub('', text).strip()
        if not skip_typing_delay and visible and config['typing_enabled'] and config['typing_speed'] > 0:
            await asyncio.sleep(min(config['typing_max_delay'], len(visible) / config['typing_speed']))
        return text, duplicate
