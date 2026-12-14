import asyncio
import random
from dataclasses import dataclass
from types import SimpleNamespace

import unittest
from unittest.mock import patch

from astrbot_plugin_hsi_group_chat.core.config import Config
from astrbot_plugin_hsi_group_chat.core.post_processor import PostProcessor, insert_typos, similarity, track_emotion
from astrbot_plugin_hsi_group_chat.core.reply_bridge import GroupReplyContext, ReplyBridge


@dataclass
class Plain:
    text: str


@dataclass
class Image:
    url: str


class PostProcessorAndCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.style = Config().data['style']

    def test_bigram_jaccard_and_normalized_duplicate_preserve_media_and_meme_tag(self):
        style = self.style
        self.assertAlmostEqual(similarity('abcdef', 'abcdeg'), 4 / 6)
        self.assertEqual(similarity('ＡＢＣ！&&旧表情&&', 'abc'), 1)
        self.assertEqual(similarity('a', 'b'), 0)
        style['typing_enabled'] = False
        baseline = 'abcdefghijklmno'
        similar = baseline[:-1] + 'p'
        self.assertTrue(0.85 < similarity(baseline, similar) < 1)
        image = Image('fake://attachment')
        chain = [Plain(similar + '&&分类'), Plain('键&&'), image]
        self.assertEqual(asyncio.run(PostProcessor().decorate(chain, style, [baseline])), ('&&分类键&&', True))
        self.assertIs(chain[-1], image)
        chain = [Plain('完全不同')]
        self.assertEqual(asyncio.run(PostProcessor().decorate(chain, style, [baseline])), ('完全不同', False))

    def test_typos_leave_protected_regions_intact(self):
        style = self.style
        for protected in (
            '&&分类键&&',
            '```python\n键 = "键"\n```',
            '~~~text\n键\n~~~',
            '`键`',
            '``键 `键` 键``',
            'https://example.invalid/键?q=键',
        ):
            with self.subTest(protected=protected):
                style.update(typo_enabled=True, typo_rate=1, typo_min_length=0, typo_max_count=99, typo_homophones='{"键":["建"]}')
                self.assertEqual(insert_typos(f'键\n{protected}\n键', style, random.Random(0)), f'建\n{protected}\n建')

    def test_emotion_negation_is_local(self):
        style = self.style
        for message, expected in (
            ('今天很开心', '开心'),
            ('我有点难过', '难过'),
            ('真是气死了', '生气'),
            ('我一点也不开心', '平静'),
            ('没哭，也不生气', '平静'),
            ('我不加班也开心', '开心'),
            ('不是很喜欢，但是这次很开心', '开心'),
        ):
            with self.subTest(message=message, expected=expected):
                self.assertEqual(track_emotion(message, style), expected)

    def test_typing_delay_is_bounded_and_excludes_meme_tags(self):
        style = self.style
        delays = []

        async def sleep(seconds):
            delays.append(seconds)

        style.update(typing_speed=5, typing_max_delay=0.7)
        processor = PostProcessor()
        with patch('astrbot_plugin_hsi_group_chat.core.post_processor.asyncio.sleep', sleep):
            asyncio.run(processor.decorate([Plain('你好&&很长的表情选择键&&')], style, []))
            asyncio.run(processor.decorate([Plain('很长很长的一条回复')], style, []))
            asyncio.run(processor.decorate([Plain('&&分类键&&')], style, []))
        self.assertEqual(delays, [0.4, 0.7])

    def test_restore_group_preserves_meme_tools_and_livingmemory_parts(self):
        config = Config().data
        header = 'You are now in a chatroom. The chat history is as follows:'
        native_history = f'{header}\n[成员/12:34:56]: 上一条\n---\n[另一位/12:35:00]: 下一条'
        meme = f'<!-- meme_manager_test:start -->\n{header}\n[示例/12:34:56]: 保持原样\n<!-- meme_manager_test:end -->'
        remembered = SimpleNamespace(text='<RAG-Faiss-Memory>用户喜欢喝茶</RAG-Faiss-Memory>')
        other_part = object()
        extra_parts = [remembered, other_part]
        tools = object()
        old_context = [{'role': 'user', 'content': '平台旧历史'}]
        example = {'role': 'assistant', 'content': 'Persona example'}
        additions = {'role': 'user', 'content': '第三方上下文'}
        request = SimpleNamespace(prompt='短消息', system_prompt=f'已有的人设\n\n{native_history}\n\n{meme}',
                                  contexts=[example, *old_context, additions], extra_user_content_parts=extra_parts,
                                  func_tool=tools, conversation=object())
        ReplyBridge.restore_group(request, config, '完整群聊', history=old_context, note='备注')
        self.assertEqual(request.prompt, '完整群聊')
        self.assertEqual(request.contexts, [example, additions])
        self.assertTrue(request.system_prompt.startswith(config['prompts']['reply_prompt']))
        self.assertTrue('已有的人设' in request.system_prompt and '[对象备注：备注]' in request.system_prompt)
        self.assertTrue(native_history not in request.system_prompt and meme in request.system_prompt)
        self.assertIs(request.extra_user_content_parts, extra_parts)
        self.assertTrue(len(extra_parts) == 2 and extra_parts[0] is remembered and (extra_parts[1] is other_part))
        self.assertIs(request.func_tool, tools)

    def test_reply_bridge_requests_short_prompt_before_restoring_full_context(self):
        class Event:
            def __init__(self):
                self.extra = {}
            def set_extra(self, key, value):
                self.extra[key] = value
            def get_extra(self, key):
                return self.extra.get(key)
            def request_llm(self, **kwargs):
                return SimpleNamespace(system_prompt='人设', contexts=[], **kwargs)

        event = Event()
        image = Image('fake://attachment')
        contexts = ({'role': 'user', 'content': '群聊条目'},)
        group = GroupReplyContext(Config().data, '完整群聊', contexts=contexts)
        request = ReplyBridge.request(event, '短消息', components=(image, image), group=group)
        self.assertTrue(request.prompt == '短消息' and request.image_urls == [image.url])
        self.assertTrue(ReplyBridge.apply_on_llm_request(event, request))
        self.assertTrue(request.prompt == '完整群聊' and request.contexts == list(contexts))

    def test_restore_group_removes_only_temporary_livingmemory_injections_when_disabled(self):
        config = Config().data
        config['general']['livingmemory_enabled'] = False
        recalled = SimpleNamespace(text='<RAG-Faiss-Memory>召回片段</RAG-Faiss-Memory>', _no_save=True)
        policy = SimpleNamespace(text='<Agent-Recall-Policy>召回条件</Agent-Recall-Policy>', _no_save=True)
        third_party = SimpleNamespace(text='其他插件的临时内容', _no_save=True)
        quoted = SimpleNamespace(text=recalled.text)
        parts = [recalled, third_party, policy, quoted]
        meme = '<!-- meme_manager_group:start -->选图提示<!-- meme_manager_group:end -->'
        tools = object()
        request = SimpleNamespace(system_prompt=meme, extra_user_content_parts=parts, func_tool=tools)
        ReplyBridge.restore_group(request, config, '完整群聊')
        self.assertIs(request.extra_user_content_parts, parts)
        self.assertEqual(parts, [third_party, quoted])
        self.assertIn(meme, request.system_prompt)
        self.assertIs(request.func_tool, tools)
