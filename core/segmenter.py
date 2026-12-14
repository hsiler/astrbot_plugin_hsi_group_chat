"""Pure reply segmentation and pacing; config mappings are never modified.

Lengths and search windows use Python character offsets. Protected spans may
exceed the hard limit: preserving their contents takes precedence over length.
"""

import math
import random
import re
import unicodedata


_SPLITS = ('\\n\\n', '\\n', '。', '！', '？', '；', '……', '.', '!', '?', ';', '”', '、', '，', ',')
_EXCLUDES = ('模型列表', '帮助', 'help', '指令列表', '菜单', '功能列表', '已加载的插件')
_PAIRS = {'(': ')', '[': ']', '{': '}', '（': '）', '【': '】',
          '《': '》', '〈': '〉', '「': '」', '『': '』', '“': '”',
          '‘': '’', '"': '"', "'": "'"}
_LIST_LINE_RE = re.compile(r'^\s*(?:\d+[.、)）]|[-*•])\s+')


def _get(config, key, default, *aliases):
    for name in (key,) + aliases:
        if name in config:
            return config[name]
    return default


def _number(value, default):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _symbols(value):
    if isinstance(value, str):
        value = [value]
    return tuple(dict.fromkeys(s.replace('\\n', '\n') for s in (value or ())
                               if isinstance(s, str) and s))


def _is_structured_list(text):
    list_lines = sum(1 for line in text.splitlines() if _LIST_LINE_RE.match(line))
    return list_lines >= 3


def should_skip(text, config):
    """Skip disabled, oversized (when enabled), structured lists, or excluded replies."""
    if not config.get('enabled', True):
        return True
    threshold = _number(_get(config, 'skip_longer_than', 0, 'skip_threshold'), 0)
    if threshold > 0 and len(text) > threshold:
        return True
    if config.get('skip_structured_list', True) and _is_structured_list(text):
        return True
    folded = text.casefold()
    return any(word.casefold() in folded for word in
               _symbols(config.get('exclude_keywords', _EXCLUDES)))


def _protected(text, paired):
    """Return a character mask for opaque spans (code/URL/meme) and matched pairs."""
    mask = [False] * len(text)

    def mark(start, end):
        mask[start:end] = [True] * (end - start)

    # Scan opaque regions together so code contents cannot start a URL/tag.
    opaque = re.compile(r'`{3,}|~{3,}|https?://\S+|&&', re.IGNORECASE)
    pos = 0
    while (match := opaque.search(text, pos)) is not None:
        token = match.group()
        end = match.end()
        if token.startswith(('```', '~~~')):
            closing = re.search(re.escape(token[0]) + '{' + str(len(token)) + ',}', text[end:])
            end = end + closing.end() if closing else len(text)
        elif token == '&&':
            closing = text.find('&&', end)
            end = closing + 2 if closing >= 0 else len(text)
        mark(match.start(), end)
        pos = end
    if paired:
        stack = []
        for i, char in enumerate(text):
            if mask[i]:
                continue
            if char == "'" and i > 0 and i + 1 < len(text) and text[i-1].isalnum() and text[i+1].isalnum():
                continue
            if stack and char == _PAIRS[stack[-1][0]]:
                _, start = stack.pop()
                mark(start, i + 1)
            elif char in _PAIRS:
                # Quotes contain literal brackets; nested bracket pairs remain valid.
                if not stack or stack[-1][0] not in ('"', "'", '“', '‘'):
                    stack.append((char, i))
        # Do NOT mark unmatched brackets/quotes to EOF; a stray "(" or quote must not disable splitting.
    return mask


def _logical_length(text):
    total, previous = 0, None
    for char in text:
        if char != previous or not unicodedata.category(char).startswith('P'):
            total += 1
        previous = char
    return total


