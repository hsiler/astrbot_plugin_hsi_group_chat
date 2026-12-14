import asyncio
import importlib
import json
import logging
import sys
import tempfile
import time
import unittest
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot_plugin_hsi_group_chat.core.alias_manager import AliasManager
from astrbot_plugin_hsi_group_chat.core.concurrency import SmartMerger
from astrbot_plugin_hsi_group_chat.core.config import Config
from astrbot_plugin_hsi_group_chat.core.context_store import ChatMessage, ContextStore
from astrbot_plugin_hsi_group_chat.core.filter_pipeline import FilterPipeline
from astrbot_plugin_hsi_group_chat.core.private_chat import PrivateChat
from astrbot_plugin_hsi_group_chat.core.proactive import ProactiveStore


@dataclass
class Plain:
    text: str


@dataclass
class Image:
    sub_type: int = 0
    subType: int = 0
    summary: str = ''


@dataclass
class Poke:
    qq: str


@dataclass
class Reply:
    id: str
    message_str: str


async def start(coroutine):
    task = asyncio.create_task(coroutine)
    await asyncio.sleep(0)
    return task


class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_smart_batch_is_arrival_ordered_and_closes_at_limit(self):
        merger = SmartMerger()
        self.addCleanup(merger.close)
        first, second, third = [merger.arrival(value) for value in ('first', 'second', 'third')]
        anchor = await start(merger.offer('room', first, wait=30, limit=3))
        self.assertEqual(await merger.offer('room', third, wait=30, limit=3), ())
        self.assertEqual(await merger.offer('room', second, wait=30, limit=3), ())
        self.assertEqual(await asyncio.wait_for(anchor, 1), (first, second, third))

    async def test_strong_trigger_seals_group_batch_and_has_its_own_turn(self):
        merger = SmartMerger()
        self.addCleanup(merger.close)
        first, follower, other, strong, last = [merger.arrival(i) for i in range(5)]
        anchor = await start(merger.offer('room', first, wait=30, limit=6))
        unrelated = await start(merger.offer('other', other, wait=30, limit=6))
        self.assertEqual(await merger.offer('room', follower, wait=30, limit=6), ())
        self.assertEqual(await merger.offer('room', strong, wait=30, limit=6, strong=True), (strong,))
        self.assertEqual(await asyncio.wait_for(anchor, 1), (first, follower))
        self.assertFalse(unrelated.done())
        self.assertEqual(await merger.offer('room', last, wait=0.005, limit=6), (last,))
        merger.flush('other')
        self.assertEqual(await unrelated, (other,))

    async def test_smart_does_not_absorb_after_deadline_even_if_timer_is_delayed(self):
        merger = SmartMerger()
        self.addCleanup(merger.close)
        loop = asyncio.get_running_loop()
        now = loop.time()
        with patch.object(loop, 'time', side_effect=lambda: now), patch.object(loop, 'slow_callback_duration', 60):
            first, late = merger.arrival('first'), merger.arrival('late')
            anchor = await start(merger.offer('room', first, wait=10, limit=6))
            now += 11
            newcomer = asyncio.create_task(merger.offer('room', late, wait=10, limit=6))
            await asyncio.sleep(0)
            merger.flush('room')
            self.assertEqual(await anchor, (first,))
            self.assertEqual(await newcomer, (late,))

    async def test_smart_debounce_extends_same_sender_up_to_max_wait(self):
        merger = SmartMerger()
        self.addCleanup(merger.close)
        loop = asyncio.get_running_loop()
        now = loop.time()
        with patch.object(loop, 'time', side_effect=lambda: now), patch.object(loop, 'slow_callback_duration', 60):
            m1, m2, m3 = merger.arrival('m1'), merger.arrival('m2'), merger.arrival('m3')
            anchor = await start(merger.offer('room', m1, wait=1.5, limit=6, sender_id='u1', max_wait=3.0))
            initial_when = merger._batches['room'].timer.when()
            now += 1.0
            self.assertEqual(await merger.offer('room', m2, wait=1.5, limit=6, sender_id='u1', max_wait=3.0), ())
            extended_when = merger._batches['room'].timer.when()
            self.assertAlmostEqual(extended_when - initial_when, 1.0, places=3)
            now += 1.2
            self.assertEqual(await merger.offer('room', m3, wait=1.5, limit=6, sender_id='u1', max_wait=3.0), ())
            capped_when = merger._batches['room'].timer.when()
            self.assertAlmostEqual(capped_when - initial_when, 1.5, places=3)
            merger.flush('room')
            self.assertEqual(await anchor, (m1, m2, m3))

    async def test_promote_deduplicates_segmented_tail_and_clears_pending(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        aliases = AliasManager(directory.name)
        stored = [
            {'role': 'user', 'content': '原消息'},
            {'role': 'assistant', 'content': '分段回复'},
        ]
        conv = SimpleNamespace(cid='c1', history=stored)
        manager = SimpleNamespace(
            get_conversation=AsyncMock(return_value=conv),
            update_conversation=AsyncMock(side_effect=lambda session, conversation_id, history: setattr(conv, 'history', history)),
        )
        store = ContextStore(aliases, manager)
        msg = ChatMessage('u1', '昵称', '原消息', time.time(), arrival_seq=1, message_id='m1')
        store.add('s1', msg, {'cache_ttl': 60, 'cache_limit': 10}, 1.0)
        ok = await store.promote('s1', conv, [msg], '分段回复', 'g1', through=1,
                                 segment_text='分段回复', segment_user='原消息')
        self.assertTrue(ok)
        self.assertEqual(len(conv.history), 2)
        self.assertEqual(conv.history[0]['chat_rhythm']['message_id'], 'm1')
        self.assertEqual(conv.history[1]['content'], '分段回复')
        self.assertEqual(store.pending('s1', {'cache_ttl': 60, 'cache_limit': 10}, 1.0), [])
        self.assertEqual(store.resolve_reply_sender('s1', reply_to_text='分段回复'), '你')

    async def test_private_batch_aggregates_raw_message_and_formats_alias_and_time(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        aliases = AliasManager(directory.name)
        aliases.upsert_alias(user_id='person', alias='称呼')
        private = PrivateChat(ContextStore(aliases, None))
        self.addCleanup(private.merger.close)
        config = Config().data['private_chat']
        config.update(enabled=True, aggregate_wait=30, aggregate_max=2, separator=' | ')
        stamp = time.mktime((2026, 12, 1, 8, 5, 0, -1, -1, -1))
        first, second = Plain('消息一'), Plain('消息二')
        first_message = ChatMessage('person', '原昵称', first.text, stamp)
        second_message = ChatMessage('person', '原昵称', second.text, stamp)
        anchor = await start(private.collect('session', first_message, [first], config))
        self.assertIsNone(await private.collect('session', second_message, [second], config))
        batch = await asyncio.wait_for(anchor, 1)
        self.assertEqual(batch.components, (first, second))
        self.assertEqual(batch.raw, '消息一\n消息二')
        self.assertEqual(batch.prompt, '08:05 称呼(原昵称): 消息一 | 08:05 称呼(原昵称): 消息二')
        config.update(aggregate_enabled=False, include_sender=False, include_timestamp=False)
        single = await private.collect('session', second_message, [second], config)
        self.assertEqual(single.prompt, single.raw)


class StubConfig(dict):
    saves = 0

    def save_config(self):
        self.saves += 1


class PrivateAndMigrationTests(unittest.TestCase):
    def test_private_default_allowlist_blacklist_and_command_filter(self):
        config = Config().data['private_chat']
        self.assertFalse(PrivateChat.permits(config, 'u', '聊天'))
        config.update(enabled=True, allowlist_only=True)
        self.assertFalse(PrivateChat.permits(config, 'u', '聊天'))
        config.update(allowlist=['u', 'blocked'], blacklist=['blocked'], command_words=['ping'])
        for uid, text, marked, expected in (
            ('u', '聊天', False, True), ('other', '聊天', False, False), ('blocked', '聊天', False, False),
            ('u', '/help', False, False), ('u', 'PING extra', False, False), ('u', '聊天', True, False),
        ):
            with self.subTest(uid=uid, text=text, marked=marked):
                self.assertEqual(PrivateChat.permits(config, uid, text, command=marked), expected)
        config['command_filter'] = False
        self.assertTrue(PrivateChat.permits(config, 'u', '/help'))


class GroupFilterTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.aliases = AliasManager(directory)
        self.pipeline = FilterPipeline(self.aliases)
        self.config = Config().data

    def inspect(self, text, **kwargs):
        return self.pipeline.inspect(self.config, group_id='g1', user_id='u', bot_id='bot', text=text, **kwargs)

    def test_qq_emoji_decay_full_block_and_plain_image(self):
        filters = self.config['filters']
        for raw in ('[表情]', '[表情][图片]', '[表情] [图片]'):
            for decay, expected in ((0.0, 1.0), (0.4, 0.6), (1.0, 1.0)):
                with self.subTest(raw=raw, decay=decay):
                    filters['emoji_probability_decay'] = decay
                    result = self.inspect(raw, raw_text=raw, platform='qq_official')
                    self.assertTrue(result.media)
                    self.assertEqual((result.reason, result.cache, result.eligible), (
                        ('emoji_blocked', True, False) if decay == 1.0 else ('eligible', True, True)))
                    if decay == 1.0:
                        self.assertEqual(result.placeholder, '[发了个表情]')
                    self.assertAlmostEqual(result.multiplier, expected)
        image = self.inspect('[图片]', raw_text='[图片]', platform='qq_official')
        self.assertTrue(image.eligible)
        self.assertEqual(image.multiplier, filters['media_multiplier'])
        outside_qq = self.inspect('[表情][图片]', raw_text='[表情][图片]', platform='telegram')
        self.assertTrue(outside_qq.eligible)
        self.assertEqual(outside_qq.multiplier, filters['media_multiplier'])
        forced = self.inspect('<@bot> [表情]', platform='qq_official')
        self.assertTrue(forced.strong)
        self.assertEqual(forced.multiplier, 1.0)
        filters['emoji_filter_enabled'] = False
        disabled = self.inspect('[表情]', platform='qq_official')
        self.assertTrue(disabled.eligible)
        self.assertEqual(disabled.multiplier, 1.0)

    def test_qq_emoji_components(self):
        components = [type(kind, (), {})() for kind in ('Face', 'Emoji', 'Sticker')]
        components.extend((Image(sub_type=1), Image(subType=1), Image(summary='动画表情'),
                           Image(summary='Custom Emoji'), Image(summary='Sticker')))
        for part in components:
            with self.subTest(part=part):
                self.assertEqual(self.inspect('', components=(part,), platform='QQ').reason, 'emoji_blocked')

    def test_trigger_and_blacklist_words_match_only_raw_case_sensitive_substrings(self):
        self.config['filters'].update(trigger_words=['WakeUp'], blacklist_words=['BlockMe'])
        self.aliases.upsert_alias(user_id='u', alias='BlockMe WakeUp')
        decorated = f"{self.aliases.display('u')}: 内容 [引用消息：WakeUp BlockMe]"
        for raw in ('内容', '', 'wakeup blockme'):
            with self.subTest(raw=raw):
                result = self.inspect(decorated, raw_text=raw)
                self.assertTrue(result.eligible)
                self.assertFalse(result.strong)
        self.assertTrue(self.inspect(decorated, raw_text='前缀WakeUp后缀').strong)
        blocked = self.inspect(decorated, raw_text='前缀BlockMe后缀')
        self.assertEqual(blocked.reason, 'blacklist_word')
        self.assertTrue(blocked.cache)
        self.assertFalse(blocked.eligible)
        self.assertEqual(blocked.placeholder, '[略过了一条消息]')
        self.assertEqual(self.inspect(decorated, raw_text='[表情] BlockMe').placeholder, '[发了个表情]')
        self.assertTrue(self.inspect('前缀WakeUp后缀').strong)

    def test_reply_to_bot_directed_dialogue_refusal_and_ignore_at_all(self):
        # #4 reply to bot is strong trigger
        to_bot = self.inspect('真的吗', reply_to_bot=True)
        self.assertTrue(to_bot.eligible and to_bot.strong)

        # #5 reply to other downweights by directed_dialogue_multiplier, or skips when 0
        self.config['filters']['directed_dialogue_multiplier'] = 0.25
        to_other = self.inspect('你吃了啥', reply_to_other=True)
        self.assertTrue(to_other.eligible)
        self.assertAlmostEqual(to_other.multiplier, 0.25)
        self.config['filters']['directed_dialogue_multiplier'] = 0.0
        skipped = self.inspect('你吃了啥', reply_to_other=True)
        self.assertEqual((skipped.reason, skipped.cache, skipped.eligible), ('directed_dialogue', True, False))
        self.config['filters']['directed_dialogue_multiplier'] = 0.2

        # #9 refusal word when replying to another human does not trigger bot refusal
        refusal_other = self.inspect('闭嘴', reply_to_other=True)
        self.assertFalse(refusal_other.refuses)
        refusal_bot = self.inspect('闭嘴', reply_to_other=False)
        self.assertTrue(refusal_bot.refuses)
        self.assertEqual(refusal_bot.reason, 'explicit_refusal')

        # #12 ignore_at_all overrides at_all_policy='force' unless @Bot is also present
        self.config['filters']['at_all_policy'] = 'force'
        self.config['filters']['ignore_at_all'] = True
        ignored = self.inspect('[AtAll] 全体公告')
        self.assertEqual((ignored.reason, ignored.cache, ignored.eligible), ('at_all', True, False))
        with_bot = self.inspect('[AtAll] <@bot> 看一下')
        self.assertTrue(with_bot.eligible and with_bot.strong)
        self.config['filters']['ignore_at_all'] = False
        forced = self.inspect('[AtAll] 全体公告')
        self.assertTrue(forced.eligible and forced.strong)


_NO_BODY = object()


class StubRequest:
    payload = _NO_BODY
    query = {}

    async def json(self, default=None):
        return default if self.payload is _NO_BODY else self.payload


class StubStar:
    def __init__(self, context):
        self.context = context


def decorator(*args, **kwargs):
    return lambda function: function


def astrbot_stubs(request):
    names = ('astrbot', 'astrbot.api', 'astrbot.api.event', 'astrbot.api.star', 'astrbot.api.web')
    modules = {name: ModuleType(name) for name in names}
    modules['astrbot'].__path__ = []
    modules['astrbot.api'].__path__ = []
    api = modules['astrbot.api']
    api.AstrBotConfig = StubConfig
    api.logger = logging.getLogger(__name__)
    event = modules['astrbot.api.event']
    event.AstrMessageEvent = object
    event.filter = SimpleNamespace(**{name: decorator for name in (
        'event_message_type', 'command', 'on_llm_request', 'on_llm_response', 'on_decorating_result', 'after_message_sent',
    )}, EventMessageType=SimpleNamespace(ALL=0, GROUP_MESSAGE=1, PRIVATE_MESSAGE=2))
    star = modules['astrbot.api.star']
    star.Star, star.Context, star.StarTools = StubStar, object, object
    web = modules['astrbot.api.web']
    web.request = request
    web.json_response = lambda body: SimpleNamespace(status_code=200, body=body)
    web.error_response = lambda message, *, status_code: SimpleNamespace(status_code=status_code, body={'message': message})
    return modules


class PluginTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.request = StubRequest()
        module_names = ('astrbot_plugin_hsi_group_chat.main', 'astrbot_plugin_hsi_group_chat.page_api')
        self.enterContext(patch.dict(sys.modules, astrbot_stubs(self.request)))
        for name in module_names:
            self.addCleanup(sys.modules.pop, name, None)
            sys.modules.pop(name, None)
        main = self.main = importlib.import_module(module_names[0])
        self.routes = {}
        self.config = StubConfig()
        self.plugin = main.ChatRhythmPlugin(SimpleNamespace(
            register_web_api=lambda route, handler, methods, desc: self.routes.update({(methods[0], route): handler}),
            get_all_providers=lambda: [SimpleNamespace(meta=lambda: SimpleNamespace(id='local', model='test-model', type='stub'))],
            conversation_manager=None,
        ), self.config, data_dir=self.path)
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin.groups['qq:GroupMessage:g1'] = main.GroupRuntime('g1', 'qq_official', 'qq', last_seen=42)
        await self.plugin.initialize()

    async def call(self, method, endpoint, payload=_NO_BODY, *, query=None, status=200):
        self.request.payload = payload
        self.request.query = query or {}
        response = await self.routes[(method, '/astrbot_plugin_hsi_group_chat/' + endpoint)]()
        self.assertEqual(response.status_code, status, response.body)
        return response.body


class GroupMessageTests(PluginTestCase):
    session = 'qq:GroupMessage:g1'

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.runtime = self.plugin.groups[self.session]
        self.conversation = SimpleNamespace(cid='c1', history=[])
        self.plugin.store.manager = SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value='c1'),
            get_conversation=AsyncMock(return_value=self.conversation),
            update_conversation=AsyncMock(side_effect=lambda session, conversation_id, history:
                                          setattr(self.conversation, 'history', history)),
        )
        self.plugin.config.update({
            'filters': {'smart_enabled': False},
            'rhythm': {'base_probability': 1.0, 'candidate_cooldown': 0.0,
                       'frequency_enabled': False, 'interest_words': ['Python']},
        })
        self.random = self.enterContext(patch('astrbot_plugin_hsi_group_chat.main.random.random', return_value=0.0))
        self.plugin.decision.decide = AsyncMock(return_value=False)

    def event(self, uid, mid, text, *components):
        extra = {}
        return SimpleNamespace(
            unified_msg_origin=self.session, message_obj=SimpleNamespace(message_id=mid, timestamp=time.time()),
            get_group_id=lambda: 'g1', get_platform_name=lambda: 'qq_official', get_platform_id=lambda: 'qq',
            get_messages=lambda: components or (Plain(text),), get_message_str=lambda: text,
            get_sender_id=lambda: uid, get_sender_name=lambda: uid, get_self_id=lambda: 'bot',
            is_at_or_wake_command=False, should_call_llm=lambda value: None,
            get_extra=extra.get, set_extra=extra.__setitem__, get_result=lambda: None,
            request_llm=lambda **kwargs: SimpleNamespace(**kwargs),
        )

    async def handle(self, event):
        return [item async for item in self.plugin.group_message(event)]

    async def test_group_records_sender_card_and_qq_nickname(self):
        cases = (
            ('dict-user', {'sender': {'card': '群名片', 'nickname': 'QQ名字'}}, '群名片', 'QQ名字'),
            ('object-user', SimpleNamespace(sender=SimpleNamespace(card='', nickname='对象昵称')), '', '对象昵称'),
            ('fallback-user', None, '', 'fallback-user'),
        )
        for uid, raw, group_nickname, qq_nickname in cases:
            with self.subTest(uid=uid):
                event = self.event(uid, uid, '普通消息')
                event.message_obj.raw_message = raw
                await self.handle(event)
                member = self.plugin.aliases.snapshot()['seen_members'][uid]
                self.assertEqual(member['groups']['g1']['group_nickname'], group_nickname)
                self.assertEqual(member['qq_nickname'], qq_nickname)
                self.assertEqual(self.plugin.aliases.display(uid, group_id='g1'), group_nickname or qq_nickname)

    async def test_batch_scores_earlier_question_interest_and_maximum_multiplier(self):
        self.plugin.config.update({'filters': {'smart_enabled': True, 'smart_wait': 30.0, 'smart_max_batch': 2}})
        anchor = await start(self.handle(self.event('alice', '1', '一起玩 Python？')))
        self.assertFalse(anchor.done())
        await self.handle(self.event('alice', '2', '[图片]', Image()))
        await asyncio.wait_for(anchor, 1)
        self.assertEqual(self.runtime.probability['interest_hits'], ('Python',))
        self.assertEqual(self.runtime.probability['multiplier'], 1.0)
        self.assertGreater(self.runtime.probability['quality'], 0)
        self.plugin.decision.decide.assert_awaited_once()

    def start_blocking_decision(self, release):
        async def decide(session, config, prompt, trace):
            if trace.message == '开场聊天':
                await release.wait()
            trace.ai_result = False
            return False

        self.plugin.decision.decide.side_effect = decide
        return start(self.handle(self.event('alice', '1', '开场聊天')))

    async def test_busy_group_rechecks_only_latest_important_followup(self):
        release = asyncio.Event()
        anchor = await self.start_blocking_decision(release)
        self.assertEqual(self.runtime.active_user_id, 'alice')
        self.plugin.config.update({'filters': {'smart_enabled': True, 'smart_wait': 30.0}})
        same_user = await start(self.handle(self.event('alice', '2', '再补充一句')))
        self.assertIsNotNone(self.runtime.queued_seq)
        await self.handle(self.event('bob', '3', '路过闲聊'))
        interest = await start(self.handle(self.event('bob', '4', 'Python 代码')))
        question = await start(self.handle(self.event('carol', '5', '什么时候开始？')))
        self.assertFalse(question.done())
        release.set()
        await asyncio.wait_for(asyncio.gather(anchor, same_user, interest, question), 1)
        outcomes = {trace.message: trace.outcome for trace in self.plugin.decision.traces}
        self.assertEqual(outcomes['再补充一句'], 'superseded_during_reply')
        self.assertEqual(outcomes['Python 代码'], 'superseded_during_reply')
        self.assertEqual(outcomes['路过闲聊'], 'reply_in_progress')
        self.assertEqual(outcomes['什么时候开始？'], 'decision_no')
        self.assertEqual(self.plugin.decision.decide.await_count, 2)
        self.assertIsNone(self.runtime.queued_seq)
        self.assertEqual(self.runtime.active_user_id, '')

    async def test_reset_cancels_deferred_followup(self):
        release = asyncio.Event()
        anchor = await self.start_blocking_decision(release)
        queued = await start(self.handle(self.event('bob', '2', '明天见？')))
        self.assertIsNotNone(self.runtime.queued_seq)
        self.plugin.group_action(self.session, 'reset')
        release.set()
        await asyncio.wait_for(asyncio.gather(anchor, queued), 1)
        self.assertEqual(self.plugin.decision.traces[-1].outcome, 'cancelled')
        self.assertIsNone(self.runtime.queued_seq)
        self.plugin.decision.decide.assert_awaited_once()

    async def test_deferred_followup_waits_while_native_reply_is_in_flight(self):
        event = self.event('alice', '1', '[At:bot] 开场聊天')
        generator = await self.enterAsyncContext(aclosing(self.plugin.group_message(event)))
        await anext(generator)
        queued = await start(self.handle(self.event('bob', '2', '明天见？')))
        self.assertFalse(queued.done())
        self.plugin.decision.decide.assert_not_awaited()
        self.assertIsNone(await anext(generator, None))
        await asyncio.wait_for(queued, 1)
        self.plugin.decision.decide.assert_awaited_once()

    async def test_recent_bot_quote_waits_for_active_reply_and_bypasses_decision(self):
        self.assertTrue(await self.plugin.store.promote(
            self.session, self.conversation, [], '活动从下午两点开始', 'g1', through=0,
        ))
        release = asyncio.Event()
        anchor = await self.start_blocking_decision(release)
        event = self.event('bob', '2', '收到消息', Plain('收到消息'), Reply('outgoing', '活动从下午两点开始'))
        reply = await start(self.handle(event))
        self.assertFalse(reply.done())
        self.assertIsNone(self.runtime.queued_seq)
        release.set()
        await asyncio.wait_for(anchor, 1)
        self.assertEqual(len(await asyncio.wait_for(reply, 1)), 1)
        self.assertTrue(self.runtime.probability['strong'])
        self.plugin.decision.decide.assert_awaited_once()

    async def test_directed_dialogue_applies_once_and_zero_skips_model(self):
        general = self.plugin.config.data['general']
        self.plugin.store.add(self.session, ChatMessage('bob', 'bob', '原问题', time.time(), message_id='bob-1'),
                              general, time.monotonic())
        self.random.return_value = 0.9
        explicit = self.event('alice', '1', '我来回答', Plain('我来回答'), Reply('bob-1', '原问题'))
        await self.handle(explicit)
        self.assertAlmostEqual(self.runtime.probability['multiplier'], 0.3)
        await self.handle(self.event('bob', '2', '继续讨论'))
        self.assertAlmostEqual(self.runtime.probability['multiplier'], 0.6)
        self.plugin.config.update({'filters': {'at_others_policy': 'normal'}})
        await self.handle(self.event('alice', '3', '[At:bob] 打个招呼'))
        self.assertAlmostEqual(self.runtime.probability['multiplier'], 0.3)
        self.plugin.config.update({'filters': {'inferred_dialogue_multiplier': 0.0}})
        await self.handle(self.event('bob', '4', '你看这个'))
        self.assertEqual(self.plugin.decision.traces[-1].outcome, 'directed_dialogue')
        self.plugin.decision.decide.assert_not_awaited()

    async def test_filtered_placeholders_and_omission_reach_prompts_and_history_safely(self):
        self.plugin.config.update({
            'general': {'cache_limit': 1, 'reply_context_limit': 3},
            'rhythm': {'decision_context_limit': 3},
            'filters': {'blacklist_words': ['秘密口令']},
        })
        self.conversation.history = [{'role': 'assistant', 'content': '官方历史'}]
        self.random.return_value = 1.0
        await self.handle(self.event('alice', '1', '过早的消息'))
        await self.handle(self.event('alice', '2', '秘密口令', Plain('秘密口令'), Reply('x', '敏感引用')))
        await self.handle(self.event('alice', '3', '[表情][图片]'))
        self.plugin.decision.decide.assert_not_awaited()

        self.random.return_value = 0.0
        self.plugin.decision.decide.return_value = True
        event = self.event('alice', '4', '接下来呢？')
        generator = await self.enterAsyncContext(aclosing(self.plugin.group_message(event)))
        await anext(generator)
        run = event.get_extra(self.main.GROUP_RUN)
        decision_prompt = self.plugin.decision.decide.await_args.args[2]
        for prompt in (decision_prompt, run.prompt):
            ordered = ['官方历史', '（中间省略 1 条群聊消息）', '[略过了一条消息]', '[发了个表情]', '\n[最新发言]\n']
            indexes = [prompt.index(text) for text in ordered]
            self.assertEqual(indexes, sorted(indexes))
            for hidden in ('过早的消息', '秘密口令', '敏感引用', '[表情][图片]'):
                self.assertNotIn(hidden, prompt)
        await self.plugin._commit(event, run, '安全回复')
        history = json.dumps(self.conversation.history, ensure_ascii=False)
        self.assertIn('[略过了一条消息]', history)
        self.assertIn('[发了个表情]', history)
        self.assertNotIn('秘密口令', history)
        self.assertNotIn('敏感引用', history)
        self.assertEqual(self.plugin.store.dropped_count(self.session), 0)

    async def test_astrbot_430_native_writer_overwrite_is_recovered_on_commit(self):
        old_turns = [
            {'role': 'user', 'content': '09:00 alice: 之前的历史', 'chat_rhythm': {'user_id': 'alice', 'nickname': 'alice', 'text': '之前的历史', 'timestamp': 100.0, 'arrival_seq': 0}},
            {'role': 'assistant', 'content': '之前的回复', 'chat_rhythm_commit': 'old:0'},
        ]
        self.conversation.history = list(old_turns)
        self.random.return_value = 0.0
        self.plugin.decision.decide.return_value = True
        event = self.event('alice', '10', '新版兼容吗？')
        generator = await self.enterAsyncContext(aclosing(self.plugin.group_message(event)))
        await anext(generator)
        run = event.get_extra(self.main.GROUP_RUN)
        # Simulate AstrBot 4.30 ConversationEventWriter rebasing history with begin_dialogs + giant group prompt + reply.
        self.conversation.history = [
            {'role': 'user', 'content': '人设开场白'},
            {'role': 'user', 'content': run.prompt},
            {'role': 'assistant', 'content': '原生已写回复'},
        ]
        await self.plugin._commit(event, run, '原生已写回复')
        history = self.conversation.history
        self.assertEqual(history[:2], old_turns)
        self.assertEqual(len(history), 4)
        self.assertIn('chat_rhythm', history[2])
        self.assertEqual(history[3]['role'], 'assistant')
        self.assertEqual(history[3]['content'], '原生已写回复')
        self.assertNotIn('[最新发言]', json.dumps(history, ensure_ascii=False))
        self.assertNotIn('人设开场白', json.dumps(history, ensure_ascii=False))

    async def test_astrbot_430_native_writer_overwrite_is_restored_when_reply_suppressed(self):
        old_turns = [
            {'role': 'user', 'content': '09:00 alice: 保留我', 'chat_rhythm': {'user_id': 'alice', 'nickname': 'alice', 'text': '保留我', 'timestamp': 100.0, 'arrival_seq': 0}},
            {'role': 'assistant', 'content': '保留回复', 'chat_rhythm_commit': 'old:0'},
        ]
        self.conversation.history = list(old_turns)
        self.random.return_value = 0.0
        self.plugin.decision.decide.return_value = True
        event = self.event('alice', '11', '这句回复被拦截')
        generator = await self.enterAsyncContext(aclosing(self.plugin.group_message(event)))
        await anext(generator)
        run = event.get_extra(self.main.GROUP_RUN)
        # Simulate 4.30 writer overwriting DB before reply gets suppressed (e.g. duplicate_reply).
        self.conversation.history = [
            {'role': 'user', 'content': run.prompt},
            {'role': 'assistant', 'content': '重复回复'},
        ]
        run.decorated = True
        run.text = ''
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        self.assertEqual(self.conversation.history, old_turns)

    async def test_update_history_retries_on_conversation_conflict_error(self):
        class ConversationConflictError(RuntimeError):
            pass

        self.conversation.history = [{'role': 'assistant', 'content': '初始'}]
        original_update = self.plugin.store.manager.update_conversation
        attempts = 0

        async def flaky_update(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConversationConflictError('revision mismatch')
            return await original_update(*args, **kwargs)

        self.plugin.store.manager.update_conversation = flaky_update
        ok = await self.plugin.store.append_assistant(self.session, self.conversation.cid, '重试成功')
        self.assertTrue(ok)
        self.assertEqual(attempts, 2)
        self.assertEqual(self.conversation.history[-1]['content'], '重试成功')


class PageApiTests(PluginTestCase):
    async def test_status_traces_and_single_group_actions(self):
        self.assertEqual(len(self.routes), 20)
        session = 'qq:GroupMessage:g1'
        self.plugin.decision.start('g1', '原消息', 'eligible')
        status = await self.call('GET', 'status')
        self.assertEqual(status['providers'], [{'id': 'local', 'model': 'test-model', 'type': 'stub'}])
        self.assertEqual(status['discovered_groups'][0]['session'], session)
        self.assertIn('current_probability', status['groups'][session])
        self.assertEqual((await self.call('GET', 'traces'))['traces'][0]['message'], '原消息')
        for action, expected in [('pause', True), ('resume', False), ('clear_cache', False), ('reset', False)]:
            updated = await self.call('POST', 'group/action', {'session': session, 'action': action})
            self.assertEqual(updated['groups'][session]['paused'], expected)
        await self.call('POST', 'group/action', {'group_id': 'unknown', 'action': 'pause'}, status=404)

    async def test_status_restores_persisted_groups_and_returns_daily_summary(self):
        plugin = self.plugin
        plugin.groups.clear()
        store = plugin.proactive.store
        group = 'qq-main:GroupMessage:restored'
        private = 'qq-main:FriendMessage:friend'
        runtime_only = 'qq-main:FriendMessage:runtime-only'
        today = datetime(2026, 12, 2, 12)
        yesterday = today - timedelta(days=1)
        store.mark_human_activity(group, now=yesterday.timestamp(), group_id='restored', platform='qq_official')
        store.mark_human_activity(private, user_id='friend', is_private=True)
        store.record_result('qq-main:GroupMessage:old', content='昨日群聊', topic_hint='', status='sent', dt=yesterday)
        store.record_result(group, content='今日群聊', topic_hint='', status='sent', dt=today)
        for content in ('今日私聊一', '今日私聊二'):
            store.record_result(private, content=content, topic_hint='', status='sent', dt=today, is_private=True)
        plugin.proactive.store = ProactiveStore(self.path)
        plugin._private_runtimes.update({private: object(), runtime_only: object()})
        plugin.config.update({'proactive': {'enabled': True, 'scout_provider_id': 'local'},
                              'private_chat': {'proactive_enabled': True}})
        self.assertFalse(plugin.groups)
        with patch('astrbot_plugin_hsi_group_chat.page_api.datetime') as clock:
            clock.now.return_value = today
            status = await self.call('GET', 'status')
        self.assertEqual(set(status['groups']), {group, 'qq-main:GroupMessage:old'})
        self.assertEqual(status['discovered_groups'][0], {
            'session': group, 'group_id': 'restored', 'platform': 'qq_official',
            'platform_id': 'qq-main', 'last_seen': yesterday.timestamp(),
        })
        self.assertEqual(status['summary'], {
            'private_sessions': 2, 'group_today_total': 1, 'private_today_total': 2,
            'proactive_enabled': True, 'scout_enabled': True, 'private_proactive_enabled': True,
        })
        restored = plugin.groups[group]
        for action, paused in (('pause', True), ('resume', False), ('pause', True), ('reset', False)):
            updated = await self.call('POST', 'group/action', {'session': group, 'action': action})
            self.assertEqual(updated['groups'][group]['paused'], paused)
            status = await self.call('GET', 'status')
            self.assertEqual(status['groups'][group]['paused'], paused)
            self.assertIs(plugin.groups[group], restored)

    async def test_private_status_and_actions_restore_persisted_sessions(self):
        session = 'qq:FriendMessage:u1'
        group = 'qq:GroupMessage:g1'
        store = self.plugin.proactive.store
        store.mark_human_activity(session, user_id='u1', target_name='好友', is_private=True, platform='qq_official')
        store.mark_bot_activity(session, now=100)
        store.record_result(session, content='先预览', topic_hint='随聊', status='preview')
        store.record_result(group, content='群记录', topic_hint='随聊', status='sent')
        store.record_result(session, content='已发私聊', topic_hint='续聊', status='sent')
        self.plugin._record_private_trace(session, 'u1', '好友', 'qq_official', '旧', outcome='replied')
        self.plugin._record_private_trace(session, 'u1', '好友', 'qq_official', '新', outcome='emoji_reacted')
        status = await self.call('GET', 'private/status')
        self.assertEqual(set(status['sessions']), {session})
        self.assertEqual(status['sessions'][session]['display_name'], '好友')
        self.assertGreater(status['sessions'][session]['last_bot_ts'], 100)
        self.assertEqual(status['today_proactive_total'], 1)
        self.assertEqual([r['content'] for r in status['proactive_records']], ['已发私聊', '先预览'])
        self.assertEqual([t['preview'] for t in status['traces']], ['新', '旧'])
        self.assertIsInstance(status['in_quiet_hours'], bool)
        self.assertNotIn(session, self.plugin._private_runtimes)
        for action, paused in [('pause', True), ('resume', False), ('pause', True), ('reset', False)]:
            updated = await self.call('POST', 'private/action', {'session': session, 'action': action})
            self.assertEqual(updated['status']['sessions'][session]['paused'], paused)
            self.assertEqual(updated['status']['today_proactive_total'], 1)
        self.assertIn(session, self.plugin._private_runtimes)
        for payload in ({'action': 'pause'}, {'session': 123, 'action': 'pause'},
                        {'session': session, 'action': 'clear_cache'}, {'session': session, 'action': []}):
            await self.call('POST', 'private/action', payload, status=400)
        await self.call('POST', 'private/action', {'session': group, 'action': 'pause'}, status=404)

    async def test_private_status_exposes_console_fields_and_expires_emotion(self):
        session = 'qq:FriendMessage:u1'
        plugin = self.plugin
        plugin.aliases.upsert_alias(user_id='u1', alias='称呼', note='私聊备注')
        plugin.config.update({'style': {'emotion_enabled': True}})
        runtime = self.main.PrivateRuntime(session, 'u1', '昵称', 'qq_official',
                                           emotion='开心', emotion_updated=time.monotonic())
        plugin._private_runtimes[session] = runtime
        plugin._private_active[session] = asyncio.Event()

        async def current():
            snapshot = await self.call('GET', 'private/status')
            return snapshot['sessions'][session]

        status = await current()
        self.assertEqual((status['alias'], status['note'], status['display_name']), ('称呼', '私聊备注', '称呼(昵称)'))
        self.assertTrue(status['in_flight'])
        self.assertEqual(status['emotion'], '开心')
        self.assertEqual((status['proactive_eligible'], status['proactive_reason']),
                         (status['eligible'], status['reason']))
        runtime.emotion_updated -= 181
        self.assertEqual((await current())['emotion'], '平静')
        runtime.emotion_updated = time.monotonic()
        plugin.config.update({'style': {'emotion_enabled': False}})
        self.assertEqual((await current())['emotion'], '平静')

    async def test_config_hot_save_and_validation(self):
        original = await self.call('GET', 'config')
        self.assertIn('items', original['schema']['rhythm'])
        updated = await self.call('POST', 'config', {'rhythm': {'base_probability': 0.5}})
        self.assertEqual(updated['config']['rhythm']['base_probability'], 0.5)
        self.assertEqual(self.config.saves, 1)
        await self.call('POST', 'config', {'rhythm': {'base_probability': -0.1}}, status=400)
        await self.call('POST', 'config', [], status=400)
        self.assertEqual(self.config.saves, 1)

    async def test_simulation_and_prompt_preview_use_draft_without_saving(self):
        scenario = await self.call('POST', 'probability/simulate', {
            'text': '想玩 Python 吗？', 'after_turns_left': 2,
            'config': {'rhythm': {'interest_words': ['Python']}},
        })
        result = scenario['breakdown']
        self.assertEqual(result['interest_hits'], ('Python',))
        self.assertEqual(result['after_turns_left'], 2)
        self.assertGreater(result['probability'], result['base'])
        self.assertEqual(self.plugin.config.data['rhythm']['interest_words'], [])
        await self.call('POST', 'probability/simulate', {'density_count': -1}, status=400)
        preview = await self.call('POST', 'prompts/preview', {
            'history': ['上一条'], 'latest': '最新一条', 'note': '测试备注',
            'existing': '原始人设', 'time_cue': '[距上次 30 分钟]', 'quiet_cue': '[深夜软提示]',
            'config': {'rhythm': {'decision_bias': 'aggressive'}},
        })
        self.assertIn('优先输出 yes', preview['decision']['prompt'])
        self.assertIn('测试备注', preview['reply_system']['prompt'])
        self.assertIn('最新一条', preview['reply_user']['prompt'])
        self.assertEqual(preview['reply_user']['chars'], len(preview['reply_user']['prompt']))
        self.assertGreater(preview['decision']['estimated_tokens'], 0)
        private = preview['private_system']['prompt']
        self.assertTrue(private.endswith('原始人设\n\n[对方备注：测试备注]\n[距上次 30 分钟]\n[深夜软提示]'))
        await self.call('POST', 'prompts/preview', {'quiet_cue': 1}, status=400)
        await self.call('POST', 'prompts/preview')
        self.assertEqual(self.config.saves, 0)

    async def test_alias_endpoints_discover_edit_export_delete_and_reset(self):
        self.plugin.aliases.record_seen('u', group_id='g1', group_nickname='群名片', qq_nickname='QQ名字', now=42)
        data = await self.call('GET', 'aliases')
        self.assertEqual(len(data['aliases']), 0)
        member = data['unaliased_members'][0]
        self.assertEqual((member['user_id'], member['nickname'], member['group_nickname'], member['qq_nickname']),
                         ('u', '群名片', '群名片', 'QQ名字'))
        added = await self.call('POST', 'aliases/upsert', {
            'user_id': 'u', 'alias': '称呼', 'group_nicknames': ['群名片'], 'qq_nicknames': ['QQ名字'],
        })
        self.assertEqual(added['alias']['group_nicknames'], ['群名片'])
        self.assertEqual(added['alias']['qq_nicknames'], ['QQ名字'])
        self.assertEqual(added['alias']['nicknames'], ['群名片', 'QQ名字'])
        key = added['alias']['key']
        self.assertEqual((await self.call('GET', 'aliases'))['unaliased_members'], [])
        exported = await self.call('GET', 'aliases/export_livingmemory', query={'platform': 'qq_official'})
        self.assertIn('qq_official:u=称呼', exported['identity_aliases'].splitlines())
        await self.call('POST', 'aliases/delete', {'key': key})
        await self.call('POST', 'aliases/delete', {'key': key}, status=404)
        reset = await self.call('POST', 'aliases/reset_presets')
        self.assertEqual(len(reset['aliases']), 0)
