import copy
import unittest

from astrbot_plugin_hsi_group_chat.core.segmenter import (
    calculate_delay, segment_text, should_skip,
)


class MeanRandom:
    def gauss(self, mean, sigma):
        return mean


class SegmenterTests(unittest.TestCase):
    def config(self, **changes):
        config = dict(min_length=1, max_length=6, hard_max_length=10,
                      merge_short_tail=False, discard_symbols=[],
                      force_split_symbols=[], extend_trailing_symbols=False)
        config.update(changes)
        return config

    def test_empty_skip_and_casefold(self):
        self.assertEqual(segment_text('', {}), [])
        self.assertTrue(should_skip('HELP please', {}))
        self.assertFalse(should_skip('abc', {'skip_threshold': 0}))
        self.assertFalse(should_skip('abc', {'skip_longer_than': 3}))
        self.assertTrue(should_skip('abcd', {'skip_longer_than': 3}))
        self.assertTrue(should_skip('anything', {'enabled': False}))
        self.assertEqual(segment_text('HELP\nabc', {}), ['HELP\nabc'])

    def test_force_longest_and_literal_newlines(self):
        cfg = self.config(force_split_symbols=['\\n', '\\n\\n'])
        self.assertEqual(segment_text('a\n\nb\nc', cfg), ['a', 'b', 'c'])
        self.assertEqual(segment_text('a\n\n\nb', cfg), ['a', 'b'])

    def test_symbol_priority_and_reverse_search(self):
        cfg = self.config(split_symbols=[';', ','])
        self.assertEqual(segment_text('a;b,c;defgh', cfg), ['a;b,c;', 'defgh'])
        cfg['split_symbols'] = [',', ';']
        self.assertEqual(segment_text('a;b,c;defgh', cfg), ['a;b,', 'c;', 'defgh'])

    def test_windows_forward_reverse_and_no_overflow(self):
        cfg = self.config(min_length=3, split_symbols=[';'])
        self.assertEqual(segment_text('abcdef;ghijkl', cfg), ['abcdef;', 'ghijkl'])
        cfg['allow_exceed_max'] = False
        self.assertEqual(segment_text('a;bcdefghijk', cfg), ['a;', 'bcdefghijk'])

    def test_hard_fallback_and_normalized_lengths(self):
        self.assertEqual(segment_text('abcdefghijkl', self.config(split_symbols=[])), ['abcdefghij', 'kl'])
        cfg = self.config(min_length=5, max_length=2, hard_max_length=3, split_symbols=[])
        self.assertEqual(segment_text('abcdefghijkl', cfg), ['abcde', 'fghij', 'kl'])

    def test_keep_and_discard(self):
        for keep, discard, expected in [('all', [], ['abc;', 'def;']),
                                        ('none', [], ['abc', 'def']),
                                        ([';'], [], ['abc;', 'def;']),
                                        ('all', [';'], ['abc;', 'def;']),
                                        ('list', [';'], ['abc', 'def'])]:
            with self.subTest(keep=keep, discard=discard):
                cfg = self.config(max_length=4, split_symbols=[';'], keep_symbols=keep, discard_symbols=discard)
                self.assertEqual(segment_text('abc;def;', cfg), expected)

    def test_extend_unicode_symbols_but_not_openers(self):
        cfg = self.config(max_length=3, hard_max_length=3, split_symbols=['!'],
                          extend_trailing_symbols=True, protect_paired=False)
        self.assertEqual(segment_text('ab!‼★cd', cfg), ['ab!‼★', 'cd'])
        self.assertEqual(segment_text('ab!（cd）', cfg), ['ab!', '（cd）'])

    def test_unconditional_protection_even_hard_cut(self):
        for protected in ['```a\nb;c,d\n```', '~~~a\nb;c,d\n~~~',
                          'https://example.com/a;b,c', 'http://example.com/a',
                          '&&a\nb;c,d&&', '```unclosed\na;b', '&&unclosed\na;b']:
            with self.subTest(protected=protected):
                cfg = self.config(max_length=3, hard_max_length=4, protect_paired=False,
                                  force_split_symbols=['\\n'], split_symbols=[';', ','], discard_symbols=[','])
                parts = segment_text('xy' + protected + ' zz', cfg)
                self.assertTrue(any(protected in part for part in parts), parts)

    def test_optional_nested_pairs_and_quotes(self):
        for protected in ['《book;title》', '“a;b”', '「a;b」', '(a[b;c]d)', '"a;b"']:
            with self.subTest(protected=protected):
                cfg = self.config(max_length=2, hard_max_length=3, force_split_symbols=[';'])
                self.assertTrue(any(protected in part for part in segment_text('x' + protected + 'z', cfg)))
        # An unmatched stray bracket/quote must NOT freeze the rest of the message from splitting
        cfg = self.config(force_split_symbols=['\\n\\n', '\\n'])
        self.assertEqual(segment_text('哈哈（笑死\n\n说好的火锅呢', cfg), ['哈哈（笑死', '说好的火锅呢'])
        cfg = self.config(protect_paired=False, force_split_symbols=[';'])
        self.assertEqual(segment_text('(a;b)', cfg), ['(a', 'b)'])

    def test_hard_boundary_at_protected_start_and_end(self):
        cfg = self.config(max_length=3, hard_max_length=3, split_symbols=[])
        self.assertEqual(segment_text('abc《long》def', cfg), ['abc', '《long》', 'def'])

    def test_merge_tail_uses_repeated_unicode_punctuation_once(self):
        # Within a single paragraph split by length/punctuation, tiny tail merges back (repeated punctuation counts as 1)
        cfg = self.config(min_length=4, max_length=7, force_split_symbols=[], split_symbols=['。'],
                          merge_short_tail=True, short_tail_threshold=2)
        self.assertEqual(segment_text('abcdef。x‼‼‼', cfg), ['abcdef。x‼‼‼'])
        self.assertEqual(segment_text('abcdef。xxx', cfg), ['abcdef。', 'xxx'])
        # Across an explicit force-split (e.g. DeepSeek \n\n), short tails are NEVER merged back
        default_cfg = {'min_length': 1, 'max_length': 50, 'merge_short_tail': True, 'short_tail_threshold': 8}
        self.assertEqual(segment_text('前面那排是腌过辣的吧\n\n说好的火锅呢', default_cfg),
                         ['前面那排是腌过辣的吧', '说好的火锅呢'])
        self.assertEqual(segment_text('那也行，反正都是肉\r\n\r\n辣椒碟别给我省', default_cfg),
                         ['那也行，反正都是肉', '辣椒碟别给我省'])

    def test_max_segments_and_structured_list_skip(self):
        cfg = {'max_segments': 3, 'force_split_symbols': ['\\n']}
        self.assertEqual(segment_text('一\n二\n三\n四\n五', cfg), ['一', '二', '三\n四\n五'])
        list_text = '1. 第一条\n2. 第二条\n3. 第三条'
        self.assertEqual(segment_text(list_text, {'skip_structured_list': True}), [list_text])
        self.assertEqual(segment_text(list_text, {'skip_structured_list': False}),
                         ['1. 第一条', '2. 第二条', '3. 第三条'])

    def test_config_not_mutated(self):
        cfg = self.config(force_split_symbols=['\\n', '\\n\\n'], keep_symbols=[';'])
        before = copy.deepcopy(cfg)
        segment_text('abc;def\nghi', cfg)
        calculate_delay('abc', 'def', cfg, MeanRandom())
        self.assertEqual(cfg, before)

    def test_schema_keys_and_selective_discard(self):
        cfg = self.config(hard_max_limit=4, split_symbols=[], keep_symbol='list',
                          discard_symbols=[';'], protect_paired_symbols=False,
                          force_split_symbols=['|'])
        self.assertEqual(segment_text('abcd;|efgh', cfg), ['abcd', 'efgh'])
        cfg.update(hard_max_limit=3, force_split_symbols=[';'])
        self.assertEqual(segment_text('(a;b)', cfg), ['(a', 'b)'])
        delay_cfg = dict(delay_type='random', random_delay_min=3, random_delay_max=5)
        self.assertEqual(calculate_delay('a', 'b', delay_cfg, MeanRandom()), 4)

    def test_delay_modes(self):
        self.assertEqual(calculate_delay('abc', 'long next', {'delay_mode': 'fixed'}, MeanRandom()), 1)
        self.assertAlmostEqual(calculate_delay('abc', '', {'delay_mode': 'per_char'}, MeanRandom()), .15)
        self.assertEqual(calculate_delay('', '', {}, MeanRandom()), 1.25)
        cfg = dict(delay_mode='smart', min_delay=0, max_delay=100, per_char_delay=1)
        for text, factor in [('abc!', .75), ('abc,', .75), ('abc?', 1.3), ('a...', 1.5), ('abc。', 1)]:
            self.assertAlmostEqual(calculate_delay(text, 'ignored', cfg, MeanRandom()), len(text) * factor)

    def test_gaussian_clamp_and_bad_ranges(self):
        class ExtremeRandom:
            def gauss(self, mean, sigma):
                return -100
        self.assertEqual(calculate_delay('abc', '', {}, ExtremeRandom()), .5)
        self.assertEqual(calculate_delay('', '', {'min_delay': 4, 'max_delay': 1}, MeanRandom()), 4)
        self.assertEqual(calculate_delay('', '', {'delay_mode': 'fixed', 'fixed_delay': -1}), 0)


class SegmentIntegrationAndCompatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import importlib
        import sys
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch

        from test_concurrency_and_api import StubConfig, StubRequest, astrbot_stubs

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.request = StubRequest()
        module_names = ('astrbot_plugin_hsi_group_chat.main', 'astrbot_plugin_hsi_group_chat.page_api')
        self.enterContext(patch.dict(sys.modules, astrbot_stubs(self.request)))
        for name in module_names:
            self.addCleanup(sys.modules.pop, name, None)
            sys.modules.pop(name, None)
        self.main = importlib.import_module(module_names[0])
        self.stars = {}
        self.context = SimpleNamespace(
            register_web_api=lambda *args, **kwargs: None,
            get_all_providers=lambda: [],
            get_registered_star=lambda name: self.stars.get(name),
            conversation_manager=None,
        )
        self.plugin = self.main.ChatRhythmPlugin(self.context, StubConfig(), data_dir=Path(self.directory.name))
        self.addAsyncCleanup(self.plugin.terminate)

    def _make_event(self, chain, *, platform='qq_official', run=None):
        sent = []
        extras = {}
        if run is not None:
            extras[self.main.GROUP_RUN] = run

        class Result:
            def __init__(self, items):
                self.chain = list(items)

            def is_llm_result(self):
                return True

            def get_plain_text(self):
                return ''.join(part.text for part in self.chain if type(part).__name__ == 'Plain')

        result = Result(chain)

        class Event:
            def get_result(self):
                return result

            def get_platform_name(self):
                return platform

            def is_stopped(self):
                return False

            def get_extra(self, key, default=None):
                return extras.get(key, default)

            def set_extra(self, key, value):
                extras[key] = value

            async def send(self, msg):
                sent.append(msg)

        return Event(), result, sent, extras

    async def test_segment_reply_sends_prefix_and_keeps_tail_with_media(self):
        from dataclasses import dataclass
        from types import SimpleNamespace
        from unittest.mock import patch

        @dataclass
        class Plain:
            text: str

        @dataclass
        class Image:
            url: str

        cfg = self.plugin.config.data
        cfg['segment'].update(enabled=True, delay_type='fixed', fixed_delay=0.0, merge_short_tail=False)
        runtime = self.main.GroupRuntime('g1', 'qq_official', 'qq')
        run = self.main.GroupRun(
            runtime, 0, 0, None, (), (), '', cfg, SimpleNamespace(reason=''), '平静', '', False, completed=True,
        )
        img = Image('fake://meme')
        event, result, sent, _ = self._make_event([Plain('第一段话。\n\n第二段话。'), img], run=run)

        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        with patch('astrbot_plugin_hsi_group_chat.core.post_processor.asyncio.sleep', fake_sleep), \
                patch('astrbot_plugin_hsi_group_chat.main.asyncio.sleep', fake_sleep):
            await self.plugin.decorate(event)
            # Pre-typing delay was skipped because text will be segmented into >=2 segments
            self.assertEqual(sleeps, [])
            await self.plugin.segment_reply(event)

        self.assertTrue(run.segmented)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0].text, '第一段话。')
        self.assertEqual([type(p).__name__ for p in result.chain], ['Plain', 'Image'])
        self.assertEqual(result.chain[0].text, '第二段话。')
        self.assertIs(result.chain[1], img)

        # group_only skips non-group events
        self.plugin.config.update({'segment': {'scope': 'group_only'}})
        priv_event, priv_result, priv_sent, _ = self._make_event([Plain('第一段。\n\n第二段。')])
        await self.plugin.segment_reply(priv_event)
        self.assertEqual(priv_sent, [])
        self.assertEqual(priv_result.chain[0].text, '第一段。\n\n第二段。')

    async def test_duplicate_cleans_meme_pending_images_and_temp_files(self):
        import os
        import tempfile
        from dataclasses import dataclass
        from types import SimpleNamespace

        @dataclass
        class Plain:
            text: str

        cfg = self.plugin.config.data
        cfg['style']['typing_enabled'] = False
        runtime = self.main.GroupRuntime('g1', 'qq_official', 'qq')
        runtime.recent.append('这是一段几乎一模一样的回复内容')
        run = self.main.GroupRun(
            runtime, 0, 0, None, (), (), '', cfg, SimpleNamespace(reason=''), '平静', '', False, completed=True,
        )
        event, result, _, extras = self._make_event([Plain('这是一段几乎一模一样的回复内容')], run=run)
        tmp = tempfile.NamedTemporaryFile(delete=False)
        tmp.close()
        self.addCleanup(lambda: os.path.exists(tmp.name) and os.remove(tmp.name))
        extras['meme_manager_pending_images'] = ['img1']
        extras['meme_manager_qq_reply_stickers'] = ('sticker1',)
        extras['meme_manager_temp_files'] = [tmp.name]

        await self.plugin.decorate(event)
        self.assertEqual(run.trace.reason, 'similar_reply')
        self.assertEqual(result.chain, [])
        self.assertIsNone(extras['meme_manager_pending_images'])
        self.assertIsNone(extras['meme_manager_qq_reply_stickers'])
        self.assertIsNone(extras['meme_manager_temp_files'])
        self.assertFalse(os.path.exists(tmp.name))

    async def test_livingmemory_pre_decision_uses_memory_scope(self):
        import sys
        from types import ModuleType, SimpleNamespace
        from unittest.mock import AsyncMock, patch

        scope_pkg = ModuleType('fake_lm')
        scope_core = ModuleType('fake_lm.core')
        scope_mod = ModuleType('fake_lm.core.memory_scope')
        access_holder = {'access': SimpleNamespace(allowed=True, scope='scoped:g1', recall_persona_id='p1', extra_read_scopes=['chan:g1'])}

        async def resolve_event_memory_access(cfg, ctx, event):
            return access_holder['access']

        scope_mod.resolve_event_memory_access = resolve_event_memory_access
        search = AsyncMock(return_value=[SimpleNamespace(content='记住的事实')])

        class FakeLMPlugin:
            __module__ = 'fake_lm.main'
            initializer = SimpleNamespace(is_initialized=True, memory_engine=SimpleNamespace(search_memories=search), config_manager=object())

        self.stars['astrbot_plugin_livingmemory'] = SimpleNamespace(activated=True, star_cls=FakeLMPlugin())
        cfg = self.plugin.config.data
        cfg['general'].update(livingmemory_enabled=True, livingmemory_timing='pre_decision', livingmemory_top_k=3)

        with patch.dict(sys.modules, {'fake_lm': scope_pkg, 'fake_lm.core': scope_core, 'fake_lm.core.memory_scope': scope_mod}):
            res = await self.plugin._decision_memories(cfg, object(), 'raw_session', '查询内容')
            self.assertEqual(res, ('记住的事实',))
            search.assert_awaited_once_with(
                query='查询内容', k=3, session_id='scoped:g1', persona_id='p1', extra_scopes=['chan:g1'],
            )
            access_holder['access'] = SimpleNamespace(allowed=False, scope=None, recall_persona_id=None, extra_read_scopes=[])
            self.assertEqual(await self.plugin._decision_memories(cfg, object(), 'raw_session', '查询内容'), ())

    async def test_promote_normalizes_whitespace_for_external_segmenter_dedupe(self):
        import time
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot_plugin_hsi_group_chat.core.context_store import ChatMessage

        stored = [
            {'role': 'user', 'content': '原消息'},
            {'role': 'assistant', 'content': '第一段。\n\n第二段。'},
        ]
        conv = SimpleNamespace(cid='c1', history=stored)
        manager = SimpleNamespace(
            get_conversation=AsyncMock(return_value=conv),
            update_conversation=AsyncMock(side_effect=lambda session, conversation_id, history: setattr(conv, 'history', history)),
        )
        store = self.main.ContextStore(self.plugin.aliases, manager)
        msg = ChatMessage('u1', '昵称', '原消息', time.time(), arrival_seq=1, message_id='m1')
        store.add('s1', msg, {'cache_ttl': 60, 'cache_limit': 10}, 1.0)
        ok = await store.promote('s1', conv, [msg], '第一段。第二段。', 'g1', through=1,
                                 segment_text='第一段。第二段。', segment_user='原消息')
        self.assertTrue(ok)
        self.assertEqual(len(conv.history), 2)
        self.assertEqual(conv.history[1]['content'], '第一段。第二段。')


if __name__ == '__main__':
    unittest.main()
