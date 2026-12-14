import base64
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot_plugin_hsi_group_chat.core.config import Config, DEFAULTS
from astrbot_plugin_hsi_group_chat.core.voice_engine import VoiceEngine, _is_loopback_url, clean_voice_text
from tests.test_concurrency_and_api import Image, Plain, PluginTestCase


class _SeqRng:
    def __init__(self, values):
        self._values = list(values)

    def random(self):
        return self._values.pop(0) if self._values else 0.5


def _voice_cfg(**overrides):
    cfg = dict(DEFAULTS['voice'])
    cfg.update(enabled=True, **overrides)
    return cfg


class VoiceConfigTests(unittest.TestCase):
    def test_voice_defaults_and_strict_validation(self):
        cfg = Config({})
        self.assertFalse(cfg.data['voice']['enabled'])
        self.assertEqual(cfg.data['voice']['mode'], 'random_window')
        self.assertEqual(cfg.data['voice']['api_base_url'], 'http://127.0.0.1:8000/v1')
        self.assertEqual(cfg.data['voice']['model'], 'tts-1')
        self.assertEqual(cfg.data['voice']['voice'], 'alloy')
        self.assertEqual(cfg.data['voice']['exclude_platforms'], [])
        self.assertEqual(cfg.data['voice']['max_chars'], 150)
        self.assertEqual(cfg.data['voice']['reply_to_voice_boost'], 2.0)
        self.assertTrue(_is_loopback_url('http://127.0.0.1:8000/v1'))
        self.assertTrue(_is_loopback_url('http://localhost:8000/v1'))
        self.assertFalse(_is_loopback_url('https://api.openai.com/v1'))

        with self.assertRaises(ValueError):
            cfg.update({'voice': {'speed': 1.5}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'speed': 0.5}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'reply_to_voice_boost': 0.5}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'reply_to_voice_boost': 6.0}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'timeout_sec': 0.0}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'window_trigger_probability': 1.2}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'window_duration_min_minutes': 20, 'window_duration_max_minutes': 10}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'cooldown_min_minutes': 90, 'cooldown_max_minutes': 30}})
        with self.assertRaises(ValueError):
            cfg.update({'voice': {'min_chars': 50, 'max_chars': 20}})

        clamped = Config({'voice': {
            'window_duration_min_minutes': 25,
            'window_duration_max_minutes': 10,
            'cooldown_min_minutes': 60,
            'cooldown_max_minutes': 10,
            'min_chars': 30,
            'max_chars': 10,
        }}).data['voice']
        self.assertEqual(clamped['window_duration_max_minutes'], 25)
        self.assertEqual(clamped['cooldown_max_minutes'], 60)
        self.assertEqual(clamped['max_chars'], 30)


class VoiceEngineUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = VoiceEngine(self.tmp.name)

    def test_text_eligibility_and_cleaning(self):
        cfg = _voice_cfg(min_chars=4, max_chars=40, skip_structured_list=True, strip_stage_directions=True)

        self.assertEqual(self.engine.is_eligible_text('嗯', cfg), (False, 'too_short'))
        self.assertEqual(self.engine.is_eligible_text('...！？', cfg), (False, 'empty_or_punctuation'))
        self.assertEqual(self.engine.is_eligible_text('（叹气）', cfg), (False, 'empty_or_punctuation'))
        self.assertEqual(self.engine.is_eligible_text('&&laugh&& [At:12345] 嗯', cfg), (False, 'too_short'))
        self.assertEqual(self.engine.is_eligible_text('这是一段很长很长的话' * 6, cfg), (False, 'too_long'))
        self.assertEqual(self.engine.is_eligible_text('看代码：\n```python\nprint(1)\n```', cfg), (False, 'code_block'))
        self.assertEqual(self.engine.is_eligible_text('1. 第一点\n2. 第二点\n3. 第三点', cfg), (False, 'structured_list'))
        self.assertEqual(
            self.engine.is_eligible_text('点这里 https://example.com/very/long/path/with/query?foo=bar&baz=123', cfg),
            (False, 'long_url'),
        )

        self.assertEqual(self.engine.is_eligible_text('&&happy&& 刚才去买奶茶啦，你喝不喝', cfg), (True, 'ok'))
        self.assertEqual(clean_voice_text('&&happy&& [At:1001] 刚才去买奶茶啦'), '刚才去买奶茶啦')
        self.assertEqual(clean_voice_text('看看 [这个视频](https://b23.tv/abc) **太好笑了**'), '看看 这个视频 太好笑了')

    def test_state_persists_across_reload(self):
        cfg = _voice_cfg(mode='always', scope='private_only')
        t0 = datetime(2026, 12, 13, 15, 0, 0).timestamp()
        self.engine.activate_window('s_persist', minutes=15, now=t0, manual=True)
        self.assertTrue(self.engine.decide('s_persist', '持久化测试语音', True, 'qq_official', cfg, now=t0 + 10).use_voice)

        reloaded = VoiceEngine(self.tmp.name)
        self.assertEqual(reloaded.daily_count, 1)
        self.assertIn('s_persist', reloaded.windows)
        self.assertTrue(reloaded.windows['s_persist'].manual)
        self.assertGreater(reloaded.windows['s_persist'].active_until, t0 + 10)

    def test_evaluate_probability_and_records_persistence(self):
        cfg = _voice_cfg(
            mode='random_window', scope='private_only', window_scope='per_session',
            window_trigger_probability=0.25, in_window_probability=0.85,
            daily_limit=10,
        )
        t_day = datetime(2026, 12, 13, 14, 0, 0).timestamp()

        p_idle = self.engine.evaluate_probability('s1', True, 'qq_official', cfg, now=t_day, service_online=True)
        self.assertEqual(p_idle['probability'], 0.25)
        self.assertEqual(p_idle['phase'], 'idle')
        self.assertEqual(p_idle['reason'], 'ready_to_trigger')
        self.assertTrue(p_idle['model_trigger_ready'])

        p_offline = self.engine.evaluate_probability('s1', True, 'qq_official', cfg, now=t_day, service_online=False)
        self.assertEqual(p_offline['probability'], 0.0)
        self.assertEqual(p_offline['blocked'], 'service_offline')
        self.assertFalse(p_offline['model_trigger_ready'])

        p_group = self.engine.evaluate_probability('g1', False, 'qq_official', cfg, now=t_day, service_online=True)
        self.assertEqual(p_group['probability'], 0.0)
        self.assertEqual(p_group['blocked'], 'scope_excluded')

        self.engine.activate_window('global', minutes=10, now=t_day, manual=True)
        p_global = self.engine.evaluate_probability('s1', True, 'qq_official', cfg, now=t_day + 30, service_online=True)
        self.assertEqual(p_global['probability'], 1.0)
        self.assertTrue(p_global['override_by_global'])
        self.assertEqual(p_global['phase'], 'active')

        self.engine.temp_dir.mkdir(parents=True, exist_ok=True)
        clip = self.engine.temp_dir / 'voice_12345_test.mp3'
        clip.write_bytes(b'ID3-replay')
        self.engine.record_event(
            's1', target_name='Alice', is_private=True, source='reply', status='sent',
            reason='manual_window', text='测试语音记录', elapsed_ms=420.5, size_bytes=81920,
            audio_file=clip.name, now=t_day + 40,
        )
        reloaded = VoiceEngine(self.tmp.name)
        snap = reloaded.status_snapshot(cfg, now=t_day + 45)
        self.assertEqual(len(snap['records']), 1)
        self.assertEqual(snap['records'][0]['text_preview'], '测试语音记录')
        self.assertEqual(snap['records'][0]['status'], 'sent')
        self.assertTrue(snap['records'][0]['audio_available'])

        # Cleanup preserves clips referenced by recent 30 records while deleting expired unreferenced orphans
        orphan = reloaded.temp_dir / 'voice_000_orphan.mp3'
        orphan.write_bytes(b'old-orphan')
        reloaded.cleanup_expired_files(now=clip.stat().st_mtime + 99999)
        self.assertTrue(clip.is_file())
        self.assertFalse(orphan.is_file())

        # Pure misses should not trigger unnecessary disk writes
        reloaded.deactivate_window('global', now=t_day + 48)
        with patch.object(reloaded, '_save_state') as save_mock:
            d_miss = reloaded.decide(
                's_fresh_miss', '不会命中也不会写盘', True, 'qq_official',
                _voice_cfg(mode='per_reply_prob', per_reply_probability=0.0, scope='private_only'),
                now=t_day + 50, rng=_SeqRng([0.9]),
            )
            self.assertFalse(d_miss.use_voice)
            save_mock.assert_not_called()

    def test_random_window_full_lifecycle(self):
        cfg = _voice_cfg(
            mode='random_window',
            scope='private_only',
            window_trigger_probability=0.3,
            window_duration_min_minutes=10,
            window_duration_max_minutes=10,
            cooldown_min_minutes=60,
            cooldown_max_minutes=60,
            in_window_probability=0.8,
        )
        t0 = datetime(2026, 12, 13, 14, 0, 0).timestamp()

        # 1. Trigger miss
        d1 = self.engine.decide('s1', '今天天气还不错呀', True, 'qq_official', cfg, now=t0, rng=_SeqRng([0.9]))
        self.assertFalse(d1.use_voice)
        self.assertEqual(d1.reason, 'window_trigger_miss')

        # 2. Trigger hit -> opens 10-minute window
        d2 = self.engine.decide('s1', '刚忙完准备摸鱼啦', True, 'qq_official', cfg, now=t0 + 60, rng=_SeqRng([0.1]))
        self.assertTrue(d2.use_voice)
        self.assertEqual(d2.reason, 'window_triggered')
        self.assertAlmostEqual(d2.window_state.active_until, t0 + 60 + 600)

        # 3. Inside window: hit then miss
        d3 = self.engine.decide('s1', '你晚饭想吃什么呀', True, 'qq_official', cfg, now=t0 + 300, rng=_SeqRng([0.2]))
        self.assertTrue(d3.use_voice)
        self.assertEqual(d3.reason, 'in_window_hit')

        d4 = self.engine.decide('s1', '我刚刷到个好笑的', True, 'qq_official', cfg, now=t0 + 360, rng=_SeqRng([0.95]))
        self.assertFalse(d4.use_voice)
        self.assertEqual(d4.reason, 'in_window_miss')

        # 4. Window expired -> enters 60-minute cooldown
        d5 = self.engine.decide('s1', '哎呀刚才切出去了一下', True, 'qq_official', cfg, now=t0 + 700, rng=_SeqRng([0.0]))
        self.assertFalse(d5.use_voice)
        self.assertEqual(d5.reason, 'window_expired_cooldown')

        # 5. Still in cooldown
        d6 = self.engine.decide('s1', '现在还在冷却里吧', True, 'qq_official', cfg, now=t0 + 1800, rng=_SeqRng([0.0]))
        self.assertFalse(d6.use_voice)
        self.assertEqual(d6.reason, 'cooldown')

        # 6. After cooldown ends -> can trigger again
        d7 = self.engine.decide('s1', '冷却结束又能发语音了', True, 'qq_official', cfg, now=t0 + 660 + 3605, rng=_SeqRng([0.1]))
        self.assertTrue(d7.use_voice)
        self.assertEqual(d7.reason, 'window_triggered')

    def test_daily_limit_scope_platform_reply_boost_and_manual_window(self):
        cfg = _voice_cfg(
            mode='per_reply_prob', per_reply_probability=1.0, scope='all', daily_limit=2,
            exclude_platforms=['custom_client'],
        )
        t_late = datetime(2026, 12, 13, 23, 0, 0).timestamp()
        t_noon = datetime(2026, 12, 13, 12, 0, 0).timestamp()
        t_after_midnight = datetime(2026, 12, 14, 1, 0, 0).timestamp()

        self.assertEqual(
            self.engine.decide('s1', '排除平台自动跳过', True, 'custom_client', cfg, now=t_late).reason,
            'platform_excluded',
        )
        self.assertTrue(self.engine.decide('s1', '第一条深夜语音', True, 'qq_official', cfg, now=t_late).use_voice)
        self.assertTrue(self.engine.decide('s1', '第二条深夜语音', True, 'qq_official', cfg, now=t_late + 10).use_voice)
        self.assertEqual(
            self.engine.decide('s1', '第三条超上限了', True, 'qq_official', cfg, now=t_late + 20).reason,
            'daily_limit_reached',
        )

        # Highest priority 1: 'always' mode bypasses daily_limit_reached
        always_cfg = _voice_cfg(mode='always', scope='private_only', daily_limit=2)
        d_always = self.engine.decide('s1', '常驻语音突破上限', True, 'qq_official', always_cfg, now=t_noon)
        self.assertTrue(d_always.use_voice)
        self.assertEqual(d_always.reason, 'always')
        p_always = self.engine.evaluate_probability('s1', True, 'qq_official', always_cfg, now=t_noon, service_online=True)
        self.assertEqual(p_always['probability'], 1.0)
        self.assertTrue(p_always['priority_override'])

        # Highest priority 2: manual window bypasses daily_limit and mode=='off'
        off_cfg = _voice_cfg(mode='off', scope='private_only', daily_limit=2)
        self.assertFalse(self.engine.decide('s2', '关闭自动触发', True, 'qq_official', off_cfg, now=t_noon).use_voice)
        self.engine.activate_window('s2', minutes=15, now=t_noon, manual=True)
        d_manual = self.engine.decide('s2', '手动开窗突破上限', True, 'qq_official', off_cfg, now=t_noon + 60)
        self.assertTrue(d_manual.use_voice)
        self.assertEqual(d_manual.reason, 'manual_window')
        self.engine.deactivate_window('s2', now=t_noon + 120)
        self.assertFalse(self.engine.decide('s2', '手动关窗后停发', True, 'qq_official', off_cfg, now=t_noon + 130).use_voice)

        # Next day resets daily limit for automatic modes
        self.assertTrue(self.engine.decide('s1', '跨天后重新计数', True, 'qq_official', cfg, now=t_after_midnight).use_voice)

        # Reply-to-voice boost doubles trigger chance when user sent voice
        boost_cfg = _voice_cfg(
            mode='random_window', scope='private_only', window_trigger_probability=0.25,
            reply_to_voice_boost=2.5, daily_limit=20,
        )
        # roll 0.50 misses 0.25 without user voice, but hits 0.25 * 2.5 = 0.625 with user_sent_voice=True
        d_no_boost = self.engine.decide('s_boost', '文字消息未命中', True, 'qq_official', boost_cfg,
                                        now=t_after_midnight + 10, rng=_SeqRng([0.50]), user_sent_voice=False)
        self.assertFalse(d_no_boost.use_voice)
        d_boosted = self.engine.decide('s_boost', '你发语音我也顺手回语音', True, 'qq_official', boost_cfg,
                                       now=t_after_midnight + 20, rng=_SeqRng([0.50]), user_sent_voice=True)
        self.assertTrue(d_boosted.use_voice)
        self.assertEqual(d_boosted.reason, 'reply_to_voice_triggered')

        # Manual 'global' window must also override per_session window_scope + daily limit
        per_session_cfg = _voice_cfg(
            mode='random_window', window_scope='per_session', window_trigger_probability=0.0,
            scope='private_only', daily_limit=1,
        )
        self.engine.activate_window('global', minutes=15, now=t_noon, manual=True)
        d_global = self.engine.decide('s_any_private', '全局手动开窗应覆盖单会话作用域', True, 'qq_official', per_session_cfg, now=t_noon + 30)
        self.assertTrue(d_global.use_voice)
        self.assertEqual(d_global.reason, 'manual_window')
        self.assertEqual(self.engine.windows['global'].window_replies, 1)


