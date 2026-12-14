"""Small-model decision prompts and recent decision traces."""

import asyncio
import re
import time
from collections import deque
from dataclasses import asdict, dataclass

BIAS_HINTS = {'aggressive': '不确定时优先输出 yes。', 'balanced': '', 'cautious': '不确定时优先输出 no。'}
THINK = re.compile(r'<think\b[^>]*>.*?(?:</think\s*>|\Z)', re.I | re.S)
ANSWER = re.compile(
    r'^\s*(?:[\s`*_"\'“”「」]|(?:回答|答案|判断|结论)\s*[:：])*'
    r'(yes\b|no\b|不回复|否|是|回复)(?=$|[\s。！？!?，,.`*_"\'“”「」:：;；])', re.I,
)


@dataclass
class DecisionTrace:
    timestamp: float
    group_id: str
    message: str
    filter_result: str
    outcome: str = ''
    probability: dict | None = None
    ai_result: bool | None = None
    ai_ms: float | None = None
    reason: str = ''
    batch_size: int = 1
    total_ms: float | None = None


def parse_decision(text):
    clean = THINK.sub('', text or '').strip()
    clean = re.sub(r'^```(?:text|plaintext|markdown)?\s*\n', '', clean, flags=re.I)
    found = ANSWER.match(clean)
    return None if found is None else found[1].casefold() in {'yes', '是', '回复'}


def build_decision_prompt(config, history, latest, *, interest_hits=(), fatigue_level='none', streak=0, recent=(),
                          memories=(), latest_speaker='', dialogue_cue='', history_formatted=False):
    hints = BIAS_HINTS[config['rhythm']['decision_bias']]
    static = config['prompts']['decision_prompt'].strip()
    if '{bias_hint}' in static:
        static = static.replace('{bias_hint}', hints)
    elif hints:
        static += '\n' + hints
    lines = [static]
    if interest_hits:
        lines.append('[提示] 涉及你感兴趣的话题：' + '、'.join(interest_hits))
    if fatigue_level in {'medium', 'heavy'}:
        lines.append(f'[提示] 你已连续回复 {streak} 轮，除非很重要否则选 no')
    snippets = [' '.join(memory.split())[:120] for memory in memories if isinstance(memory, str) and memory.strip()]
    if snippets:
        lines.extend(('', '[相关记忆]', *snippets))
    limit = config['rhythm']['decision_context_limit']
    if history and limit:
        lines.extend(('', '[近期群聊]', *(history if history_formatted else history[-limit:])))
    latest_blocks = [latest] if isinstance(latest, str) else [item for item in latest if item]
    lines.extend(('', '[最新发言]'))
    if latest_speaker:
        lines.append(f'发言人：{latest_speaker}')
    lines.extend(latest_blocks)
    if dialogue_cue:
        lines.extend(('', dialogue_cue))
    return '\n'.join(lines)


class DecisionAI:
    def __init__(self, context):
        self.context = context
        self.traces = deque(maxlen=50)

    def start(self, group_id, message, filter_result):
        trace = DecisionTrace(time.time(), group_id, message[:500], filter_result)
        self.traces.append(trace)
        return trace

    def snapshot(self):
        return [asdict(trace) for trace in reversed(self.traces)]

    async def decide(self, session, config, prompt, trace):
        started = time.monotonic()
        settings = config['rhythm']

        async def generate():
            provider_id = settings['decision_provider_id'].strip()
            if not provider_id:
                provider = await self.context.get_using_provider_async(umo=session)
                if provider is None:
                    return None, 'no_provider'
                provider_id = provider.meta().id
            response = await self.context.llm_generate(chat_provider_id=provider_id, prompt=prompt)
            decision = parse_decision(response.completion_text)
            return decision, 'unrecognized_response' if decision is None else ''

        try:
            trace.ai_result, trace.reason = await asyncio.wait_for(generate(), max(0.1, settings['decision_timeout']))
        except asyncio.TimeoutError:
            trace.reason = 'decision_timeout'
        except Exception as exc:
            trace.reason = f'decision_error:{type(exc).__name__}'
        finally:
            trace.ai_ms = round((time.monotonic() - started) * 1000, 2)
        return trace.ai_result is True

    def recent(self, group_id):
        return [trace.ai_result for trace in self.traces if trace.group_id == group_id and trace.ai_result is not None][-3:]
