"""Native agent requests with late group and private prompt restoration."""

import re
from dataclasses import dataclass

from .config import DEFAULTS
from .context_store import ContextStore

GROUP_RUN = 'astrbot_plugin_hsi_group_chat:group_run'
GROUP_CONTEXT = 'astrbot_plugin_hsi_group_chat:reply_context'
PRIVATE_RUN = 'astrbot_plugin_hsi_group_chat:private_run'
PRIVATE_PROMPT = 'astrbot_plugin_hsi_group_chat:private_prompt'

NATIVE_HISTORY = re.compile(
    r'<system_reminder>You are in a group chat\. Belows are group chat context after your last reply:\r?\n'
    r'--- BEGIN CONTEXT---\r?\n.*?\r?\n--- END CONTEXT ---\r?\n</system_reminder>',
    re.S,
)
LEGACY_HEADER = r'^You are now in a chatroom\. The chat history is as follows:[ \t]*\r?\n'
LEGACY_RECORD = r'\[[^\]\r\n]+/\d{2}:\d{2}:\d{2}\]:[^\r\n]*'
LEGACY_SEPARATOR = r'\r?\n---[ \t]*\r?\n'
LEGACY_RECORDS = LEGACY_RECORD + rf'(?:{LEGACY_SEPARATOR}{LEGACY_RECORD})*'
LEGACY_NORMAL = re.compile(LEGACY_HEADER + LEGACY_RECORDS, re.M)
LEGACY_PUSH = re.compile(
    LEGACY_HEADER + rf'(?:{LEGACY_RECORDS}\r?\n(?:---[ \t]*\r?\n)?)?'
    r'Now, a new message is coming:[ \t]*`[\s\S]*?`\.[ \t\r\n]*Please react to it\.',
    re.M,
)
THIRD_PARTY_BLOCK = re.compile(
    r'(<!--\s*(?P<name>[\w.-]+):start\s*-->.*?<!--\s*(?P=name):end\s*-->)', re.S,
)

LIVINGMEMORY_PART = re.compile(r'<(?P<tag>RAG-Faiss-Memory|Agent-Recall-Policy)>.*?</(?P=tag)>', re.S)


def _is_livingmemory_part(part):
    text = getattr(part, 'text', None)
    return bool(getattr(part, '_no_save', False) and isinstance(text, str) and LIVINGMEMORY_PART.fullmatch(text.strip()))


@dataclass(frozen=True)
class GroupReplyContext:
    config: dict
    prompt: str
    contexts: tuple | None = None
    emotion: str = '平静'
    note: str = ''
    closing: bool = False


def preview_reply_prompt(config=None, existing='', *, emotion='平静', note='', closing=False, voice_cue=''):
    static = (DEFAULTS if config is None else config)['prompts']['reply_prompt'].strip()
    dynamic = []
    emotion = ' '.join(emotion.split())
    note = ' '.join(note.split())
    if emotion and emotion != '平静':
        dynamic.append(f'[当前氛围情绪：{emotion}]')
    if note:
        dynamic.append(f'[对象备注：{note}]')
    if closing:
        dynamic.append('[已连聊多轮，可自然收尾]')
    cleaned_existing = _remove_platform_history(existing)
    if (voice_cue := (voice_cue or '').strip()) and voice_cue not in cleaned_existing:
        dynamic.append(voice_cue)
    return '\n\n'.join(part for part in (static, cleaned_existing, '\n'.join(dynamic)) if part)


def preview_private_prompt(config=None, existing='', *, emotion='平静', note='', time_cue='', quiet_cue='', voice_cue=''):
    prompts = (DEFAULTS if config is None else config)['prompts']
    static = prompts.get('private_reply_prompt', DEFAULTS['prompts']['private_reply_prompt']).strip()
    dynamic = []
    emotion = ' '.join((emotion or '').split())
    note = ' '.join((note or '').split())
    if emotion and emotion != '平静':
        dynamic.append(f'[对方当前情绪：{emotion}]')
    if note:
        dynamic.append(f'[对方备注：{note}]')
    dynamic.extend(cue for cue in (time_cue.strip(), quiet_cue.strip()) if cue)
    cleaned_existing = (existing or '').strip()
    if (voice_cue := (voice_cue or '').strip()) and voice_cue not in cleaned_existing:
        dynamic.append(voice_cue)
    return '\n\n'.join(part for part in (static, cleaned_existing, '\n'.join(dynamic)) if part)


build_reply_prompt = preview_reply_prompt