class VoicePipelineAndApiTests(PluginTestCase):
    def _make_event(self, chain, *, is_private=True, platform='qq_official', session='qq:FriendMessage:u1'):
        result = SimpleNamespace(chain=list(chain), is_llm_result=lambda: True)
        sent = []

        async def send(msg_chain):
            sent.append(msg_chain)

        return SimpleNamespace(
            unified_msg_origin=session,
            get_platform_name=lambda: platform,
            is_private_chat=lambda: is_private,
            is_stopped=lambda: False,
            get_result=lambda: result,
            get_extra=lambda _key, default=None: default,
            send=send,
            _sent=sent,
        )

    async def test_segment_reply_converts_to_voice_and_skips_segmentation(self):
        self.plugin.config.update({
            'voice': {'enabled': True, 'mode': 'always', 'scope': 'private_only', 'also_send_text': False},
            'segment': {'enabled': True, 'scope': 'all', 'min_length': 5, 'max_length': 10},
        })
        fake_audio = self.path / 'voice_test.mp3'
        fake_audio.write_bytes(b'ID3-fake-mp3')

        # 1. Pure text -> replaced in-place with single Record, no segmentation
        event_plain = self._make_event([Plain('第一句话好长啊，第二句话也很长啊。')])
        with patch.object(self.plugin.voice, 'synthesize', AsyncMock(return_value=fake_audio)):
            await self.plugin.segment_reply(event_plain)
        self.assertEqual([type(part).__name__ for part in event_plain.get_result().chain], ['Record'])
        self.assertEqual(event_plain._sent, [])

        # 2. Text + meme Image -> Record sent separately so QQ/OneBot never rejects mixed [Record, Image]
        meme_img = Image(summary='meme')
        event_mixed = self._make_event([Plain('第一句话好长啊，第二句话也很长啊。'), meme_img])
        with patch.object(self.plugin.voice, 'synthesize', AsyncMock(return_value=fake_audio)):
            await self.plugin.segment_reply(event_mixed)
        self.assertEqual(len(event_mixed._sent), 1)
        self.assertEqual([type(part).__name__ for part in event_mixed._sent[0]], ['Record'])
        self.assertEqual([type(part).__name__ for part in event_mixed.get_result().chain], ['Image'])

        # 3. Existing Record in chain -> skip double synthesis
        existing_record = type('Record', (), {'file': str(fake_audio)})()
        event_dup = self._make_event([Plain('已经有语音了别重复合成'), existing_record])
        synth_mock = AsyncMock(return_value=fake_audio)
        with patch.object(self.plugin.voice, 'synthesize', synth_mock):
            await self.plugin.segment_reply(event_dup)
        synth_mock.assert_not_awaited()

    async def test_private_voice_repairs_empty_assistant_history(self):
        session = 'qq:FriendMessage:u1'
        conversation = SimpleNamespace(
            cid='c_voice',
            history=[{'role': 'user', 'content': '在干嘛'}, {'role': 'assistant', 'content': ''}],
        )

        async def get_conversation(_s, _cid):
            return conversation

        async def update_conversation(_s, *, conversation_id, history):
            conversation.history = history

        self.plugin.store.manager = SimpleNamespace(
            get_conversation=AsyncMock(side_effect=get_conversation),
            update_conversation=AsyncMock(side_effect=update_conversation),
        )
        prun = self.main.PrivateRun(
            session=session, user_id='u1', config=self.plugin.config.data, prompt='',
            emotion='平静', note='', completed=True, voice_sent=True,
            full_reply='刚忙完呢，准备去喝杯奶茶', conversation=conversation,
            previous_assistant=(),
        )
        event = SimpleNamespace(get_result=lambda: SimpleNamespace(get_plain_text=lambda: ''))
        await self.plugin._fix_private_segment_history(event, prun)
        self.assertTrue(prun.committed_segment_fix)
        self.assertEqual(conversation.history[-1]['content'], '刚忙完呢，准备去喝杯奶茶')

    async def test_segment_reply_falls_back_silently_when_tts_fails(self):
        self.plugin.config.update({
            'voice': {'enabled': True, 'mode': 'always', 'scope': 'private_only'},
            'segment': {'enabled': True, 'scope': 'all', 'min_length': 4, 'max_length': 12},
        })
        event = self._make_event([Plain('第一句要分段发出去。第二句也要分段发出去。')])

        with (
            patch.object(self.plugin.voice, 'synthesize', AsyncMock(side_effect=TimeoutError('tts down'))),
            patch.object(self.main, 'calculate_delay', return_value=0.0),
        ):
            await self.plugin.segment_reply(event)

        # Daily count rolled back on failure, and original segmented text delivery ran.
        self.assertEqual(self.plugin.voice.daily_count, 0)
        self.assertGreaterEqual(len(event._sent), 1)
        self.assertTrue(any(type(part).__name__ == 'Plain' for part in event.get_result().chain))

    async def test_voice_api_endpoints(self):
        fake_health = {'online': True, 'url': 'http://127.0.0.1:8000/health',
                       'status': 'ok', 'configured_model': 'tts-1', 'latency_ms': 12.3}
        with patch.object(self.plugin.voice, 'check_health', AsyncMock(return_value=fake_health)):
            status = await self.call('GET', 'voice/status')
            self.assertTrue(status['health']['online'])
            self.assertEqual(status['health']['configured_model'], 'tts-1')
            self.assertIn('probabilities', status)
            self.assertIn('records', status)

            opened = await self.call('POST', 'voice/window', {'action': 'activate', 'session_key': 'global', 'minutes': 15})
            self.assertEqual(opened['action'], 'activate')
            self.assertEqual(opened['status']['windows'][0]['phase'], 'active')

            closed = await self.call('POST', 'voice/window', {'action': 'deactivate', 'session_key': 'global'})
            self.assertEqual(closed['action'], 'deactivate')
            self.assertEqual(closed['status']['windows'][0]['phase'], 'idle')

        with patch.object(self.plugin.voice, 'synthesize_bytes', AsyncMock(return_value=(b'abc123', 'audio/mpeg', 88.5))):
            tested = await self.call('POST', 'voice/test', {'text': '测试语音合成'})
            self.assertTrue(tested['ok'])
            self.assertEqual(base64.b64decode(tested['audio_base64']), b'abc123')
            self.assertEqual(tested['elapsed_ms'], 88.5)

        with patch.object(self.plugin.voice, 'synthesize_bytes', AsyncMock(side_effect=RuntimeError('offline'))):
            failed = await self.call('POST', 'voice/test', {'text': '测试失败降级'})
            self.assertFalse(failed['ok'])
            self.assertIn('offline', failed['error'])

        # Audio replay endpoint: serves valid temp clip, rejects path traversal and missing file
        self.plugin.voice.temp_dir.mkdir(parents=True, exist_ok=True)
        clip = self.plugin.voice.temp_dir / 'voice_999_replay.mp3'
        clip.write_bytes(b'ID3-clip-data')
        replayed = await self.call('GET', 'voice/audio', query={'file': clip.name})
        self.assertTrue(replayed['ok'])
        self.assertEqual(base64.b64decode(replayed['audio_base64']), b'ID3-clip-data')
        await self.call('GET', 'voice/audio', query={'file': '../secret.mp3'}, status=400)
        await self.call('GET', 'voice/audio', query={'file': 'voice_missing_123.mp3'}, status=404)

    async def test_restore_request_injects_voice_cue_once_and_preserves_meme_block(self):
        from astrbot_plugin_hsi_group_chat.core.voice_engine import VOICE_MODE_CUE

        self.plugin.config.update({
            'voice': {'enabled': True, 'mode': 'always', 'scope': 'all'},
        })
        extras = {}
        prun = self.main.PrivateRun(
            session='qq:FriendMessage:u1', user_id='u1', config=self.plugin.config.data,
            prompt='你好呀', emotion='平静', note='好友',
        )
        extras[self.main.PRIVATE_RUN] = prun
        event = SimpleNamespace(
            unified_msg_origin='qq:FriendMessage:u1',
            get_platform_name=lambda: 'qq_official',
            is_private_chat=lambda: True,
            get_extra=lambda key, default=None: extras.get(key, default),
            set_extra=lambda key, value: extras.__setitem__(key, value),
        )
        meme_block = '<!-- meme_manager:start -->\n可用表情\n<!-- meme_manager:end -->'
        req = SimpleNamespace(
            prompt='',
            system_prompt=f'你是测试助手\n\n{meme_block}',
            extra_user_content_parts=[],
        )

        # First on_llm_request injects VOICE_MODE_CUE after persona + meme_manager block
        with patch.object(self.plugin.voice, 'is_service_available', AsyncMock(return_value=True)):
            await self.plugin.restore_request(event, req)
            self.assertIn(meme_block, req.system_prompt)
            self.assertIn(VOICE_MODE_CUE, req.system_prompt)
            self.assertGreater(req.system_prompt.index(VOICE_MODE_CUE), req.system_prompt.index(meme_block))
            self.assertEqual(req.system_prompt.count(VOICE_MODE_CUE), 1)
            self.assertEqual(self.plugin.voice.daily_count, 0)

            # Second on_llm_request (e.g. after a tool call) must reuse decision and not duplicate cue
            await self.plugin.restore_request(event, req)
            self.assertEqual(req.system_prompt.count(VOICE_MODE_CUE), 1)

        # segment_reply reuses pre_decision and increments daily_count exactly once
        fake_audio = self.path / 'voice_pre.mp3'
        fake_audio.write_bytes(b'ID3-pre')
        result = SimpleNamespace(chain=[Plain('刚忙完准备去喝奶茶啦')], is_llm_result=lambda: True)
        event.is_stopped = lambda: False
        event.get_result = lambda: result
        with patch.object(self.plugin.voice, 'synthesize', AsyncMock(return_value=fake_audio)):
            await self.plugin.segment_reply(event)
        self.assertEqual([type(part).__name__ for part in result.chain], ['Record'])
        self.assertEqual(self.plugin.voice.daily_count, 1)

    async def test_offline_hides_cue_and_model_voice_tag_strips_stage_directions(self):
        from astrbot_plugin_hsi_group_chat.core.voice_engine import VOICE_MODE_CUE, VOICE_MODEL_TRIGGER_CUE, extract_voice_tag

        self.assertEqual(extract_voice_tag('[VOICE] 晚安啦'), (True, '晚安啦'))
        self.assertEqual(extract_voice_tag('【voice】：早点睡'), (True, '早点睡'))
        self.assertEqual(extract_voice_tag('普通文字'), (False, '普通文字'))

        # 1. Service offline -> no cue injected at all
        self.plugin.config.update({
            'voice': {'enabled': True, 'mode': 'always', 'scope': 'all'},
        })
        extras1 = {}
        event1 = SimpleNamespace(
            unified_msg_origin='qq:FriendMessage:u1', get_platform_name=lambda: 'qq_official',
            is_private_chat=lambda: True, is_stopped=lambda: False,
            get_extra=lambda k, d=None: extras1.get(k, d), set_extra=lambda k, v: extras1.__setitem__(k, v),
        )
        req1 = SimpleNamespace(prompt='hi', system_prompt='你是测试助手')
        with patch.object(self.plugin.voice, 'is_service_available', AsyncMock(return_value=False)):
            await self.plugin.restore_request(event1, req1)
        self.assertNotIn(VOICE_MODE_CUE, req1.system_prompt)
        self.assertNotIn(VOICE_MODEL_TRIGGER_CUE, req1.system_prompt)

        # 2. Online + random_window miss + allow_model_trigger=True -> injects skill cue, [VOICE] triggers voice
        self.plugin.config.update({
            'voice': {'enabled': True, 'mode': 'random_window', 'window_trigger_probability': 0.0,
                      'scope': 'all', 'allow_model_trigger': True, 'model_trigger_cooldown_minutes': 5,
                      'strip_stage_directions': True},
        })
        extras2 = {}
        event2 = SimpleNamespace(
            unified_msg_origin='qq:FriendMessage:u1', get_platform_name=lambda: 'qq_official',
            is_private_chat=lambda: True, is_stopped=lambda: False,
            get_extra=lambda k, d=None: extras2.get(k, d), set_extra=lambda k, v: extras2.__setitem__(k, v),
        )
        req2 = SimpleNamespace(prompt='想听你说话', system_prompt='你是测试助手')
        with patch.object(self.plugin.voice, 'is_service_available', AsyncMock(return_value=True)):
            await self.plugin.restore_request(event2, req2)
        self.assertIn(VOICE_MODEL_TRIGGER_CUE, req2.system_prompt)
        self.assertNotIn(VOICE_MODE_CUE, req2.system_prompt)

        fake_audio = self.path / 'voice_tag.mp3'
        fake_audio.write_bytes(b'ID3-tag')
        res2 = SimpleNamespace(chain=[Plain('[VOICE] （轻笑）这么晚还不睡呀')], is_llm_result=lambda: True)
        event2.get_result = lambda: res2
        with patch.object(self.plugin.voice, 'synthesize', AsyncMock(return_value=fake_audio)) as synth_mock:
            await self.plugin.segment_reply(event2)
        synth_mock.assert_awaited_once()
        self.assertEqual(synth_mock.call_args[0][0], '这么晚还不睡呀')
        self.assertEqual([type(part).__name__ for part in res2.chain], ['Record'])
        self.assertEqual(self.plugin.voice.records[-1]['reason'], 'model_trigger')

    async def test_decorate_skips_typo_and_typing_delay_for_voice_turns(self):
        from astrbot_plugin_hsi_group_chat.core.voice_engine import VoiceDecision

        self.plugin.config.update({
            'voice': {'enabled': True, 'mode': 'always', 'scope': 'all'},
            'style': {'typo_enabled': True, 'typo_rate': 1.0, 'typing_enabled': True},
        })
        extras = {
            self.main.VOICE_DECISION: VoiceDecision(False, 'window_trigger_miss', window_key='s1', allow_model_tag=True),
        }
        prun = self.main.PrivateRun(
            session='qq:FriendMessage:u1', user_id='u1', config=self.plugin.config.data,
            prompt='hi', emotion='平静', note='', completed=True,
        )
        extras[self.main.PRIVATE_RUN] = prun
        result = SimpleNamespace(chain=[Plain('[VOICE] 晚安早点睡啦')], is_llm_result=lambda: True)
        event = SimpleNamespace(
            get_result=lambda: result,
            get_extra=lambda k, d=None: extras.get(k, d),
            set_extra=lambda k, v: extras.__setitem__(k, v),
        )
        with patch.object(self.plugin.post, 'decorate', AsyncMock(return_value=('晚安早点睡啦', False))) as dec_mock:
            await self.plugin.decorate(event)
        dec_mock.assert_awaited_once()
        passed_style_cfg = dec_mock.call_args[0][1]
        self.assertFalse(passed_style_cfg['typo_enabled'])
        self.assertTrue(dec_mock.call_args.kwargs['skip_typing_delay'])
        self.assertTrue(extras.get(self.main.VOICE_TAG_SEEN))
        self.assertEqual(result.chain[0].text, '晚安早点睡啦')

    async def test_openai_tts_payload_loopback_proxy_bypass_and_health_models_fallback(self):
        import sys
        from types import ModuleType

        created_sessions = []
        posted = []
        get_calls = []

        class FakeResp:
            def __init__(self, status=200, body=b'ID3-audio', json_data=None, text_data=''):
                self.status = status
                self.reason = 'OK' if status < 400 else 'Not Found'
                self._body = body
                self._json = json_data
                self._text = text_data

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def read(self):
                return self._body

            async def text(self):
                return self._text

            async def json(self, content_type=None):
                return self._json

        class FakeClientSession:
            def __init__(self, *, trust_env=True):
                self.trust_env = trust_env
                self.closed = False
                created_sessions.append(self)

            def post(self, url, *, json=None, headers=None, timeout=None):
                posted.append((self.trust_env, url, json, headers))
                return FakeResp(200, body=b'MP3-DATA')

            def get(self, url, *, headers=None, timeout=None):
                get_calls.append((self.trust_env, url, headers))
                if url.endswith('/health'):
                    return FakeResp(404, text_data='not found')
                return FakeResp(200, json_data={'data': []})

            async def close(self):
                self.closed = True

        fake_aiohttp = ModuleType('aiohttp')
        fake_aiohttp.ClientSession = FakeClientSession
        fake_aiohttp.ClientTimeout = lambda total=None: SimpleNamespace(total=total)
        fake_aiohttp.ClientError = RuntimeError

        with patch.dict(sys.modules, {'aiohttp': fake_aiohttp}):
            engine = VoiceEngine(self.path)
            self.addAsyncCleanup(engine.close)

            # Local loopback bypasses proxy (trust_env=False) and sends pure OpenAI payload
            local_cfg = _voice_cfg(
                api_base_url='http://127.0.0.1:8000/v1', api_key='',
                model='tts-1', voice='alloy', strip_stage_directions=True,
            )
            audio, mime, _ = await engine.synthesize_bytes('（微笑）晚上好呀', local_cfg)
            self.assertEqual((audio, mime), (b'MP3-DATA', 'audio/mpeg'))
            self.assertEqual(posted[-1][0], False)
            self.assertEqual(posted[-1][1], 'http://127.0.0.1:8000/v1/audio/speech')
            self.assertEqual(posted[-1][2], {
                'model': 'tts-1', 'voice': 'alloy', 'input': '晚上好呀',
                'response_format': 'mp3', 'speed': 1.0,
            })
            self.assertNotIn('Authorization', posted[-1][3])

            # Remote OpenAI-compatible API respects proxy (trust_env=True) and falls back /health -> /models
            remote_cfg = _voice_cfg(
                api_base_url='https://api.openai.com/v1', api_key='sk-test',
                model='tts-1', voice='alloy',
            )
            health = await engine.check_health(remote_cfg)
            self.assertTrue(health['online'])
            self.assertEqual(health['url'], 'https://api.openai.com/v1/models')
            self.assertEqual([c[0] for c in get_calls], [True, True])
            self.assertEqual([c[1] for c in get_calls], [
                'https://api.openai.com/health', 'https://api.openai.com/v1/models',
            ])
            self.assertEqual(get_calls[1][2]['Authorization'], 'Bearer sk-test')
