import asyncio
import importlib
import json
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot_plugin_hsi_group_chat.core.alias_manager import AliasManager
from astrbot_plugin_hsi_group_chat.core.config import Config
from astrbot_plugin_hsi_group_chat.core.context_store import ChatMessage, ContextStore
from astrbot_plugin_hsi_group_chat.core.private_chat import (
    PrivateChat, build_quiet_cue, build_time_cue, compute_debounce_wait, decode_separator, is_in_quiet_hours,
    track_private_emotion,
)
from astrbot_plugin_hsi_group_chat.core.proactive import ProactiveStore
from astrbot_plugin_hsi_group_chat.core.reply_bridge import ReplyBridge

from test_concurrency_and_api import StubConfig, StubRequest, astrbot_stubs


@dataclass
class Plain:
    text: str


@dataclass
class Reply:
    id: str = ''
    message_str: str = ''


@dataclass
class Poke:
    qq: str = ''
    target_id: str = ''


@dataclass
class Face:
    id: str = '14'


@dataclass
class Image:
    url: str = 'https://example.invalid/image.png'
    sub_type: int = 0


class PrivateChatHelpersTests(unittest.TestCase):
    def test_private_emotion_recognizes_tiredness_and_boredom_with_negation(self):
        style = Config().data['style']
        for text, expected in (('今天好累', '疲惫'), ('好无聊', '无聊'), ('不累', '平静'),
                               ('不觉得好累', '平静'), ('不无聊', '平静')):
            with self.subTest(text=text):
                self.assertEqual(track_private_emotion(text, style), expected)

    def test_time_cue_labels_each_period_at_its_start(self):
        settings = Config().data['private_chat']
        periods = ((5, '清晨'), (8, '上午'), (11, '午间'), (14, '下午'),
                   (18, '傍晚'), (20, '晚间'), (0, '深夜'))
        for hour, period in periods:
            with self.subTest(hour=hour):
                stamp = datetime(2026, 12, 2, hour).timestamp()
                self.assertIn(f'周三 {period} {hour:02}:00', build_time_cue(stamp, stamp - 1800, settings))

    def test_new_config_defaults_and_legacy_emoji_sync(self):
        config = Config({'private_chat': {'ignore_emoji': False}})
        private = config.data['private_chat']
        for key, expected in {
            'share_group_context': True, 'share_group_context_limit': 10,
            'smart_debounce': True, 'emoji_policy': 'normal', 'emoji_react_replies': ['👀', '？', '乐', '哈哈', '👌'],
            'emoji_react_cooldown': 30.0, 'emoji_react_id': '424', 'time_gap_enabled': True,
            'time_gap_minutes': 30.0, 'quiet_enabled': True, 'quiet_start_time': '01:00', 'quiet_end_time': '08:30',
            'proactive_enabled': False, 'proactive_users': [], 'proactive_daily_max': 3,
            'proactive_min_interval_hours': 3.5, 'proactive_idle_min_minutes': 75.0, 'proactive_idle_max_hours': 48.0,
            'proactive_max_consecutive_unanswered': 2, 'proactive_unanswered_backoff_factor': 1.5, 'proactive_active_start_time': '09:30',
            'proactive_active_end_time': '23:00', 'proactive_trigger_probability': 0.2,
            'proactive_use_recent_context': True, 'proactive_use_livingmemory': True, 'proactive_use_live_feeds': False,
        }.items():
            with self.subTest(key=key):
                self.assertEqual(private[key], expected)
        self.assertEqual(Config().data['private_chat']['emoji_policy'], 'ignore')
        self.assertEqual(len(private['proactive_topics']), 3)
        self.assertIn('怎么不理我', private['proactive_prompt'])
        for patch, policy, ignore in (
            ({'emoji_policy': 'react', 'ignore_emoji': True}, 'react', False),
            ({'ignore_emoji': True, 'emoji_policy': 'normal'}, 'normal', False),
            ({'emoji_policy': 'ignore'}, 'ignore', True),
            ({'ignore_emoji': False}, 'normal', False),
            ({'ignore_emoji': True}, 'ignore', True),
        ):
            updated = config.update({'private_chat': patch})['private_chat']
            self.assertEqual((updated['emoji_policy'], updated['ignore_emoji']), (policy, ignore))
            self.assertEqual(config.data['private_chat'], updated)

    def test_private_probability_and_clock_validation(self):
        for field in ('quiet_start_time', 'quiet_end_time', 'proactive_active_start_time', 'proactive_active_end_time'):
            for invalid in ('1:00', '01:60', '24:00', '', 930):
                with self.subTest(field=field, invalid=invalid), self.assertRaisesRegex(ValueError, field):
                    Config().update({'private_chat': {field: invalid}})
            data = Config().update({'private_chat': {field: ' 23:59 '}})
            self.assertEqual(data['private_chat'][field], '23:59')
        for field in ('proactive_trigger_probability', 'poke_reverse_probability'):
            for invalid in (-0.01, 1.01, float('nan'), True):
                with self.subTest(field=field, invalid=invalid), self.assertRaisesRegex(ValueError, rf'private_chat\.{field}'):
                    Config().update({'private_chat': {field: invalid}})
            for probability in (0, 1):
                with self.subTest(field=field, probability=probability):
                    data = Config().update({'private_chat': {field: probability}})
                    self.assertEqual(data['private_chat'][field], probability)

    def test_semantic_debounce_extends_or_shortens_within_limit(self):
        cfg = Config().data['private_chat']
        for text, parts, quote, expected in (
            ('好啊', (), False, 3.0), ('等下', (), False, 3.0),
            ('我刚想和你说，但是', (), False, 3.0), ('明天再聊……', (), False, 3.0),
            ('[图片]', [Image()], False, 3.2), ('', [Image()], False, 3.2), ('', [Image(sub_type=1)], False, 2.0),
            ('明天是要跟你一起去吗？', (), False, 1.3),
            ('我们这就去', (), True, 1.3), ('我们这就去', (), False, 2.0), ('好啊！', (), False, 2.0),
        ):
            with self.subTest(text=text, quote=quote, parts=parts):
                self.assertEqual(compute_debounce_wait(text, parts, cfg, has_reply=quote), (expected, 6.0))
        self.assertEqual(compute_debounce_wait('等下', (), dict(cfg, aggregate_max_wait=2.2)), (2.2, 2.2))
        self.assertEqual(compute_debounce_wait('等下', (), dict(cfg, smart_debounce=False)), (2.0, 6.0))
        self.assertEqual(compute_debounce_wait('等下', (), dict(cfg, aggregate_wait=0.0)), (0.0, 6.0))
        self.assertEqual(compute_debounce_wait('等下', (), {'aggregate_wait': 2.0, 'aggregate_max_wait': 0}), (3.0, 5.0))

    def test_time_gap_quiet_hours_and_static_prompt_prefix(self):
        cfg = Config().data
        settings = cfg['private_chat']
        now = datetime(2026, 12, 2, 8, 29)
        stamp = now.timestamp()
        for last in (0, stamp, stamp + 1, stamp - 1799):
            self.assertEqual(build_time_cue(stamp, last, settings), '')
        self.assertEqual(build_time_cue(stamp, stamp - 1800, settings), '[当前时间：周三 上午 08:29 · 距上次私聊约 30 分钟]')
        self.assertIn('约 2 小时', build_time_cue(stamp, stamp - 6600, settings))
        self.assertIn('跨天首次对话，距上次私聊约 9 小时', build_time_cue(stamp, stamp - 9 * 3600, settings))
        self.assertIn('距上次私聊约 2 天', build_time_cue(stamp, stamp - 2 * 86400, settings))
        self.assertEqual(build_time_cue(stamp, stamp - 1800, dict(settings, time_gap_enabled=False)), '')
        self.assertFalse(is_in_quiet_hours(now.replace(hour=0, minute=59), settings))
        self.assertTrue(is_in_quiet_hours(now.replace(hour=1, minute=0), settings))
        self.assertTrue(is_in_quiet_hours(now, settings))
        self.assertFalse(is_in_quiet_hours(now + timedelta(minutes=1), settings))
        wrap = dict(settings, quiet_start_time='23:00')
        self.assertTrue(is_in_quiet_hours(now.replace(hour=23), wrap))
        self.assertTrue(is_in_quiet_hours(now.replace(hour=0), wrap))
        self.assertEqual(build_quiet_cue(now, dict(settings, quiet_enabled=False)), '')
        self.assertEqual(build_quiet_cue(now, dict(settings, quiet_cue='  ')), '')
        time_cue = build_time_cue(stamp, stamp - 1800, settings)
        quiet_cue = build_quiet_cue(now, settings)
        self.assertIn('依然正常陪聊', quiet_cue)
        cfg['prompts']['private_reply_prompt'] = '私聊规范'
        prefix = '私聊规范\n\n原始人设\n\n'
        for emotion, note, cues, expected in (
            ('平静', '', {}, prefix.rstrip()),
            ('开心', '熟人', {'time_cue': time_cue, 'quiet_cue': quiet_cue},
             prefix + '\n'.join(('[对方当前情绪：开心]', '[对方备注：熟人]', time_cue, quiet_cue))),
        ):
            with self.subTest(emotion=emotion, note=note):
                req = SimpleNamespace(prompt='原消息', system_prompt='原始人设', extra_user_content_parts=[])
                ReplyBridge.restore_private(req, cfg, '合并消息', emotion=emotion, note=note, **cues)
                self.assertEqual(req.system_prompt, expected)


class PrivateChatUnitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.request = StubRequest()
        module_names = ('astrbot_plugin_hsi_group_chat.main', 'astrbot_plugin_hsi_group_chat.page_api')
        self.enterContext(patch.dict(sys.modules, astrbot_stubs(self.request)))
        for name in module_names:
            self.addCleanup(sys.modules.pop, name, None)
            sys.modules.pop(name, None)
        self.main = importlib.import_module(module_names[0])
        self.conv = SimpleNamespace(cid='p1', history=[])
        self.conv_manager = SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value='p1'),
            get_conversation=AsyncMock(return_value=self.conv),
            new_conversation=AsyncMock(return_value='p1'),
            update_conversation=AsyncMock(),
        )
        self.context = SimpleNamespace(
            register_web_api=lambda *args, **kwargs: None,
            get_all_providers=lambda: [],
            get_registered_star=lambda name: None,
            conversation_manager=self.conv_manager,
        )
        self.plugin = self.main.ChatRhythmPlugin(self.context, StubConfig(), data_dir=Path(self.directory.name))
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin.config.update({
            'private_chat': {'enabled': True, 'aggregate_wait': 0.03, 'aggregate_max_wait': 0.1},
        })

    def _make_event(self, text, *, user_id='u1', nickname='Alice', platform='qq_official',
                    components=None, bot_id='bot', message_id='', raw_message=None):
        extras = {}
        called_llm = {'val': False}
        requests = []
        components = list(components) if components is not None else [Plain(text)]
        bot_api = SimpleNamespace(call_action=AsyncMock())

        class Event:
            unified_msg_origin = f'{platform}:FriendMessage:{user_id}'
            message_obj = SimpleNamespace(timestamp=time.time(), message_id=message_id, raw_message=raw_message or {})
            bot = SimpleNamespace(api=bot_api)
            send = AsyncMock()

            def get_platform_name(self):
                return platform

            def get_sender_id(self):
                return user_id

            def get_sender_name(self):
                return nickname

            def get_self_id(self):
                return bot_id

            def get_messages(self):
                return components

            def get_message_str(self):
                return text

            def get_extra(self, key, default=None):
                return extras.get(key, default)

            def set_extra(self, key, value):
                extras[key] = value

            def should_call_llm(self, val):
                called_llm['val'] = val

            def request_llm(self, **kwargs):
                req = SimpleNamespace(system_prompt='原始人设', extra_user_content_parts=[], **kwargs)
                requests.append(req)
                return req

        return Event(), extras, called_llm, requests, bot_api

    def test_platform_exclusion_and_separator_decoding(self):
        cfg = Config().data['private_chat']
        cfg['enabled'] = True
        self.assertFalse(PrivateChat.permits(cfg, 'u1', '你好', platform='webchat'))
        self.assertTrue(PrivateChat.permits(cfg, 'u1', '你好', platform='qq_official'))
        cfg['excluded_platforms'] = ['webchat', 'custom_client']
        self.assertFalse(PrivateChat.permits(cfg, 'u1', '你好', platform='custom_client'))
        self.assertEqual(decode_separator('\\n\\n'), '\n\n')
        self.assertEqual(decode_separator('\\t'), '\t')

    async def test_private_records_raw_qq_nickname(self):
        event, *_ = self._make_event('你好', nickname='平台显示名', raw_message={'sender': {'nickname': 'QQ昵称'}})
        [item async for item in self.plugin.private_message(event)]
        member = self.plugin.aliases.snapshot()['seen_members']['u1']
        self.assertEqual((member['nickname'], member['group_nickname'], member['qq_nickname']), ('QQ昵称', '', 'QQ昵称'))
        self.assertEqual(member['groups'], {})

    async def test_quote_resolution_and_restore_private_prompt(self):
        aliases = AliasManager(self.directory.name)
        aliases.upsert_alias(user_id='u1', alias='Alice', nicknames=['Alice_01'], note='好友')
        store = ContextStore(aliases, None)
        store.remember_bot('s1', '昨晚早点睡')
        private = PrivateChat(store)
        self.addCleanup(private.merger.close)
        cfg = Config().data
        cfg['private_chat'].update(enabled=True, aggregate_enabled=False, separator='\\n')
        stamp = time.mktime((2026, 12, 1, 9, 15, 0, -1, -1, -1))
        msg = ChatMessage('u1', 'Alice_01', '好的收到 [引用消息：昨晚早点睡]', stamp, reply_to_text='昨晚早点睡')
        batch = await private.collect('s1', msg, [Plain('好的收到')], cfg['private_chat'])
        self.assertIn('[回复 你「昨晚早点睡」]', batch.prompt)
        self.assertIn('Alice(Alice_01)', batch.prompt)

        req = SimpleNamespace(prompt='raw', system_prompt='角色人设', extra_user_content_parts=[])
        ReplyBridge.restore_private(req, cfg, batch.prompt, emotion='开心', note='好友')
        self.assertEqual(req.prompt, batch.prompt)
        self.assertIn('你正在私聊，保持人设，像熟朋友一样', req.system_prompt)
        self.assertIn('角色人设', req.system_prompt)
        self.assertIn('[对方当前情绪：开心]', req.system_prompt)
        self.assertIn('[对方备注：好友]', req.system_prompt)

    async def test_public_group_context_only_flows_into_private_replies(self):
        plugin = self.plugin
        plugin.config.update({'private_chat': {'aggregate_enabled': False}})
        group = 'qq:GroupMessage:g1'
        plugin.groups[group] = self.main.GroupRuntime('g1', 'qq_official', 'qq', paused=True)
        now = time.time()

        async def post_public(text, stamp):
            event, *_ = self._make_event(text, message_id=text)
            event.unified_msg_origin = group
            event.get_group_id = lambda: 'g1'
            event.get_platform_id = lambda: 'qq'
            event.is_at_or_wake_command = False
            event.message_obj.timestamp = stamp
            self.assertEqual([req async for req in plugin.group_message(event)], [])

        for i in range(12):
            await post_public(f'公开群聊{i:02}', now - 60 + i)

        async def reply():
            event, extras, _, _, _ = self._make_event('私聊秘密')
            self.assertEqual(len([req async for req in plugin.private_message(event)]), 1)
            return extras[self.main.PRIVATE_RUN], event.unified_msg_origin

        public_turns = tuple(plugin._group_recent_turns[group])
        fresh, session = await reply()
        self.assertIn('[近期群聊背景', fresh.prompt)
        for i in range(12):
            self.assertEqual(f'公开群聊{i:02}' in fresh.prompt, i >= 2)
        immediate, _ = await reply()
        self.assertNotIn('[近期群聊背景', immediate.prompt)
        self.assertEqual({key: tuple(turns) for key, turns in plugin._group_recent_turns.items()},
                         {group: public_turns})

        previous = now - 3600
        plugin._private_runtimes[session].last_seen = previous
        plugin.proactive.store.sessions[session]['last_human_ts'] = previous
        # The last private reply is newer than the group activity, but still far enough back for a gap cue.
        previous_group = now - 7200
        plugin._group_recent_turns[group].clear()
        await post_public('较早的公开消息', previous_group)
        after_gap, _ = await reply()
        self.assertTrue(after_gap.time_cue)
        self.assertIn('较早的公开消息', after_gap.prompt)
        self.assertNotIn(session, plugin._group_recent_turns)
        self.assertTrue(all('私聊秘密' not in turn.text for turns in plugin._group_recent_turns.values()
                            for _, _, turn in turns))

    async def test_pure_qq_emoji_ignored_but_text_with_emoji_passes(self):
        e_emoji, _, called1, reqs1, _ = self._make_event('[表情][图片]')
        async for _ in self.plugin.private_message(e_emoji):
            pass
        self.assertTrue(called1['val'])
        self.assertEqual(reqs1, [])
        self.assertEqual(self.plugin.private_snapshot()['traces'][0]['outcome'], 'emoji_ignored')

        e_mix, _, _, reqs2, _ = self._make_event('[表情] 哈哈笑死')
        async for _ in self.plugin.private_message(e_mix):
            pass
        self.assertEqual(len(reqs2), 1)

    async def test_official_reaction_and_per_session_cooldown(self):
        self.plugin.config.update({'private_chat': {'emoji_policy': 'react', 'emoji_react_replies': ['👀']}})
        for user_id, send, outcome, detail in (
            ('u1', True, 'emoji_reacted', ''), ('u1', False, 'emoji_ignored', 'cooldown'),
            ('u2', True, 'emoji_reacted', ''),
        ):
            event, _, called_llm, _, bot_api = self._make_event('[表情]', user_id=user_id, message_id='123', components=[Face()])
            self.assertEqual([item async for item in self.plugin.private_message(event)], [])
            self.assertTrue(called_llm['val'])
            bot_api.call_action.assert_not_awaited()
            if send:
                event.send.assert_awaited_once()
                self.assertEqual(event.send.await_args.args[0][0].text, '👀')
            else:
                event.send.assert_not_awaited()
            trace = self.plugin.private_snapshot()['traces'][0]
            self.assertEqual((trace['outcome'], trace['detail']), (outcome, detail))

    async def test_napcat_reaction_action_and_graceful_fallback(self):
        self.plugin.config.update({'private_chat': {'emoji_policy': 'react', 'emoji_react_replies': ['乐'],
                                                   'emoji_react_cooldown': 0.0, 'emoji_react_id': '66'}})
        for message_id, platform_failure in (('-456', False), ('456', True), ('not-numeric', False)):
            with self.subTest(message_id=message_id, platform_failure=platform_failure):
                event, _, called_llm, _, bot_api = self._make_event('', platform='aiocqhttp', message_id=message_id, components=[Face()])
                if platform_failure:
                    bot_api.call_action.side_effect = RuntimeError('不支持')
                self.assertEqual([item async for item in self.plugin.private_message(event)], [])
                self.assertTrue(called_llm['val'])
                if message_id == 'not-numeric':
                    bot_api.call_action.assert_not_awaited()
                else:
                    bot_api.call_action.assert_awaited_once_with('set_msg_emoji_like', message_id=int(message_id), emoji_id='66', set=True)
                if platform_failure or message_id == 'not-numeric':
                    self.assertEqual(event.send.await_args.args[0][0].text, '乐')
                else:
                    event.send.assert_not_awaited()

    async def test_emoji_normal_calls_llm_and_retains_image(self):
        self.plugin.config.update({'private_chat': {'emoji_policy': 'normal'}})
        emoji = Image(sub_type=1)
        event, _, _, _, bot_api = self._make_event('', components=[emoji])
        req, = [item async for item in self.plugin.private_message(event)]
        self.assertEqual(req.image_urls, [emoji.url])
        event.send.assert_not_awaited()
        bot_api.call_action.assert_not_awaited()

    async def test_private_gap_uses_persisted_latest_bot_activity_and_restores_late(self):
        event, extras, _, _, _ = self._make_event('早上好')
        session = event.unified_msg_origin
        now = datetime(2026, 12, 2, 7, 45).timestamp()
        event.message_obj.timestamp = now
        store = self.plugin.proactive.store
        store.mark_human_activity(session, now=now - 7200, is_private=True, user_id='u1')
        store.mark_bot_activity(session, now=now - 2400)
        self.plugin.proactive.store = ProactiveStore(self.directory.name)
        with patch.object(self.main.time, 'time', return_value=now):
            generator = self.plugin.private_message(event)
            req = await anext(generator)
            self.assertEqual(req.prompt, '早上好')
            parts = [SimpleNamespace(text='<RAG-Faiss-Memory>相关</RAG-Faiss-Memory>', _no_save=True),
                     SimpleNamespace(text='其他插件内容')]
            req.extra_user_content_parts = parts
            await self.plugin.restore_request(event, req)
            self.assertIs(req.extra_user_content_parts, parts)
            self.assertIn('07:45', req.prompt)
            self.assertIn('距上次私聊约 40 分钟', req.system_prompt)
            self.assertIn('[深夜作息：', req.system_prompt)
            self.assertEqual(extras[self.main.PRIVATE_RUN].raw_text, '早上好')
            await self.plugin.response_complete(event, SimpleNamespace(role='assistant', completion_text='早啊'))
            with self.assertRaises(StopAsyncIteration):
                await anext(generator)
        self.assertEqual(ProactiveStore(self.directory.name).session_state(session)['last_bot_ts'], now)
        snapshot = self.plugin.private_snapshot()
        self.assertEqual(snapshot['sessions'][session]['last_bot_ts'], now)
        self.assertEqual(snapshot['traces'][0]['outcome'], 'replied')
        self.assertTrue(snapshot['traces'][0]['quiet'])

    async def test_segment_fix_preserves_full_reply_meme_tag_and_non_text_history(self):
        self.plugin.config.update({'private_chat': {'style_enabled': False}, 'segment': {
            'enabled': True, 'delay_type': 'fixed', 'fixed_delay': 0.0,
        }})
        event, extras, _, _, _ = self._make_event('跟我聊聊')
        generator = self.plugin.private_message(event)
        await anext(generator)
        full = '刚补完一集番&&笑&&\n\n结尾有点意外'
        attachment = Image()
        result = SimpleNamespace(chain=[Plain(full), attachment], is_llm_result=lambda: True)
        event.get_result = lambda: result
        await self.plugin.response_complete(event, SimpleNamespace(role='assistant', completion_text=full))
        await self.plugin.decorate(event)
        await self.plugin.segment_reply(event)
        prun = extras[self.main.PRIVATE_RUN]
        self.assertTrue(prun.segmented)
        self.assertFalse(prun.decorated)
        self.assertEqual(event.send.await_args.args[0][0].text, '刚补完一集番&&笑&&')
        self.assertEqual(result.chain, [Plain('结尾有点意外'), attachment])
        await self.plugin.after_sent(event)  # Native persistence may not have run yet.
        self.conv_manager.update_conversation.assert_not_awaited()
        image_part = {'type': 'image_url', 'image_url': {'url': attachment.url}}
        self.conv.history = json.dumps([
            {'role': 'user', 'content': '跟我聊聊'},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': result.chain[0].text}, image_part]},
        ])
        await self.plugin.after_sent(event)
        self.assertTrue(prun.committed_segment_fix)
        expected = [{'role': 'user', 'content': '跟我聊聊'},
                    {'role': 'assistant', 'content': [{'type': 'text', 'text': full}, image_part]}]
        self.assertEqual(json.loads(self.conv.history), expected)
        self.conv_manager.update_conversation.assert_awaited_once_with(event.unified_msg_origin, conversation_id='p1', history=expected)
        with self.assertRaises(StopAsyncIteration):
            await anext(generator)
        self.assertEqual(self.conv_manager.update_conversation.await_count, 1)

    async def test_pause_cancels_queued_batch_and_reset_clears_runtime_state(self):
        event, _, called_llm, _, _ = self._make_event('等下')
        session = event.unified_msg_origin
        self.plugin.config.update({'private_chat': {'aggregate_wait': 10.0}})

        async def drain(item):
            return [req async for req in self.plugin.private_message(item)]

        queued = asyncio.create_task(drain(event))
        await asyncio.sleep(0)
        self.plugin.private_action(session, 'pause')
        self.assertEqual(await asyncio.wait_for(queued, 1), [])
        self.assertTrue(called_llm['val'])
        self.assertEqual(self.plugin.private_snapshot()['traces'][0]['outcome'], 'paused')
        paused_event, _, blocked, _, _ = self._make_event('再发一句')
        self.assertEqual(await drain(paused_event), [])
        self.assertTrue(blocked['val'])
        self.plugin.private_action(session, 'resume')
        self.plugin.config.update({'private_chat': {'aggregate_wait': 0.0}})
        req, = await drain(self._make_event('继续聊')[0])
        self.assertEqual(req.prompt, '继续聊')
        runtime = self.plugin._private_runtimes[session]
        runtime.emotion, runtime.emotion_updated, runtime.last_react_ts = '开心', 1, 2
        self.plugin.private_action(session, 'pause')
        self.plugin.private_action(session, 'reset')
        self.assertEqual((runtime.paused, runtime.emotion, runtime.emotion_updated, runtime.last_react_ts), (False, '平静', 0, 0))

    async def test_private_poke_triggers_immediately_and_reverses(self):
        self.plugin.config.update({'private_chat': {'poke_reverse_probability': 1.0, 'aggregate_wait': 10.0}})
        e_poke, extras, _, reqs, bot_api = self._make_event(
            '', user_id='12345', nickname='好友', platform='aiocqhttp', bot_id='99999',
            components=[Poke(target_id='99999')],
            raw_message={'post_type': 'notice', 'sub_type': 'poke', 'user_id': 12345, 'target_id': 99999, 'self_id': 99999},
        )
        async for _ in self.plugin.private_message(e_poke):
            pass
        self.assertEqual(len(reqs), 1)
        self.assertIn('戳了你', extras[self.main.PRIVATE_RUN].prompt)
        bot_api.call_action.assert_awaited_once_with('send_poke', user_id=12345)

    async def test_in_flight_serialization_coalesces_followup_messages(self):
        e1, _, _, reqs1, _ = self._make_event('第一句')
        e2, _, _, reqs2, _ = self._make_event('第二句')
        e3, _, _, reqs3, _ = self._make_event('第三句')

        gen1 = self.plugin.private_message(e1)
        first_req = await anext(gen1)
        self.assertEqual(first_req.prompt, '第一句')

        # While reply 1 is in flight, e2 and e3 arrive and wait
        async def drain(ev):
            out = []
            async for item in self.plugin.private_message(ev):
                out.append(item)
            return out

        t2 = asyncio.create_task(drain(e2))
        await asyncio.sleep(0.01)
        t3 = asyncio.create_task(drain(e3))
        await asyncio.sleep(0.01)
        self.assertFalse(t2.done() or t3.done())

        # Finish reply 1 -> e2 and e3 wake up and merge into a SINGLE follow-up LLM request!
        with self.assertRaises(StopAsyncIteration):
            await anext(gen1)
        res2, res3 = await asyncio.gather(t2, t3)
        total = [*res2, *res3]
        self.assertEqual(len(total), 1)
        self.assertEqual(total[0].prompt, '第二句\n第三句')

    async def test_private_decorate_applies_typos_without_dedupe(self):
        self.plugin.config.update({
            'style': {'typo_enabled': True, 'typo_rate': 1.0, 'typo_min_length': 1, 'typo_min_chinese_chars': 1,
                      'typo_max_count': 2, 'typo_homophones': '{"的":["得"]}', 'typing_enabled': False},
        })
        prun = self.main.PrivateRun('s1', 'u1', self.plugin.config.data, 'prompt', '平静', '', completed=True)
        chain = [Plain('好的')]
        result = SimpleNamespace(chain=chain, is_llm_result=lambda: True)
        event = SimpleNamespace(
            get_result=lambda: result,
            get_extra=lambda k, d=None: prun if k == self.main.PRIVATE_RUN else d,
        )
        await self.plugin.decorate(event)
        self.assertTrue(prun.decorated)
        self.assertEqual(prun.full_reply, '好得')
        self.assertEqual(result.chain[0].text, '好得')


if __name__ == '__main__':
    unittest.main()