def build_group_prompt(history, current, *, latest=None, latest_speaker='', dialogue_cue=''):
    lines = ['[近期群聊]', *history, ''] if history else []
    if latest is not None:
        latest_blocks = [latest] if isinstance(latest, str) else [item for item in latest if item]
    else:
        latest_blocks = [item for item in current if item]
    lines.append('[最新发言]')
    if latest_speaker:
        lines.append(f'发言人：{latest_speaker}')
    lines.extend(latest_blocks)
    if dialogue_cue:
        lines.extend(('', dialogue_cue))
    return '\n'.join(lines)


def _remove_platform_history(text):
    def remove(fragment):
        return LEGACY_NORMAL.sub('', LEGACY_PUSH.sub('', NATIVE_HISTORY.sub('', fragment)))

    text = text or ''
    parts = []
    start = 0
    for block in THIRD_PARTY_BLOCK.finditer(text):
        parts.extend((remove(text[start:block.start()]), block[0]))
        start = block.end()
    parts.append(remove(text[start:]))
    return ''.join(parts).strip()


def _without_history(contexts, history):
    """Keep persona samples and other hooks' contexts around the native history."""
    if not history or not isinstance(contexts, list):
        return contexts
    for offset in range(len(contexts) - len(history) + 1):
        end = offset + len(history)
        if contexts[offset:end] == history:
            return contexts[:offset] + contexts[end:]
    return contexts


def apply_on_llm_request(event, req):
    """Run after recall and tool injection, at priority -1."""
    group = event.get_extra(GROUP_CONTEXT)
    if group is None and (run := event.get_extra(GROUP_RUN)) is not None:
        group = GroupReplyContext(run.config, run.prompt, emotion=run.emotion, note=run.note, closing=run.closing)
    if group is not None:
        history = ContextStore.history(getattr(req, 'conversation', None))
        ReplyBridge.restore_group(req, group.config, group.prompt, history=history, contexts=group.contexts,
                                  emotion=group.emotion, note=group.note, closing=group.closing)
        return True
    if (prun := event.get_extra(PRIVATE_RUN)) is not None:
        ReplyBridge.restore_private(req, prun.config, prun.prompt, emotion=prun.emotion, note=prun.note,
                                    time_cue=getattr(prun, 'time_cue', ''), quiet_cue=getattr(prun, 'quiet_cue', ''))
        return True
    if (prompt := event.get_extra(PRIVATE_PROMPT)) is not None:
        req.prompt = prompt
        return True
    return False


class ReplyBridge:
    preview_reply_prompt = staticmethod(preview_reply_prompt)
    preview_private_prompt = staticmethod(preview_private_prompt)
    apply_on_llm_request = staticmethod(apply_on_llm_request)

    @staticmethod
    def request(event, text, *, conversation=None, components=(), group=None, private_prompt=None):
        if group is not None and private_prompt is not None:
            raise ValueError('群聊请求与私聊请求须分别提交')
        if group is not None:
            event.set_extra(GROUP_CONTEXT, group)
        if private_prompt is not None:
            event.set_extra(PRIVATE_PROMPT, private_prompt)

        images, audio = {}, {}
        for component in components:
            kind = type(component).__name__
            if kind in {'Image', 'Record'}:
                ref = getattr(component, 'url', None) or getattr(component, 'path', None) or getattr(component, 'file', None)
                if ref:
                    (images if kind == 'Image' else audio)[str(ref)] = None
        return event.request_llm(prompt=text, conversation=conversation,
                                 image_urls=list(images), audio_urls=list(audio))

    @staticmethod
    def restore_group(req, config, full_prompt, *, history=(), contexts=None, emotion='平静', note='', closing=False,
                      voice_cue=''):
        req.prompt = full_prompt
        req.system_prompt = preview_reply_prompt(config, req.system_prompt, emotion=emotion, note=note,
                                                 closing=closing, voice_cue=voice_cue)
        if not config['general']['livingmemory_enabled']:
            parts = getattr(req, 'extra_user_content_parts', None)
            if isinstance(parts, list):
                parts[:] = [part for part in parts if not _is_livingmemory_part(part)]
        if contexts is not None:
            req.contexts = list(contexts)
        elif hasattr(req, 'contexts'):
            req.contexts = _without_history(req.contexts, list(history))
        # The group caller persists the history after delivery. Persona setup already ran.
        if hasattr(req, 'conversation'):
            req.conversation = None

    @staticmethod
    def restore_private(req, config, full_prompt, *, emotion='平静', note='', time_cue='', quiet_cue='', voice_cue=''):
        req.prompt = full_prompt
        req.system_prompt = preview_private_prompt(config, req.system_prompt, emotion=emotion, note=note,
                                                   time_cue=time_cue, quiet_cue=quiet_cue, voice_cue=voice_cue)
        if not config['general']['livingmemory_enabled']:
            parts = getattr(req, 'extra_user_content_parts', None)
            if isinstance(parts, list):
                parts[:] = [part for part in parts if not _is_livingmemory_part(part)]