def segment_text(text, config):
    """Split text by force delimiters, then preferred punctuation windows.

    Symbols are tried in configuration order within each window. Window limits
    refer to the start of a delimiter; delimiters normally stay on the left.
    ``keep_symbol`` accepts ``all``, ``none``, or ``list`` (selective discard).
    Short-tail merging only runs inside each force-split paragraph so explicit
    LLM line breaks (e.g. DeepSeek ``\\n\\n``) are never undone.
    """
    if not text:
        return []
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if should_skip(text, config):
        return [text]
    minimum = max(1, int(_number(_get(config, 'min_length', 1, 'min'), 1)))
    maximum = max(minimum, int(_number(_get(config, 'max_length', 50, 'max'), 50)))
    hard = max(maximum, int(_number(_get(config, 'hard_max_limit', 150, 'hard_max_length', 'hard_limit', 'hard_max', 'hard'), 150)))
    allow = _get(config, 'allow_exceed_max', True, 'allow_exceed')
    protect = _get(config, 'protect_paired_symbols', True, 'protect_paired', 'protect_pairs', 'protect_brackets')
    mask = _protected(text, protect)
    symbols = _symbols(config.get('split_symbols', _SPLITS))
    force = sorted(_symbols(config.get('force_split_symbols', ('\\n\\n', '\\n'))), key=len, reverse=True)
    discard = _symbols(config.get('discard_symbols', ('、', '，', '。', ',')))
    keep = _get(config, 'keep_symbol', 'all', 'keep_symbols')
    retained = _symbols(keep) if isinstance(keep, (list, tuple)) else ()
    merge_tail = bool(config.get('merge_short_tail', True))
    threshold = max(0, _number(config.get('short_tail_threshold', 8), 8))
    max_segments = max(0, int(_number(config.get('max_segments', 0), 0)))

    def free(start, end):
        return not any(mask[start:end])

    def boundary(end):
        # A cut can be at the edge of, but never inside, a protected span.
        while 0 < end < len(text) and mask[end - 1] and mask[end]:
            end += 1
        return end

    # Force delimiters are consumed, longest first, only outside protected spans.
    chunks, start, i = [], 0, 0
    while i < len(text):
        found = next((s for s in force if text.startswith(s, i) and free(i, i + len(s))), None)
        if found:
            chunks.append((start, i))
            i += len(found)
            start = i
        else:
            i += 1
    chunks.append((start, len(text)))
    result = []
    for start, stop in chunks:
        chunk_parts = []
        while start < stop:
            if stop - start <= maximum:
                end = stop
            else:
                end = None
                windows = [(start + minimum, min(start + maximum, stop), True)]
                if allow:
                    windows.append((start + maximum, min(start + hard, stop), False))
                windows.append((start, min(start + minimum, stop), True))
                for low, high, reverse in windows:
                    for symbol in symbols:
                        hits = [p for p in range(low, high)
                                if text.startswith(symbol, p) and p + len(symbol) <= stop
                                and free(p, p + len(symbol))]
                        if hits:
                            end = (hits[-1] if reverse else hits[0]) + len(symbol)
                            break
                    if end is not None:
                        break
                if end is None:
                    end = boundary(min(start + hard, stop))
                if _get(config, 'extend_trailing_symbols', True, 'extend_trailing'):
                    while end < stop and text[end] not in _PAIRS and free(end, end + 1) and unicodedata.category(text[end])[0] in 'PS':
                        end += 1
            raw_end = end
            # Remove boundary punctuation only, preserving all protected content.
            while end > start:
                candidates = discard + symbols
                if keep == 'none' and text[end - 1] not in _PAIRS and unicodedata.category(text[end - 1])[0] in 'PS':
                    candidates += (text[end - 1],)
                remove = next((s for s in sorted(set(candidates), key=len, reverse=True)
                               if end - len(s) >= start and text.endswith(s, start, end)
                               and free(end - len(s), end)
                               and (keep == 'none' or (keep == 'list' and s in discard)
                                    or (isinstance(keep, (list, tuple)) and s not in retained))), None)
                if remove is None:
                    break
                end -= len(remove)
            piece = text[start:end].strip()
            if piece:
                chunk_parts.append(piece)
            start = raw_end
        if merge_tail and len(chunk_parts) > 1 and _logical_length(chunk_parts[-1]) <= threshold:
            chunk_parts[-2:] = [chunk_parts[-2] + chunk_parts[-1]]
        result.extend(chunk_parts)
    if max_segments > 0 and len(result) > max_segments:
        result[max_segments - 1:] = ['\n'.join(result[max_segments - 1:])]
    return result


def calculate_delay(prev_seg, curr_seg, config, rng=None):
    """Compute seconds; an injected ``rng.gauss(mu, sigma)`` makes tests repeatable.

    Smart mode uses a Gaussian character time and the punctuation ending the
    previous segment: exclamations/commas speed it up, questions/ellipses slow it.
    """
    rng = rng if rng is not None else random
    mode = _get(config, 'delay_mode', 'random', 'delay_type')
    fixed = max(0.0, _number(_get(config, 'fixed_delay', 1, 'delay_fixed'), 1))
    per_char = max(0.0, _number(_get(config, 'per_char_delay', .05, 'delay_per_char'), .05))
    low = max(0.0, _number(_get(config, 'random_delay_min', .5, 'min_delay', 'delay_min'), .5))
    high = max(low, _number(_get(config, 'random_delay_max', 2, 'max_delay', 'delay_max'), 2))
    if mode == 'fixed':
        return fixed
    if mode in ('per_char', 'per_character'):
        return len(prev_seg) * per_char
    if mode == 'smart':
        duration = max(0.0, rng.gauss(per_char, per_char / 3)) * len(prev_seg)
        ending = prev_seg.rstrip().rstrip('”’"\'）)]】》')
        if ending.endswith(('……', '…', '...')):
            duration *= 1.5
        elif ending.endswith(('?', '？')):
            duration *= 1.3
        elif ending.endswith(('!', '！', ',', '，', '、')):
            duration *= .75
    else:
        duration = rng.gauss((low + high) / 2, (high - low) / 6)
    return min(high, max(low, duration))
