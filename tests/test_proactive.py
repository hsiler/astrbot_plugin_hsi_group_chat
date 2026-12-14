import asyncio
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from astrbot_plugin_hsi_group_chat.core.config import Config
from astrbot_plugin_hsi_group_chat.core.proactive import (
    ProactiveEngine,
    ProactiveRecord,
    ProactiveStore,
    build_private_proactive_prompt,
    build_proactive_prompt,
    build_scout_prompt,
    clean_proactive_text,
    compute_private_trigger_probability,
    is_in_active_hours,
    is_proactive_skip,
    parse_private_thought,
    parse_scout_items,
    pick_private_opener,
    pick_private_topic_hint,
    pick_topic_hint,
    schedule_next_private_ts,
)


class ProactiveTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.engine = ProactiveEngine(self.directory)
        self.store = self.engine.store
        self.config = dict(Config().data['proactive'], enabled=True)
        self.dt = datetime(2026, 12, 1, 18, 20)
        self.now = self.dt.timestamp()
        self.store.mark_human_activity('group', now=self.now - 3600, group_id='g',
                                       target_name='群友', platform='qq_official')

    def record(self, status='sent', *, session='group', dt=None, content='冒个泡'):
        return self.store.record_result(session, status=status, content=content,
                                        topic_hint='晚饭', dt=self.dt if dt is None else dt)

    def eligibility(self, session='group', *, dt=None, **kwargs):
        return self.engine.check_eligibility(session, self.config, dt=self.dt if dt is None else dt, **kwargs)

    def test_private_interval_validation_strict_and_non_strict(self):
        patch_data = {'private_chat': {'proactive_min_interval_hours': 4.0, 'proactive_max_interval_hours': 3.0}}
        with self.assertRaisesRegex(ValueError, r'private_chat\.proactive_max_interval_hours · 最大间隔不能小于最小间隔'):
            Config().update(patch_data)
        private = Config(patch_data).data['private_chat']
        self.assertEqual(private['proactive_max_interval_hours'], private['proactive_min_interval_hours'])
        self.assertEqual(private['proactive_max_interval_hours'], 4.0)

    def test_parse_private_thought(self):
        raw = '{"decision":" SPEAK ","kind":" FOLLOW_UP ","reason":" 顺路 ","anchor":" 钢琴 ","angle":" 问进度 "}'
        expected = dict(decision='speak', kind='follow_up', reason='顺路', anchor='钢琴', angle='问进度')
        for output in (raw, f'<think>内部推理</think>\n```json\n{raw}\n```', f'判断结果：{raw}\n结束'):
            with self.subTest(output=output):
                self.assertEqual(parse_private_thought(output), expected)
        self.assertEqual(parse_private_thought('{"decision":"silent","kind":"unknown"}'),
                         dict(decision='silent', kind='casual_ping', reason='', anchor='', angle=''))
        for output in ('', 'SKIP', '{"decision":', '{}', '{"decision":"maybe"}'):
            with self.subTest(output=output):
                self.assertIsNone(parse_private_thought(output))

    def test_private_schedule_randomizes_interval_and_applies_unanswered_backoff(self):
        cfg = dict(Config().data['private_chat'], proactive_active_start_time='00:00',
                   proactive_active_end_time='23:59', quiet_enabled=False, proactive_min_interval_hours=1.0,
                   proactive_max_interval_hours=3.0, proactive_unanswered_backoff_factor=1.5)
        now = self.dt.replace(hour=9, minute=0).timestamp()
        delays = [schedule_next_private_ts(cfg, {}, now=now, reason='sent', rng=Mock(**{'random.return_value': roll})) - now
                  for roll in (0.0, 0.25, 0.75, 0.999)]
        self.assertTrue(3600 <= delays[0] < delays[1] < delays[2] < delays[3] <= 10800)
        rng = Mock()
        rng.random.return_value = 0.25
        backed_off = schedule_next_private_ts(cfg, {'consecutive_unanswered': 2}, now=now, reason='sent', rng=rng)
        self.assertAlmostEqual(backed_off - now, delays[1] * 1.5 ** 2, places=5)

    def test_private_schedule_advances_with_jitter_and_clamps_to_window(self):
        cfg = dict(Config().data['private_chat'], proactive_min_interval_hours=0.0,
                   proactive_max_interval_hours=0.0, proactive_active_start_time='09:30',
                   proactive_active_end_time='10:30', quiet_enabled=True, quiet_start_time='09:30', quiet_end_time='09:45')
        for hour, minute, days, window_end, jitter_roll, expected_minutes in (
            (9, 35, 0, '10:30', 0.0, 5),
            (11, 0, 1, '10:30', 0.999, 35),
            (9, 35, 0, '09:50', 0.999, 4),
        ):
            with self.subTest(hour=hour, minute=minute, window_end=window_end):
                now = self.dt.replace(hour=hour, minute=minute)
                first_allowed = now.replace(hour=9, minute=45) + timedelta(days=days)
                rng = Mock()
                rng.random.side_effect = [0.0, jitter_roll]
                result = schedule_next_private_ts(dict(cfg, proactive_active_end_time=window_end), {},
                                                  now=now.timestamp(), rng=rng)
                self.assertEqual(datetime.fromtimestamp(result), first_allowed + timedelta(minutes=expected_minutes))

    def test_persistence_and_bounded_record_log(self):
        clean_path = Path(self.directory) / 'new'
        ProactiveStore(clean_path)
        self.assertTrue((clean_path / 'proactive_state.json').is_file())
        self.record()
        for index in range(32):
            self.record('preview', content=str(index))
        reloaded = ProactiveStore(self.directory)
        self.assertEqual(reloaded.sessions, self.store.sessions)
        self.assertEqual(reloaded.records, self.store.records)
        self.assertEqual([row['content'] for row in reloaded.records], [str(i) for i in range(22, 32)])
        self.assertEqual(sorted(path.name for path in Path(self.directory).glob('*.*')), ['proactive_state.json'])

    def test_load_trims_legacy_records_to_ten_per_chat_type(self):
        records = [
            {'content': str(index), 'is_private': is_private}
            for index in range(30) for is_private in (False, True)
        ]
        self.store.path.write_text(json.dumps({'sessions': {}, 'records': records}), encoding='utf-8')
        reloaded = ProactiveStore(self.directory)
        self.assertEqual(reloaded.records, records[-20:])

    def test_sent_only_counters_and_day_rollover(self):
        self.record('preview')
        self.record('failed')
        today = self.dt.date().isoformat()
        tomorrow_dt = self.dt + timedelta(days=1)
        tomorrow = tomorrow_dt.date().isoformat()
        self.assertEqual(self.store.daily_sent_count('group', today), 0)
        self.assertEqual(self.store.sessions['group']['last_proactive_ts'], 0)
        self.record()
        self.record(session='other')
        self.assertEqual(self.store.global_daily_count(today), 2)
        self.assertEqual(self.store.global_daily_count(tomorrow), 0)
        self.record(dt=tomorrow_dt)
        snapshot = self.engine.snapshot(self.config, dt=tomorrow_dt)
        self.assertEqual(snapshot['today_total'], 1)
        self.assertEqual(snapshot['sessions']['group']['daily_count'], 1)
        self.assertEqual(snapshot['sessions']['other']['daily_count'], 0)
        self.assertEqual(snapshot['sessions']['group']['reason'], 'min_interval_not_met')
        self.assertEqual(len(snapshot['records']), 5)
        self.assertEqual(self.store.sessions['group']['consecutive_unanswered'], 2)
        self.store.mark_human_activity('group', now=tomorrow_dt.timestamp())
        self.assertEqual(self.store.sessions['group']['consecutive_unanswered'], 0)
        self.assertEqual(self.store.sessions['group']['target_name'], '群友')
        self.assertEqual(self.store.global_daily_count(tomorrow), 1)

    def test_model_skip_requires_a_standalone_token(self):
        for output in ('SKIP', 'skip', '[SKIP]', 'SILENT', '“SKIP。”', '````SKIP````',
                       '<think>考虑一下</think>\n```text\n[skip]\n```', '… [SKIP]！？ '):
            with self.subTest(output=output):
                self.assertTrue(is_proactive_skip(output))
        for output in ('SKIP不了', '聊SKIP话题', '普通回复', 'SKIP\n普通回复', '[[SKIP]]', '', None):
            with self.subTest(output=output):
                self.assertFalse(is_proactive_skip(output))

    def test_skipped_result_persists_with_record_cap_and_preserves_send_state(self):
        self.store.record_result('group', content='聊过的事', topic_hint='旧素材', status='sent',
                                 dt=self.dt, materials=['已发素材'])
        self.store.mark_bot_activity('group', now=self.now + 60)
        before = self.store.sessions['group'].copy()
        for _ in range(31):
            self.record('preview')
        skipped = self.store.record_result('group', content='', topic_hint='新素材', status='skipped',
                                           dt=self.dt + timedelta(minutes=2), materials=['忽略的素材'])
        reloaded = ProactiveStore(self.directory)
        self.assertEqual(len(reloaded.records), 10)
        self.assertEqual(reloaded.records[-1]['status'], skipped.status)
        self.assertEqual(skipped.status, 'skipped')
        self.assertEqual(reloaded.records[-1]['content'], '')
        self.assertEqual(reloaded.sessions['group'], before)
        snapshot = self.engine.snapshot(self.config, dt=self.dt)
        self.assertEqual(snapshot['group_today_total'], 1)
        self.assertEqual(snapshot['sessions']['group']['daily_count'], 1)

    def test_recent_sent_records_and_prompt_summaries(self):
        self.record(content='较早冒泡')
        self.record(content='')
        self.record('preview', content='仅预览')
        self.record('failed', content='失败草稿')
        self.record('skipped', content='跳过草稿')
        self.record(session='other', content='其他会话')
        long_content = '开头\n' + '长' * 100
        self.record(content=long_content)
        self.record(content='  ')
        recent = self.store.recent_sent_records('group', 2)
        self.assertEqual([row['content'] for row in recent], ['较早冒泡', long_content])
        self.assertEqual([row['status'] for row in recent], ['sent', 'sent'])
        self.assertEqual([row['content'] for row in self.store.recent_sent_records('group', 3)],
                         ['较早冒泡', long_content, '  '])
        self.assertEqual(self.store.recent_sent_records('group', 0), [])
        recent[0]['content'] = '修改副本'
        self.assertEqual(self.store.records[0]['content'], '较早冒泡')

        record = ProactiveRecord(self.now, 'group', '', False, '', '数据类\n内容', 'sent')
        _, prompt = build_proactive_prompt(self.config, history_blocks=['对话'], memories=['记忆'],
                                           feed_items=['实时热点'], recent_proactive=[recent[1], '普通\n文本', record, ' '])
        label = '[近期你在群里刚发过的冒泡（严禁再聊同一件事，也不要重复相似的开头或固定吐槽句式）]'
        self.assertLess(prompt.index('[相关记忆]'), prompt.index(label))
        self.assertLess(prompt.index(label), prompt.index('[实时冲浪素材'))
        summaries = prompt.split(label + '\n', 1)[1].split('\n\n', 1)[0].splitlines()
        self.assertEqual(summaries, ['- 开头 ' + '长' * 57, '- 普通 文本', '- 数据类 内容'])
        self.assertTrue(prompt.endswith('直接输出你要发的消息正文（可用空行拆成 2~3 条连续气泡；若实在没意思或会撞话题则单独输出 SKIP；不要解释、不要播报腔、不要引号包裹）。'))
        _, empty = build_proactive_prompt(self.config, recent_proactive=[' ', {}])
        self.assertNotIn(label, empty)

    def test_group_topic_hint_85_15_roll_boundaries(self):
        rng = Mock()
        rng.choice.side_effect = lambda topics: topics[0]
        cases = (
            (60, 0.594, '全网实时冲浪搬屎：'),
            (60, 0.595, '实时冲浪搬屎：'),
            (60, 0.849, '实时冲浪搬屎：'),
            (60, 0.85, '个人日常碎片：'),
            (180, 0.84, '实时冲浪搬屎：'),
            (None, 0.85, '个人日常碎片：'),
        )
        for idle, roll, expected in cases:
            with self.subTest(idle=idle, roll=roll):
                rng.random.return_value = roll
                hint = pick_topic_hint(self.dt, self.config, has_recent_context=True, has_feeds=True,
                                       has_scout=True, idle_minutes=idle, rng=rng)
                self.assertTrue(hint.startswith(expected), hint)
                self.assertNotIn('刚才聊到一半', hint)
        rng.random.return_value = 0.60
        self.assertTrue(pick_topic_hint(self.dt, self.config, has_feeds=True, idle_minutes=60,
                                       rng=rng).startswith('实时冲浪搬屎：'))

    def test_eligibility_order_and_targets(self):
        self.config['enabled'] = False
        self.assertEqual(self.eligibility(paused=True, busy=True), (False, 'disabled'))
        self.config['enabled'] = True
        self.assertEqual(self.eligibility(paused=True, busy=True), (False, 'paused'))
        self.assertEqual(self.eligibility(busy=True, allowed_groups=['other']), (False, 'busy'))
        self.assertEqual(self.eligibility(allowed_groups=['other']), (False, 'group_not_targeted'))
        self.config['target_groups'] = ['g']
        self.assertEqual(self.eligibility(allowed_groups=['other']), (True, 'ok'))
        self.store.mark_human_activity('dm', now=self.now - 3600, user_id='u', is_private=True)
        self.assertEqual(self.eligibility('dm'), (False, 'private_disabled'))
        self.config['allow_private'] = True
        self.assertEqual(self.eligibility('dm'), (False, 'private_disabled'))
        self.config['target_private_users'] = ['u']
        self.assertEqual(self.eligibility('dm'), (True, 'ok'))
        self.record()
        self.config['daily_max'] = 1
        self.assertEqual(self.eligibility(dt=self.dt.replace(hour=23)), (False, 'outside_active_hours'))
        self.assertEqual(self.eligibility(), (False, 'daily_limit_reached'))
        self.config['daily_max'] = 2
        self.assertEqual(self.eligibility(), (False, 'min_interval_not_met'))
        self.assertEqual(self.eligibility(dt=self.dt + timedelta(hours=4)), (False, 'unanswered_limit'))

    def test_idle_and_active_hour_boundaries(self):
        self.assertTrue(is_in_active_hours(10, 10, 23))
        self.assertFalse(is_in_active_hours(23, 10, 23))
        self.assertTrue(is_in_active_hours(23, 22, 6))
        self.assertTrue(is_in_active_hours(0, 22, 6))
        self.assertFalse(is_in_active_hours(6, 22, 6))
        self.assertFalse(is_in_active_hours(10, 10, 10))
        for idle, result in [(2699, 'not_idle_enough'), (2700, 'ok'), (129600, 'ok'), (129601, 'too_stale')]:
            with self.subTest(idle=idle):
                self.store.mark_human_activity('group', now=self.now - idle)
                self.assertEqual(self.eligibility()[1], result)
        self.config['idle_max_hours'] = 0
        self.assertEqual(self.eligibility(), (True, 'ok'))

        # Minute-precision active window (e.g. 10:30 - 23:30)
        self.config['active_start_time'] = '10:30'
        self.config['active_end_time'] = '23:30'
        self.store.mark_human_activity('group', now=self.dt.replace(hour=9, minute=0).timestamp())
        self.assertEqual(self.eligibility(dt=self.dt.replace(hour=10, minute=29))[1], 'outside_active_hours')
        self.assertEqual(self.eligibility(dt=self.dt.replace(hour=10, minute=30))[1], 'ok')
        self.assertEqual(self.eligibility(dt=self.dt.replace(hour=23, minute=29))[1], 'ok')
        self.assertEqual(self.eligibility(dt=self.dt.replace(hour=23, minute=30))[1], 'outside_active_hours')

        # Topic brief persisted on sent only, available for follow-up, expires after 30 min
        self.store.record_result('group', content='预览文案', topic_hint='搬屎', status='preview',
                                 now=self.now, materials=['[B站热搜] 新番作画崩坏'])
        self.assertEqual(self.store.format_topic_brief('group', now=self.now + 10), '')
        self.store.record_result('group', content='这新番崩成PPT了', topic_hint='搬屎', status='sent',
                                 now=self.now, materials=['[B站热搜] 新番作画崩坏 —— 观众吐槽像PPT'])
        brief = self.store.format_topic_brief('group', now=self.now + 60)
        self.assertIn('这新番崩成PPT了', brief)
        self.assertIn('新番作画崩坏', brief)
        self.assertEqual(self.store.format_topic_brief('group', now=self.now + 1801), '')

    def test_topic_selection_and_prompt(self):
        rng = Mock()
        rng.random.return_value = 0.4
        rng.choice.side_effect = lambda topics: topics[0]
        self.assertIn('饭点', pick_topic_hint(self.dt, self.config, has_recent_context=True, rng=rng))
        self.assertIn('深夜', pick_topic_hint(self.dt.replace(hour=22), self.config, rng=rng))
        self.config.update(prompt=' 人设 ', use_recent_context=False, topics=['练琴'])
        rng.choice.side_effect = lambda topics: topics[-1]
        hint = pick_topic_hint(self.dt, self.config, has_recent_context=True, rng=rng)
        self.assertEqual(hint, '练琴')
        system, prompt = build_proactive_prompt(self.config, now_dt=self.dt, is_private=True, target_name='Alice',
                                                history_blocks=['聊晚饭'], memories=['爱吃辣'], topic_hint=hint)
        self.assertEqual(system, '人设')
        for text in ('周二 18:20', '私聊（Alice）', '[近期聊天]\n聊晚饭', '[相关记忆]\n爱吃辣',
                     '[本次冒泡方向]\n练琴', '1~3 句', '不要播报腔'):
            self.assertIn(text, prompt)
        _, minimal = build_proactive_prompt(self.config, now_dt=self.dt)
        self.assertNotIn('[近期聊天', minimal)
        self.assertNotIn('[相关记忆]', minimal)

    def test_private_eligibility_is_independent_and_preserves_legacy_fallback(self):
        self.store.mark_human_activity('private', now=self.now - 3 * 3600, user_id='u', is_private=True)
        group_cfg = dict(self.config, enabled=False)
        private_cfg = dict(Config().data['private_chat'], proactive_enabled=True, proactive_users=['u'])

        def eligible(dt=self.dt, **flags):
            return self.engine.check_eligibility('private', group_cfg, private_config=private_cfg, dt=dt, **flags)

        self.assertEqual(eligible(), (True, 'ok'))
        self.assertEqual(eligible(paused=True), (False, 'paused'))
        self.assertEqual(eligible(busy=True), (False, 'busy'))
        self.assertEqual(eligible(self.dt.replace(hour=8, minute=29)), (False, 'quiet_hours'))
        self.assertEqual(eligible(self.dt.replace(hour=9, minute=29)), (False, 'outside_active_hours'))
        self.assertFalse(self.engine.snapshot(group_cfg, dt=self.dt, private_config=private_cfg)['sessions']['group']['eligible'])
        private_cfg['proactive_users'] = []
        self.assertEqual(eligible(), (False, 'private_disabled'))
        private_cfg['proactive_enabled'] = False
        self.assertEqual(eligible(), (False, 'private_disabled'))
        group_cfg.update(enabled=True, allow_private=True, target_private_users=['u'])
        self.assertEqual(eligible(), (True, 'ok'))
        self.assertEqual(eligible(self.dt.replace(hour=6)), (False, 'quiet_hours'))
        private_cfg['quiet_enabled'] = False
        self.assertEqual(eligible(self.dt.replace(hour=6)), (False, 'outside_active_hours'))

    def test_private_idle_bounds_and_caps(self):
        private_cfg = dict(Config().data['private_chat'], proactive_enabled=True, proactive_users=['u'])
        self.store.mark_human_activity('private', now=self.now - 3600, user_id='u', is_private=True)

        def eligible():
            return self.eligibility('private', private_config=private_cfg)

        self.assertEqual(eligible(), (False, 'not_idle_enough'))
        state = self.store.session_state('private')
        state['last_human_ts'] = self.now - 49 * 3600
        self.assertEqual(eligible(), (False, 'too_stale'))
        private_cfg['proactive_idle_max_hours'] = 0
        self.assertEqual(eligible(), (True, 'ok'))
        self.record(session='private')
        self.assertEqual(eligible(), (False, 'min_interval_not_met'))
        self.record(session='private')
        private_cfg['proactive_min_interval_hours'] = 0
        self.assertEqual(eligible(), (False, 'unanswered_limit'))
        private_cfg['proactive_max_consecutive_unanswered'] = 0
        self.assertEqual(eligible(), (True, 'ok'))
        self.record(session='private')
        self.assertEqual(eligible(), (False, 'daily_limit_reached'))
        reloaded = ProactiveStore(self.directory)
        self.assertEqual(reloaded.session_state('private')['last_bot_ts'], self.now)
        state.pop('last_bot_ts')
        self.store.save()
        self.assertEqual(ProactiveStore(self.directory).session_state('private')['last_bot_ts'], 0.0)

    def test_private_unanswered_backoff_and_idle_probability(self):
        private_cfg = dict(Config().data['private_chat'], proactive_enabled=True, proactive_users=['u'],
                           proactive_min_interval_hours=2, proactive_unanswered_backoff_factor=1.5,
                           proactive_idle_min_minutes=60, proactive_trigger_probability=0.2)
        session = 'private'
        self.store.mark_human_activity(session, now=self.now - 3600, user_id='u', is_private=True)
        state = self.store.session_state(session)

        def probability(at):
            return compute_private_trigger_probability(private_cfg, state, dt=at)

        self.assertAlmostEqual(probability(self.dt), 0.2)
        self.assertAlmostEqual(probability(self.dt + timedelta(minutes=30)), 0.25)
        self.assertAlmostEqual(probability(self.dt + timedelta(hours=1)), 0.30)
        self.record(session=session)
        self.assertAlmostEqual(probability(self.dt + timedelta(hours=1)), 0.25)
        self.assertAlmostEqual(probability(self.dt + timedelta(hours=3)), 0.35)
        capped = dict(private_cfg, proactive_trigger_probability=0.6)
        self.assertEqual(compute_private_trigger_probability(capped, state, dt=self.dt + timedelta(hours=5)), 0.65)
        threshold = self.dt + timedelta(hours=3)
        self.assertEqual(self.eligibility(session, private_config=private_cfg, dt=threshold - timedelta(seconds=1)),
                         (False, 'min_interval_not_met'))
        self.assertEqual(self.eligibility(session, private_config=private_cfg, dt=threshold), (True, 'ok'))
        self.store.mark_human_activity(session, now=self.now + 60, is_private=True)
        self.assertEqual(self.eligibility(session, private_config=private_cfg, dt=self.dt + timedelta(hours=2)),
                         (True, 'ok'))

    def test_private_topic_and_prompt_prioritize_companionship(self):
        private_cfg = dict(Config().data['private_chat'], proactive_use_live_feeds=True,
                           proactive_topics=['练琴'], proactive_prompt=' 私聊指令 ')
        rng = Mock()
        rng.choice.side_effect = lambda topics: topics[0]
        available = dict(has_recent_context=True, has_memories=True, has_scout=True, rng=rng)
        for roll, expected_kind, expected_hint in (
            (0.1, 'follow_up', '没聊完'),
            (0.3, 'memory_checkin', '忽然想起'),
            (0.6, 'casual_ping', '在干嘛'),
            (0.8, 'daily_slice', '练琴'),
            (0.95, 'live_share', '刚刷到'),
        ):
            with self.subTest(kind=expected_kind):
                rng.random.return_value = roll
                kind, hint = pick_private_opener(self.dt.replace(hour=10), private_cfg, **available)
                self.assertEqual(pick_private_opener(self.dt.replace(hour=22), private_cfg, **available), (kind, hint))
                self.assertEqual(kind, expected_kind)
                self.assertIn(expected_hint, hint)
        rng.random.return_value = 0.1
        kind, _ = pick_private_opener(self.dt, private_cfg, used_kinds=['follow_up'], **available)
        self.assertEqual(kind, 'memory_checkin')
        private_cfg.update(proactive_use_recent_context=False, proactive_use_livingmemory=False,
                           proactive_use_live_feeds=False, proactive_topics=[])
        hint = pick_private_topic_hint(self.dt, private_cfg, has_recent_context=True, has_memories=True,
                                       has_feeds=True, rng=rng)
        self.assertIn('在干嘛', hint)
        self.assertIn('1~2 句轻松自然', hint)
        system, prompt = build_private_proactive_prompt(private_cfg, now_dt=self.dt, target_name='Alice', note='熟人',
                                                       history_blocks=['聊晚饭'], memories=['爱吃辣'], feed_items=['有个梗'],
                                                       feed_prompt='不要照抄', topic_hint=hint, profile='喜欢唱歌',
                                                       group_blocks=['今天聊了演出'], today_history=[{'content': '下班没'}],
                                                       unanswered_count=1)
        self.assertEqual(system, '私聊指令')
        for text in ('周二 18:20', '一对一私聊（Alice）', '[对方备注：熟人]', '[近期私聊]\n聊晚饭',
                     '[相关记忆]\n爱吃辣', '[顺手刷到的素材]\n不要照抄\n- 有个梗', '[本次联系方向]',
                     '[关于对方的长期印象]\n喜欢唱歌', '对方近期在群里的公开聊天', '今天聊了演出',
                     '今天已主动找过对方', '- 下班没', '上一条对方可能正忙没空回'):
            self.assertIn(text, prompt)

    def test_cleanup(self):
        for raw, expected in [
            (' <think>先想\n一想</think>\n```text\n「想吃辣了」\n```', '想吃辣了'),
            ('“~~~\n\'上号不\'\n~~~”', '上号不'),
            ('```吃了没```', '吃了没'),
            ('```吃了没\n上号不```', '吃了没\n上号不'),
            ('“里面的引号”不能删', '“里面的引号”不能删'),
            ('<think>思考</think>', ''),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(clean_proactive_text(raw), expected)

    def test_parse_scout_items_and_topic_priority(self):
        raw = ('<think>无法联网只是思考示例</think>\n```text\n- [X热议] 猫猫梗\n* 新番整活\n'
               '1. 游戏翻车\n\n4. 外网神人\n5. 数码乌龙\n6. 不应保留\n```')
        self.assertEqual(parse_scout_items(raw), ['[X热议] 猫猫梗', '[全网热议] 新番整活', '[全网热议] 游戏翻车',
                                                 '[全网热议] 外网神人', '[全网热议] 数码乌龙'])
        for refusal in ('“NONE”', '- NONE.', '抱歉，无法联网搜索 X', '不能联网', '无法访问 X', '无法实时搜索',
                        'I cannot browse X', 'No internet connection', '-\n*\n1.', ''):
            with self.subTest(refusal=refusal):
                self.assertEqual(parse_scout_items(refusal), [])
        rng = Mock()
        rng.choice.side_effect = lambda items: items[0]
        rng.random.return_value = 0.55
        self.assertEqual(pick_topic_hint(self.dt, self.config, has_scout=True, has_feeds=True, rng=rng),
                         '全网实时冲浪搬屎：优先从下方[实时冲浪素材]的联网侦察结果里挑 1 条最有梗的，'
                         '用自己的话简洁交代核心前因再补一句群友锐评（绝不照抄标题、不当新闻主播）')
        rng.random.return_value = 0.80
        self.assertIn('实时冲浪搬屎', pick_topic_hint(self.dt, self.config, has_scout=True, has_feeds=True, rng=rng))
        rng.random.return_value = 0.85
        self.assertIn('个人日常碎片', pick_topic_hint(self.dt, self.config, has_scout=True, has_feeds=True, has_recent_context=True, rng=rng))

    def test_build_scout_prompt_injects_sources_and_keyword_limits(self):
        preferred = [f'偏好{i}' for i in range(16)]
        excluded = [f'屏蔽{i}' for i in range(21)]
        settings = {'scout_prompt': '  搜热门内容  ', 'scout_sources': ['B站', '知乎'],
                    'feed_prefer_keywords': preferred, 'feed_exclude_keywords': excluded}
        today = '2026年12月02日'
        optional_lines = [f'优先关注方向：{"、".join(preferred[:15])}', f'严格屏蔽方向：{"、".join(excluded[:20])}']
        self.assertEqual(build_scout_prompt(settings, today_str=today).splitlines(), [
            f'今天是 {today}。', '搜热门内容', '', '[检索范围与口味]', '重点平台/媒体：B站、知乎',
            '当前无需检索 X (Twitter)，请聚焦上述全网平台与媒体。', *optional_lines,
        ])
        settings['scout_include_x'] = True
        self.assertEqual(build_scout_prompt(settings, today_str=today).splitlines()[4:],
                         ['重点平台/媒体：B站、知乎、X (Twitter)', *optional_lines])
        self.assertEqual(settings['scout_sources'], ['B站', '知乎'])
        for label in ('X', 'X (Twitter)'):
            settings['scout_sources'] = [label]
            self.assertIn(f'重点平台/媒体：{label}\n', build_scout_prompt(settings, today_str=today))
        self.assertEqual(build_scout_prompt({'scout_prompt': '正文'}, today_str=today).splitlines()[3:],
                         ['[检索范围与口味]', '当前无需检索 X (Twitter)，请聚焦上述全网平台与媒体。'])

    def test_parse_scout_items_filters_excluded_topics_before_applying_limit(self):
        raw = ('- [B站] 新番整活\n- [知乎] 电竞发布会\n- [贴吧] 游戏翻车\n- [资讯] 外交部公告\n'
               '- 外网神人\n- 数码乌龙 GPU 评测\n- 没标来源的猫猫梗\n- [X热议] 玩家整活\n- 超额话题')
        self.assertEqual(parse_scout_items(raw, exclude_keywords=(' 电竞 ', 'gpu')), [
            '[B站] 新番整活', '[贴吧] 游戏翻车', '[全网热议] 外网神人', '[全网热议] 没标来源的猫猫梗', '[X热议] 玩家整活',
        ])
        self.assertIn('[知乎] 电竞发布会', parse_scout_items(raw))

    def test_config_validation(self):
        defaults = Config().data['proactive']
        self.assertFalse(defaults['enabled'])
        self.assertEqual(defaults['trigger_probability'], 0.22)
        for key, values in {'trigger_probability': (-0.01, 1.01), 'active_start_hour': (-1, 24),
                            'active_end_hour': (-1, 24)}.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, f'proactive\\.{key}'):
                    Config().update({'proactive': {key: value}})
        for probability in (0, 1):
            result = Config().update({'proactive': {'active_start_hour': 0, 'active_end_hour': 23,
                                                   'trigger_probability': probability}})
            self.assertEqual(result['proactive']['trigger_probability'], probability)


class ProactiveIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import importlib
        import sys
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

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
        self.routes = {}
        self.sent = []
        self.conv = SimpleNamespace(cid='c1', history=[])
        self.conv_manager = SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value='c1'),
            get_conversation=AsyncMock(return_value=self.conv),
            new_conversation=AsyncMock(return_value='c1'),
            update_conversation=AsyncMock(side_effect=lambda session, conversation_id, history: setattr(self.conv, 'history', history)),
        )
        self.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text='<think>想想</think>“突然好想吃辣的\n\n晚上吃啥”'))
        self.send_message = AsyncMock(side_effect=lambda session, chain: self.sent.append((session, chain)) or True)
        self.context = SimpleNamespace(
            register_web_api=lambda route, handler, methods, desc: self.routes.update({(methods[0], route): handler}),
            get_all_providers=lambda: [],
            get_registered_star=lambda name: None,
            get_using_provider_async=AsyncMock(return_value=SimpleNamespace(meta=lambda: SimpleNamespace(id='main_p'))),
            llm_generate=self.llm_generate,
            send_message=self.send_message,
            conversation_manager=self.conv_manager,
            persona_manager=SimpleNamespace(get_default_persona_v3=AsyncMock(return_value={'prompt': '你是测试助手'})),
        )
        self.plugin = self.main.ChatRhythmPlugin(self.context, StubConfig(), data_dir=Path(self.directory.name))
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin.config.update({'proactive': {'use_live_feeds': False}})
        await self.plugin.initialize()

    async def call(self, method, endpoint, payload=None, status=200):
        self.request.payload = {} if payload is None else payload
        resp = await self.routes[(method, '/astrbot_plugin_hsi_group_chat/' + endpoint)]()
        self.assertEqual(resp.status_code, status, resp.body)
        return resp.body

    async def test_proactive_preview_send_segmented_history_and_api(self):
        from unittest.mock import patch

        session = 'qq:GroupMessage:g1'
        self.plugin.groups[session] = self.main.GroupRuntime('g1', 'qq_official', 'qq', last_seen=100.0)
        self.plugin.proactive.store.mark_human_activity(
            session, now=100.0, group_id='g1', target_name='测试群', is_private=False, platform='qq_official',
        )
        self.plugin.config.update({'segment': {'enabled': True, 'delay_type': 'fixed', 'fixed_delay': 0.0}})

        # 1. Dry-run preview via API does not send or increment daily count
        prev = await self.call('POST', 'proactive/trigger', {'session': session, 'dry_run': True, 'force': True})
        self.assertEqual(prev['result']['status'], 'preview')
        self.assertEqual(prev['result']['segments'], ['突然好想吃辣的', '晚上吃啥'])
        self.assertEqual(self.sent, [])
        self.assertEqual(prev['status']['today_total'], 0)
        self.assertIn('你是测试助手', self.llm_generate.await_args.kwargs['system_prompt'])

        # 2. Real trigger sends 2 segments, writes official history, remembers bot reply, and locks unanswered count
        with patch('astrbot_plugin_hsi_group_chat.main.asyncio.sleep', return_value=None):
            sent_res = await self.call('POST', 'proactive/trigger', {'session': session, 'dry_run': False, 'force': True})
        self.assertEqual(sent_res['result']['status'], 'sent')
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.conv.history[-1], {'role': 'assistant', 'content': '突然好想吃辣的\n\n晚上吃啥'})
        self.assertEqual(self.plugin.store.resolve_reply_sender(session, reply_to_text='突然好想吃辣的'), '你')
        self.assertEqual(sent_res['status']['today_total'], 1)
        self.assertEqual(sent_res['status']['sessions'][session]['consecutive_unanswered'], 1)

        # 3. GET /proactive/status reflects live state; unknown session returns 404
        st = await self.call('GET', 'proactive/status')
        self.assertEqual(st['today_total'], 1)
        self.assertEqual(len(st['records']), 2)
        await self.call('POST', 'proactive/trigger', {'session': 'missing'}, status=404)

    async def test_group_model_skip_records_preview_and_send_without_side_effects(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        session = 'qq:GroupMessage:g1'
        runtime = self.plugin.groups[session] = self.main.GroupRuntime('g1', 'qq_official', 'qq')
        store = self.plugin.proactive.store
        store.mark_human_activity(session, group_id='g1', target_name='测试群')
        initial_history = [{'role': 'user', 'content': '昨天聊过的事'}]
        self.conv.history = initial_history.copy()
        self.llm_generate.return_value = SimpleNamespace(completion_text='<think>没合适的</think>“SKIP。”')
        with (patch.object(self.plugin.probability, 'sent') as rhythm_sent,
              patch.object(self.plugin.store, 'remember_bot') as remember_bot):
            for dry_run in (False, True):
                with self.subTest(dry_run=dry_run):
                    response = await self.call('POST', 'proactive/trigger',
                                               {'session': session, 'dry_run': dry_run, 'force': True})
                    result = response['result']
                    self.assertEqual((result['status'], result['reason']), ('skipped', 'model_skip'))
                    self.assertTrue(result['skipped'])
                    self.assertEqual((result['content'], result['segments']), ('', []))
                    self.assertEqual(response['status']['group_today_total'], 0)
            rhythm_sent.assert_not_called()
            remember_bot.assert_not_called()
        self.send_message.assert_not_awaited()
        self.conv_manager.update_conversation.assert_not_awaited()
        self.conv_manager.new_conversation.assert_not_awaited()
        self.assertEqual(self.conv.history, initial_history)
        self.assertFalse(runtime.recent)
        self.assertNotIn(session, self.plugin._proactive_inflight)
        self.assertEqual([record['status'] for record in store.records], ['skipped', 'skipped'])
        self.assertEqual(store.sessions[session]['last_proactive_ts'], 0)
        self.assertEqual(store.sessions[session]['consecutive_unanswered'], 0)

    async def test_group_trigger_injects_recent_sends_and_uses_warm_topic_hint(self):
        import time
        from unittest.mock import AsyncMock, patch

        session = 'qq:GroupMessage:g1'
        store = self.plugin.proactive.store
        store.mark_human_activity(session, now=time.time() - 3600, group_id='g1')
        self.conv.history = [{'role': 'user', 'content': '刚才话题'}]
        for index in range(6):
            store.record_result(session, content=f'已发主题 {index}', topic_hint='', status='sent')
        store.record_result(session, content='预览草稿', topic_hint='', status='preview')
        store.record_result('other', content='别的群内容', topic_hint='', status='sent')
        with (patch.object(self.plugin, '_scout_x_topics', AsyncMock(return_value=(['[X热议] 实时素材'], 'ok'))),
              patch('astrbot_plugin_hsi_group_chat.main.random.random', return_value=0.60)):
            result = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
        self.assertEqual(result['status'], 'preview')
        self.assertTrue(result['topic_hint'].startswith('全网实时冲浪搬屎：'))
        prompt = self.llm_generate.await_args.kwargs['prompt']
        start = prompt.index('[近期你在群里刚发过的冒泡')
        end = prompt.index('[实时冲浪素材]')
        section = prompt[start:end]
        self.assertEqual([line for line in section.splitlines() if line.startswith('- ')],
                         [f'- 已发主题 {index}' for index in range(1, 6)])
        self.assertNotIn('预览草稿', prompt)
        self.assertNotIn('别的群内容', prompt)

        # Sending proactive to a persisted group (not yet in self.plugin.groups) creates runtime & activates 30m after_reply boost
        self.plugin.groups.clear()
        sent = await self.plugin.trigger_proactive(session, dry_run=False, force=True)
        self.assertEqual(sent['status'], 'sent')
        self.assertIn(session, self.plugin.groups)
        rhythm_state = self.plugin.groups[session].rhythm
        self.assertEqual(rhythm_state.after_turns_left, self.plugin.config.data['rhythm']['after_reply_turns'])
        self.assertGreaterEqual(rhythm_state.after_reply_until - rhythm_state.last_reply, 1800.0)

    async def test_private_trigger_uses_private_prompt_memory_and_history_without_fetching_feeds(self):
        from unittest.mock import AsyncMock, patch

        session = 'qq:FriendMessage:u1'
        now_dt = datetime(2026, 12, 2, 16, 0)
        clock = Mock(wraps=datetime)
        clock.now.return_value = now_dt
        self.plugin.proactive.store.mark_human_activity(
            session, now=(now_dt - timedelta(hours=3)).timestamp(), user_id='u1', target_name='朋友',
            is_private=True, platform='qq_official',
        )
        self.plugin.aliases.upsert_alias(user_id='u1', alias='朋友', note='喜欢听音乐')
        self.conv.history = [{'role': 'user', 'content': '明天试试录一段歌'}]
        self.plugin.config.update({
            'general': {'livingmemory_enabled': True},
            'private_chat': {'proactive_enabled': True, 'proactive_users': ['u1'], 'proactive_prompt': '私聊专用口吻'},
            'proactive': {'enabled': False, 'use_recent_context': False, 'use_livingmemory': False,
                          'use_live_feeds': True, 'prompt': '群专用口吻'},
            'segment': {'enabled': False},
        })
        recall = AsyncMock(return_value={'memories': ('上次试录音时忘了开麦',), 'profile': '喜欢自己录歌'})
        with (patch.object(self.main, 'datetime', clock), patch('astrbot_plugin_hsi_group_chat.core.proactive.time', return_value=now_dt.timestamp()),
              patch.object(self.main.random, 'random', return_value=0.2),
              patch.object(self.plugin, '_livingmemory_recall_bundle', recall),
              patch.object(self.plugin, '_scout_x_topics', AsyncMock()) as scout,
              patch.object(self.plugin.feeds, 'fetch_candidates', AsyncMock()) as fetch):
            result = await self.plugin.trigger_proactive(session)
        self.assertEqual(result['status'], 'sent')
        self.assertEqual(result['opener_kind'], 'follow_up')
        self.assertIn('没聊完', result['topic_hint'])
        self.assertEqual((result['memory_count'], result['has_profile']), (1, True))
        records = ProactiveStore(self.directory.name).today_sent_records(session, now_dt.date().isoformat())
        self.assertEqual([row['opener_kind'] for row in records], ['follow_up'])
        self.assertEqual(result['feed_items'], [])
        scout.assert_not_awaited()
        fetch.assert_not_awaited()
        recall.assert_awaited_once_with(
            session, '与朋友近期聊过的小事\n明天试试录一段歌', 5, user_id='u1', target_name='朋友',
            platform='qq_official', include_recent=True, include_profile=True, timeout=3.0,
        )
        args = self.llm_generate.await_args.kwargs
        self.assertIn('私聊专用口吻', args['system_prompt'])
        self.assertNotIn('群专用口吻', args['system_prompt'])
        for fragment in ('一对一私聊（朋友）', '[近期私聊]', '明天试试录一段歌', '[相关记忆]',
                         '上次试录音时忘了开麦', '[关于对方的长期印象]\n喜欢自己录歌', '[对方备注：喜欢听音乐]'):
            self.assertIn(fragment, args['prompt'])
        self.assertNotIn('[顺手刷到的素材]', args['prompt'])
        self.send_message.assert_awaited_once()
        self.assertEqual(self.conv.history[-1]['role'], 'assistant')
        status = self.plugin.private_snapshot()
        self.assertEqual(status['sessions'][session]['last_bot_ts'], now_dt.timestamp())
        self.plugin.private_action(session, 'pause')
        self.assertEqual(await self.plugin.trigger_proactive(session, force=False), {'skipped': True, 'reason': 'paused'})

    async def test_private_proactive_injects_only_the_latest_ten_public_group_turns(self):
        from astrbot_plugin_hsi_group_chat.core.context_store import TurnItem

        session = 'qq:FriendMessage:u1'
        group = 'qq:GroupMessage:g1'
        self.plugin.config.update({'segment': {'enabled': False}})
        store = self.plugin.proactive.store
        now = datetime.now().timestamp()
        store.mark_human_activity(session, now=now, user_id='u1', is_private=True, platform='qq_official')
        for i in range(12):
            self.plugin._remember_group_turn(group, 'g1', TurnItem('user', 'u1', '朋友', f'公开消息{i:02}', now - 720 + 60 * i))
        self.conv.history = [{'role': 'user', 'content': '私聊秘密'}]
        group_turns = tuple(self.plugin._group_recent_turns[group])
        result = await self.plugin.trigger_proactive(session, force=True)

        self.assertEqual(result['status'], 'sent')
        self.assertEqual(result['group_context_count'], 10)
        prompt = self.llm_generate.await_args.kwargs['prompt']
        self.assertIn('[近期私聊]\n私聊秘密', prompt)
        self.assertIn('对方近期在群里的公开聊天', prompt)
        for i in range(12):
            self.assertEqual(f'公开消息{i:02}' in prompt, i >= 2)
        self.assertEqual({key: tuple(turns) for key, turns in self.plugin._group_recent_turns.items()},
                         {group: group_turns})

    async def test_livingmemory_bundle_resolves_synthetic_event_and_supplements_recall(self):
        import sys
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        session = 'qq:FriendMessage:u1'
        self.plugin.proactive.store.mark_human_activity(
            session, user_id='u1', target_name='朋友', is_private=True, platform='qq_official',
        )
        config = object()
        steps = []

        @contextmanager
        def adapter_access(config_arg, event):
            steps.append(('enter', config_arg, event))
            try:
                yield
            finally:
                steps.append(('exit', config_arg, event))

        async def resolve_access(config_arg, context, event):
            steps.append(('resolve', config_arg, event))
            return SimpleNamespace(allowed=True, scope=None, recall_persona_id='recall-p', persona_id='profile-p')

        resolve = AsyncMock(side_effect=resolve_access)
        memory_engine = SimpleNamespace(
            search_memories=AsyncMock(return_value=[{'doc_id': 1, 'content': '喜欢爵士'}]),
            _get_recent_memory_results=AsyncMock(return_value=['喜欢爵士', '最近练琴']),
            profile_manager=SimpleNamespace(enabled=True, get_profile=AsyncMock(return_value={'profile': '乐迷'})),
        )
        star = SimpleNamespace(star_cls=SimpleNamespace(
            __module__='test_livingmemory.plugin',
            initializer=SimpleNamespace(config_manager=config, memory_engine=memory_engine),
        ))
        scope_module = SimpleNamespace(adapter_access=adapter_access, resolve_event_memory_access=resolve)
        formatter = Mock(return_value='乐迷档案')
        with (patch.dict(sys.modules, {'test_livingmemory.core.memory_scope': scope_module,
                                      'test_livingmemory.core.utils.formatting':
                                          SimpleNamespace(format_profile_for_injection=formatter)}),
              patch.object(self.context, 'get_registered_star', return_value=star) as lookup):
            bundle = await self.plugin._livingmemory_recall_bundle(
                session, '练琴', 2, event=None, include_recent=True, include_profile=True,
            )

        lookup.assert_called_once_with('astrbot_plugin_livingmemory')
        event = resolve.await_args.args[2]
        resolve.assert_awaited_once_with(config, self.context, event)
        self.assertEqual(steps, [(step, config, event) for step in ('enter', 'resolve', 'exit')])
        self.assertEqual((event.unified_msg_origin, event.get_platform_id(), event.get_platform_name(),
                          event.get_sender_id(), event.get_sender_name(), event.get_group_id(), event.is_private_chat()),
                         (session, 'qq', 'qq_official', 'u1', '朋友', '', True))
        memory_engine.search_memories.assert_awaited_once_with(session_id=None, query='练琴', k=2, persona_id='recall-p')
        memory_engine._get_recent_memory_results.assert_awaited_once_with(1, None, 'recall-p')
        memory_engine.profile_manager.get_profile.assert_awaited_once_with(None, 'profile-p')
        formatter.assert_called_once_with('乐迷', max_chars=300)
        self.assertEqual(bundle, {'memories': ('喜欢爵士', '最近练琴'), 'profile': '乐迷档案'})

    async def test_private_scheduler_initializes_and_fires_at_due_time_with_group_disabled(self):
        self.plugin._proactive_task.cancel()
        await asyncio.gather(self.plugin._proactive_task, return_exceptions=True)
        session = 'qq:FriendMessage:u1'
        store = self.plugin.proactive.store
        now = datetime(2026, 12, 1, 11).timestamp()
        due = now + 3600
        store.mark_human_activity(session, now=now - 7200, user_id='u1', is_private=True, platform='qq_official')
        store.mark_human_activity('qq:GroupMessage:g1', now=now - 7200, group_id='g1')
        self.plugin.config.update({'private_chat': {'proactive_enabled': True, 'proactive_users': ['u1'],
                                                   'proactive_trigger_probability': 0.0},
                                   'proactive': {'enabled': False, 'trigger_probability': 0.0}})
        clock = Mock(side_effect=[now, due - 1, due])
        sleep = AsyncMock(side_effect=[None, None, None, asyncio.CancelledError()])
        with (patch.object(self.main, 'time', SimpleNamespace(time=clock)),
              patch.object(self.main.asyncio, 'sleep', sleep),
              patch.object(self.main, 'schedule_next_private_ts', return_value=due) as schedule,
              patch.object(self.main.random, 'random') as roll,
              patch.object(self.plugin, 'trigger_proactive', new_callable=AsyncMock) as trigger):
            with self.assertRaises(asyncio.CancelledError):
                await self.plugin._proactive_loop()
        schedule.assert_called_once_with(self.plugin.config.data['private_chat'], store.sessions[session],
                                         now=now, reason='init')
        self.assertEqual(ProactiveStore(self.directory.name).sessions[session]['next_proactive_ts'], due)
        trigger.assert_awaited_once_with(session, dry_run=False)
        roll.assert_not_called()
        sleep.assert_has_awaits([call(self.plugin.config.data['proactive']['check_interval_minutes'] * 60)] * 4)

    def _register_private_target(self, **settings):
        session = 'qq:FriendMessage:u1'
        self.plugin.proactive.store.mark_human_activity(session, user_id='u1', is_private=True, platform='qq_official')
        self.plugin.config.update({'private_chat': dict(proactive_enabled=True, proactive_users=['u1'], **settings)})
        return session

    async def test_private_message_replaces_persisted_schedule(self):
        session = self._register_private_target(enabled=True, proactive_idle_min_minutes=75.0,
                                                quiet_enabled=False, proactive_active_start_time='00:00',
                                                proactive_active_end_time='23:59')
        now = datetime(2026, 12, 1, 11).timestamp()
        store = self.plugin.proactive.store
        store.set_next_proactive_ts(session, now + 60)
        previous_send = now - 7200
        store.session_state(session).update(last_proactive_ts=previous_send, consecutive_unanswered=1)
        self.plugin._private_runtimes[session] = self.main.PrivateRuntime(session, 'u1', '朋友', 'qq_official', paused=True)
        event = Mock(unified_msg_origin=session, message_obj=SimpleNamespace(timestamp=now, raw_message={}))
        event.get_platform_name.return_value = 'qq_official'
        event.get_sender_id.return_value = 'u1'
        event.get_sender_name.return_value = '朋友'
        event.get_self_id.return_value = 'bot'
        event.get_messages.return_value = []
        event.get_message_str.return_value = '我回来了'
        event.get_extra.return_value = False
        with (patch.object(self.main, 'time', SimpleNamespace(time=lambda: now)),
              patch.object(self.main, 'parse_poke', return_value=None),
              patch.object(self.main.random, 'random', return_value=0.0)):
            self.assertEqual([item async for item in self.plugin.private_message(event)], [])
        state = ProactiveStore(self.directory.name).sessions[session]
        self.assertEqual(state['last_human_ts'], now)
        self.assertEqual(state['consecutive_unanswered'], 0)
        self.assertEqual(state['next_proactive_ts'], previous_send + 3.5 * 3600)

    async def test_private_direct_model_skip_reschedules_without_counting(self):
        session = self._register_private_target(proactive_mode='direct')
        self.llm_generate.return_value = SimpleNamespace(completion_text='SKIP')
        await self._assert_private_skip_reschedules(session, 'model_skip')
        self.llm_generate.assert_awaited_once()

    async def test_private_thought_silent_uses_only_thought_model_and_reschedules(self):
        session = self._register_private_target(proactive_mode='thought', proactive_thought_provider_id='light')
        thought = dict(decision='silent', kind='casual_ping', reason='刚说要开会', anchor='', angle='')
        self.llm_generate.return_value = SimpleNamespace(completion_text=json.dumps(thought, ensure_ascii=False))
        result = await self._assert_private_skip_reschedules(session, 'thought_silent')
        self.assertEqual(result['thought'], thought)
        self.llm_generate.assert_awaited_once()
        self.assertEqual(self.llm_generate.await_args.kwargs['chat_provider_id'], 'light')

    async def _assert_private_skip_reschedules(self, session, reason):
        store = self.plugin.proactive.store
        previous = datetime(2026, 12, 1, 13).timestamp()
        store.set_next_proactive_ts(session, previous)
        with patch.object(self.main, 'schedule_next_private_ts', return_value=previous + 3600) as schedule:
            result = await self.plugin.trigger_proactive(session, force=True)
        self.assertEqual((result['status'], result['reason'], result['sent'], result['content']),
                         ('skipped', reason, False, ''))
        self.send_message.assert_not_awaited()
        record = store.records[-1]
        self.assertEqual((record['status'], record['error']), ('skipped', reason))
        state = ProactiveStore(self.directory.name).sessions[session]
        self.assertEqual((state['daily_count'], state['consecutive_unanswered']), (0, 0))
        self.assertEqual(state['next_proactive_ts'], previous + 3600)
        schedule.assert_called_once_with(self.plugin.config.data['private_chat'], store.sessions[session],
                                         now=record['timestamp'], reason='skipped')
        return result

    async def test_private_thought_speak_passes_anchor_angle_and_gates_main_prompt_feeds(self):
        from astrbot_plugin_hsi_group_chat.core.topic_feeds import FeedItem

        session = self._register_private_target(proactive_mode='thought', proactive_thought_provider_id='light',
                                                proactive_use_live_feeds=True)
        feeds = [FeedItem('贴吧热议', '灭霸玩瓷娃娃', '十年老帖考古')]
        for kind in ('follow_up', 'live_share'):
            with self.subTest(kind=kind):
                self.llm_generate.reset_mock()
                thought = dict(decision='speak', kind=kind, reason='有话题', anchor='钢琴', angle='顺口问问进度')
                self.llm_generate.side_effect = [SimpleNamespace(completion_text=json.dumps(thought, ensure_ascii=False)),
                                                 SimpleNamespace(completion_text='练得咋样啦')]
                with patch.object(self.plugin.feeds, 'fetch_candidates', new_callable=AsyncMock, return_value=feeds):
                    result = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
                self.assertEqual((result['status'], result['mode'], result['opener_kind']), ('preview', 'thought', kind))
                self.assertEqual(result['thought'], thought)
                self.assertEqual(self.llm_generate.await_count, 2)
                thought_call, main_call = [entry.kwargs for entry in self.llm_generate.await_args_list]
                self.assertEqual((thought_call['chat_provider_id'], main_call['chat_provider_id']), ('light', 'main_p'))
                self.assertIn('灭霸玩瓷娃娃', thought_call['prompt'])
                self.assertIn('锚点：钢琴｜切入角度：顺口问问进度', main_call['prompt'])
                self.assertEqual('灭霸玩瓷娃娃' in main_call['prompt'], kind == 'live_share')

    async def test_private_thought_error_and_invalid_output_fall_back_to_direct_opener(self):
        session = self._register_private_target(proactive_mode='thought', proactive_thought_provider_id='light')
        for failed_thought in (RuntimeError('provider down'), SimpleNamespace(completion_text='invalid JSON')):
            with self.subTest(failed_thought=failed_thought):
                self.llm_generate.reset_mock()
                self.llm_generate.side_effect = [failed_thought, SimpleNamespace(completion_text='摸鱼呢')]
                with (patch.object(self.main, 'pick_private_opener', return_value=('casual_ping', '自然搭话')) as opener,
                      self.assertLogs(self.main.logger, level='WARNING')):
                    result = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
                opener.assert_called_once()
                self.assertEqual((result['status'], result['content'], result['opener_kind']), ('preview', '摸鱼呢', 'casual_ping'))
                self.assertNotIn('thought', result)
                self.assertEqual(self.llm_generate.await_count, 2)
                self.assertIn('自然搭话', self.llm_generate.await_args.kwargs['prompt'])

    async def test_private_recent_emotion_reaches_both_prompts_and_expires_at_180_seconds(self):
        session = self._register_private_target(proactive_mode='thought')
        self.plugin.config.update({'style': {'emotion_enabled': True}})
        from time import monotonic

        now = monotonic()
        runtime = self.main.PrivateRuntime(session, 'u1', '朋友', 'qq_official', emotion='低落')
        self.plugin._private_runtimes[session] = runtime
        for age in (179, 180):
            with self.subTest(age=age):
                runtime.emotion_updated = now - age
                self.llm_generate.reset_mock()
                self.llm_generate.side_effect = [SimpleNamespace(completion_text='{"decision":"speak","anchor":"钢琴"}'),
                                                 SimpleNamespace(completion_text='练得咋样啦')]
                with patch.object(self.main.time, 'monotonic', return_value=now):
                    result = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
                self.assertEqual(result['status'], 'preview')
                self.assertEqual(self.llm_generate.await_count, 2)
                for entry in self.llm_generate.await_args_list:
                    self.assertEqual('[对方最近情绪余温：低落]' in entry.kwargs['prompt'], age < 180)

    async def test_private_trigger_uses_private_prompt_context_and_segment_scope(self):
        from unittest.mock import AsyncMock, patch

        session = 'qq:FriendMessage:u1'
        self.plugin.proactive.store.mark_human_activity(
            session, user_id='u1', target_name='Alice', is_private=True, platform='qq_official',
        )
        self.conv.history = [{'role': 'user', 'content': '昨天练了爵士钢琴'}]
        self.plugin.config.update({
            'general': {'livingmemory_enabled': True},
            'proactive': {'prompt': '群聊冒泡指令', 'scout_provider_id': 'grok', 'use_live_feeds': True,
                          'use_recent_context': False, 'use_livingmemory': False},
            'private_chat': {'proactive_prompt': '私聊联系指令', 'proactive_use_live_feeds': False,
                             'proactive_use_recent_context': True, 'proactive_use_livingmemory': True},
            'segment': {'enabled': True, 'scope': 'group_only'},
        })
        with (patch.object(self.plugin, '_scout_x_topics', new_callable=AsyncMock) as scout,
              patch.object(self.plugin.feeds, 'fetch_candidates', new_callable=AsyncMock) as fetch,
              patch.object(self.plugin, '_livingmemory_recall_bundle',
                           return_value={'memories': ('喜欢即兴演奏',), 'profile': ''}) as recall):
            result = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
            scout.assert_not_called()
            fetch.assert_not_called()
            recall.assert_awaited_once_with(
                session, '与Alice近期聊过的小事\n昨天练了爵士钢琴', 5, user_id='u1', target_name='Alice',
                platform='qq_official', include_recent=True, include_profile=True, timeout=3.0,
            )

        self.assertEqual(result['status'], 'preview')
        self.assertTrue(result['is_private'])
        self.assertEqual((result['scout_status'], result['scout_items'], result['feed_items']), ('disabled', [], []))
        self.assertEqual(result['segments'], ['突然好想吃辣的\n\n晚上吃啥'])
        self.llm_generate.assert_awaited_once()
        model_call = self.llm_generate.await_args.kwargs
        self.assertIn('你是测试助手', model_call['system_prompt'])
        self.assertIn('私聊联系指令', model_call['system_prompt'])
        self.assertNotIn('群聊冒泡指令', model_call['system_prompt'])
        for text in ('一对一私聊（Alice）', '[近期私聊]\n昨天练了爵士钢琴', '[相关记忆]\n喜欢即兴演奏'):
            self.assertIn(text, model_call['prompt'])
        self.send_message.assert_not_awaited()

    async def test_forced_private_send_bypasses_pause_and_quiet_but_automatic_does_not(self):
        from unittest.mock import patch

        dt = datetime(2026, 12, 1, 18, 20)
        session = 'qq:FriendMessage:u1'
        self.plugin.proactive.store.mark_human_activity(
            session, now=(dt - timedelta(hours=3)).timestamp(), user_id='u1', is_private=True,
        )
        self.plugin.config.update({
            'private_chat': {'proactive_enabled': True, 'proactive_users': ['u1'],
                             'proactive_active_start_time': '10:00', 'proactive_active_end_time': '23:00',
                             'quiet_enabled': False, 'quiet_start_time': '18:00', 'quiet_end_time': '19:00'},
            'segment': {'enabled': False},
        })

        with (patch('astrbot_plugin_hsi_group_chat.core.proactive.time', return_value=dt.timestamp()),
              patch.object(self.main, 'datetime', wraps=datetime) as clock):
            clock.now.return_value = dt
            for reason in ('paused', 'quiet_hours'):
                with self.subTest(reason=reason):
                    self.plugin.private_action(session, 'pause' if reason == 'paused' else 'resume')
                    self.plugin.config.update({'private_chat': {'quiet_enabled': reason == 'quiet_hours'}})
                    self.llm_generate.reset_mock()
                    self.send_message.reset_mock()
                    self.assertEqual(await self.plugin.trigger_proactive(session, force=False),
                                     {'skipped': True, 'reason': reason})
                    self.llm_generate.assert_not_awaited()
                    self.send_message.assert_not_awaited()

                    response = await self.call('POST', 'proactive/trigger',
                                               {'session': session, 'dry_run': False, 'force': True})
                    self.assertEqual(response['result']['status'], 'sent')
                    self.llm_generate.assert_awaited_once()
                    self.send_message.assert_awaited_once()

    async def test_scout_responses_api_then_main_model_and_cache(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot_plugin_hsi_group_chat.core.topic_feeds import FeedItem

        session = 'qq:GroupMessage:g1'
        self.plugin.proactive.store.mark_human_activity(session, group_id='g1')
        settings = self.plugin.config.update({'proactive': {'scout_provider_id': 'grok', 'use_live_feeds': True}})['proactive']
        self.assertEqual(settings['feed_sources'], ['bilibili', 'tieba', 'zhihu'])
        self.assertFalse(settings['scout_include_x'])
        self.plugin.feeds.fetch_candidates = AsyncMock(return_value=[FeedItem('贴吧热议', '备用游戏话题')])
        create = AsyncMock(return_value=SimpleNamespace(output_text='- [B站] 抽象新梗 —— 群友整活'))
        self.context.get_provider_by_id = Mock(return_value=SimpleNamespace(
            client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            meta=lambda: SimpleNamespace(model='grok-model'),
        ))
        payload = {'session': session, 'dry_run': True, 'force': True}
        result = (await self.call('POST', 'proactive/trigger', payload))['result']
        self.assertEqual((result['status'], result['scout_status']), ('preview', 'ok'))
        self.assertEqual(result['scout_items'], ['[B站] 抽象新梗 —— 群友整活'])
        create.assert_awaited_once()
        create_kwargs = create.await_args.kwargs
        self.assertEqual(create_kwargs['model'], 'grok-model')
        self.assertEqual(create_kwargs['tools'], [{'type': 'web_search'}])
        self.assertTrue(create_kwargs['input'].startswith('今天是 '))
        self.assertIn(settings['scout_prompt'].strip(), create_kwargs['input'])
        self.assertIn('当前无需检索 X (Twitter)，请聚焦上述全网平台与媒体。', create_kwargs['input'])
        self.llm_generate.assert_awaited_once()
        model_call = self.llm_generate.await_args.kwargs
        self.assertEqual(model_call['chat_provider_id'], 'main_p')
        self.assertIn('你是测试助手', model_call['system_prompt'])
        self.assertLess(model_call['prompt'].index('抽象新梗'), model_call['prompt'].index('备用游戏话题'))
        await self.call('POST', 'proactive/trigger', payload)
        create.assert_awaited_once()
        await self.plugin._scout_x_topics(settings, force_refresh=True)
        self.assertEqual(create.await_count, 2)
        self.send_message.assert_not_awaited()

    async def test_scout_tool_failure_falls_back_without_injecting_offline_output(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        session = 'qq:GroupMessage:g1'
        self.plugin.proactive.store.mark_human_activity(session, group_id='g1')
        settings = self.plugin.config.update({'proactive': {'scout_provider_id': 'grok', 'scout_include_x': True}})['proactive']
        create = AsyncMock(side_effect=RuntimeError('x_search unsupported'))
        self.context.get_provider_by_id = Mock(return_value=SimpleNamespace(
            client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            meta=lambda: SimpleNamespace(model='grok-model'),
        ))
        self.llm_generate.side_effect = [SimpleNamespace(completion_text='抱歉，无法联网搜索 X'),
                                         SimpleNamespace(completion_text='上号不')]
        result = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
        self.assertEqual((result['status'], result['scout_status'], result['scout_items']), ('preview', 'offline_or_empty', []))
        self.assertEqual(create.await_count, 2)
        self.assertEqual([c.kwargs['tools'] for c in create.await_args_list],
                         [[{'type': 'x_search'}], [{'type': 'web_search'}]])
        scout_call, main_call = [call.kwargs for call in self.llm_generate.await_args_list]
        self.assertEqual(scout_call['chat_provider_id'], 'grok')
        self.assertIn(settings['scout_prompt'].strip(), scout_call['prompt'])
        self.assertIn('、X (Twitter)', scout_call['prompt'])
        self.assertEqual(main_call['chat_provider_id'], 'main_p')
        self.assertNotIn('无法联网', main_call['prompt'])
        self.assertNotIn('[实时冲浪素材', main_call['prompt'])

    async def test_scout_web_search_for_non_grok_and_preamble_stripping(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot_plugin_hsi_group_chat.core.proactive import parse_scout_items

        self.assertEqual(
            parse_scout_items('好的，以下是我为您搜索到的内容：\n- [X热议] GTA6拉票 —— 玩家整活\n- [X热议] 不破凑新衣 —— 粉丝狂喜'),
            ['[X热议] GTA6拉票 —— 玩家整活', '[X热议] 不破凑新衣 —— 粉丝狂喜'],
        )

        settings = self.plugin.config.update({'proactive': {'scout_provider_id': 'gpt', 'scout_include_x': True}})['proactive']
        resp = SimpleNamespace(
            output_text='我先帮你搜一下\n好的，搜索结果如下：\n- [X热议] 抽象新梗 —— 全网转发',
            output=[
                SimpleNamespace(type='message', content=[SimpleNamespace(text='我先帮你搜一下')]),
                SimpleNamespace(type='web_search_call', status='completed'),
                SimpleNamespace(type='message', content=[SimpleNamespace(text='好的，搜索结果如下：\n- [X热议] 抽象新梗 —— 全网转发')]),
            ],
        )
        create = AsyncMock(return_value=resp)
        self.context.get_provider_by_id = Mock(return_value=SimpleNamespace(
            client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            meta=lambda: SimpleNamespace(model='gpt-6.1-terra'),
        ))
        items, status = await self.plugin._scout_x_topics(settings, force_refresh=True)
        self.assertEqual((status, items), ('ok', ['[X热议] 抽象新梗 —— 全网转发']))
        create.assert_awaited_once()
        self.assertEqual(create.await_args.kwargs['tools'], [{'type': 'web_search'}])

    async def test_scout_cache_updates_when_tools_sources_or_filters_change(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        self.context.get_provider_by_id = Mock()
        create = AsyncMock(side_effect=[
            SimpleNamespace(output_text='- [B站] 原始搜索'),
            RuntimeError('x_search unavailable'), SimpleNamespace(output_text='- [B站] X 搜索回退'),
            SimpleNamespace(output_text='- [知乎] 新平台搜索'),
            SimpleNamespace(output_text='- [X热议] 仅 X 搜索'),
            SimpleNamespace(output_text='- [X热议] 电竞话题\n- [X热议] 其他话题'),
        ])
        self.context.get_provider_by_id.return_value = SimpleNamespace(
            client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            meta=lambda: SimpleNamespace(model='grok-model'),
        )
        settings = dict(self.plugin.config.data['proactive'], scout_provider_id='grok', scout_sources=['B站'],
                        scout_include_x=False, scout_enable_x_search=False, feed_exclude_keywords=[])
        self.assertEqual(await self.plugin._scout_x_topics(settings), (['[B站] 原始搜索'], 'ok'))
        self.assertEqual(await self.plugin._scout_x_topics(settings), (['[B站] 原始搜索'], 'ok'))
        create.assert_awaited_once()
        settings['scout_include_x'] = True
        self.assertEqual(await self.plugin._scout_x_topics(settings), (['[B站] X 搜索回退'], 'ok'))
        settings['scout_sources'] = ['知乎']
        self.assertEqual(await self.plugin._scout_x_topics(settings), (['[知乎] 新平台搜索'], 'ok'))
        self.assertIn('重点平台/媒体：知乎、X (Twitter)', create.await_args.kwargs['input'])
        settings['scout_enable_web_search'] = False
        self.assertEqual(await self.plugin._scout_x_topics(settings), (['[X热议] 仅 X 搜索'], 'ok'))
        settings['feed_exclude_keywords'] = ['电竞']
        self.assertEqual(await self.plugin._scout_x_topics(settings), (['[X热议] 其他话题'], 'ok'))
        self.assertEqual([entry.kwargs['tools'][0]['type'] for entry in create.await_args_list],
                         ['web_search', 'x_search', 'web_search', 'x_search', 'x_search', 'x_search'])
        settings['scout_include_x'] = False
        self.llm_generate.return_value = SimpleNamespace(completion_text='- 普通调用素材')
        self.assertEqual(await self.plugin._scout_x_topics(settings), (['[全网热议] 普通调用素材'], 'ok'))
        self.assertEqual(create.await_count, 6)
        self.llm_generate.assert_awaited_once()

    async def test_scout_replaces_feeds_on_hit_and_falls_back_on_empty(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot_plugin_hsi_group_chat.core.topic_feeds import FeedItem

        session = 'qq:GroupMessage:g1'
        self.plugin.proactive.store.mark_human_activity(session, group_id='g1')
        self.plugin.config.update({'proactive': {'scout_provider_id': 'gpt', 'scout_replace_live_feeds': True,
                                               'use_live_feeds': True, 'feed_exclude_keywords': ['电竞']}})
        create = AsyncMock(side_effect=[SimpleNamespace(output_text='- [B站] 有趣新番'),
                                        SimpleNamespace(output_text='- [X热议] 电竞访谈')])
        self.context.get_provider_by_id = Mock(return_value=SimpleNamespace(
            client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            meta=lambda: SimpleNamespace(model='gpt-test'),
        ))
        fetch = self.plugin.feeds.fetch_candidates = AsyncMock(return_value=[FeedItem('贴吧热议', '备用热榜话题')])
        hit = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
        self.assertEqual((hit['scout_status'], hit['feed_items']), ('ok', []))
        self.assertIn('[B站] 有趣新番', self.llm_generate.await_args.kwargs['prompt'])
        fetch.assert_not_awaited()
        self.plugin.config.update({'proactive': {'scout_sources': ['知乎']}})
        miss = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
        self.assertEqual((miss['scout_status'], miss['feed_items']), ('offline_or_empty', ['[贴吧热议] 备用热榜话题']))
        self.assertNotIn('电竞访谈', self.llm_generate.await_args.kwargs['prompt'])
        self.assertIn('[贴吧热议] 备用热榜话题', self.llm_generate.await_args.kwargs['prompt'])
        fetch.assert_awaited_once()
        self.assertEqual(fetch.await_args.kwargs['exclude_keywords'], ['电竞'])

    async def test_topic_feeds_parsers_filter_and_prompt_injection(self):
        from astrbot_plugin_hsi_group_chat.core.topic_feeds import (
            FeedItem, TopicFeedFetcher, format_feed_items, is_casual_topic,
            parse_bilibili, parse_rss_xml, parse_tieba, parse_zhihu,
        )

        self.assertEqual([i.title for i in parse_bilibili({'list': [{'show_name': '原神新版本'}]})], ['原神新版本'])
        self.assertEqual(
            [(i.title, i.summary) for i in parse_tieba({'data': {'bang_topic': {'topic_list': [{'topic_name': 'GTA6更新', 'topic_desc': '修了一堆bug'}]}}})],
            [('GTA6更新', '修了一堆bug')],
        )
        self.assertEqual(
            [i.title for i in parse_zhihu({'data': [{'target': {'title': '为什么猫喜欢纸箱', 'excerpt': '安全感'}}]})],
            ['为什么猫喜欢纸箱'],
        )
        rss = '<rss><channel><title>X博主</title><item><title>抽象新梗</title><description>&lt;p&gt;笑死了&lt;/p&gt;</description></item></channel></rss>'
        atom = '<feed xmlns="http://www.w3.org/2005/Atom"><title>ACG资讯</title><entry><title>新番定档</title><summary>十月开播</summary></entry></feed>'
        self.assertEqual([(i.source, i.title, i.summary) for i in parse_rss_xml(rss)], [('X博主', '抽象新梗', '笑死了')])
        self.assertEqual([(i.source, i.title, i.summary) for i in parse_rss_xml(atom)], [('ACG资讯', '新番定档', '十月开播')])
        self.assertFalse(is_casual_topic('某某领导人出席外交部会议'))
        self.assertTrue(is_casual_topic('GTA6重大更新来了', '修了一堆bug'))

        formatted = format_feed_items([FeedItem('贴吧热议', 'GTA6更新', '修了一堆bug')])
        self.assertEqual(formatted, ['[贴吧热议] GTA6更新 —— 修了一堆bug'])
        cfg = Config().data['proactive']
        _, user_prompt = build_proactive_prompt(cfg, feed_items=formatted, topic_hint='搬屎吐槽')
        self.assertIn('[实时冲浪素材', user_prompt)
        self.assertIn('宁缺毋滥', user_prompt)
        self.assertIn('GTA6更新', user_prompt)

        # Verify fetcher round-robin, exclude_keywords, and prefer_keywords priority without network
        fetcher = TopicFeedFetcher()
        fetcher._cache['builtin:bilibili'] = (1e18, [
            FeedItem('B站热搜', '旧标题'),
            FeedItem('B站热搜', '某明星官宣恋情'),
            FeedItem('B站热搜', '普通路人日常'),
            FeedItem('B站热搜', '原神新版本整活'),
        ])
        fetcher._cache['builtin:tieba'] = (1e18, [FeedItem('贴吧热议', '离谱操作'), FeedItem('贴吧热议', '外交部声明')])
        picked = await fetcher.fetch_candidates(
            ['bilibili', 'tieba'], [], limit=2, exclude_titles=['旧标题'],
            prefer_keywords=['原神', '离谱'], exclude_keywords=['官宣', '恋情'],
        )
        self.assertEqual([item.title for item in picked], ['原神新版本整活', '离谱操作'])

    async def test_group_and_private_quotas_and_record_caps_are_isolated(self):
        store = self.plugin.proactive.store
        now_dt = datetime(2026, 12, 2, 14, 0)
        group_session = 'qq:GroupMessage:g1'
        private_session = 'qq:FriendMessage:u1'
        store.mark_human_activity(group_session, now=now_dt.timestamp() - 7200, group_id='g1', is_private=False)
        store.mark_human_activity(private_session, now=now_dt.timestamp() - 7200, user_id='u1', is_private=True)

        store.record_result(private_session, content='私聊1', topic_hint='随口', status='sent',
                            dt=now_dt, is_private=True, opener_kind='casual_ping')
        for idx in range(35):
            store.record_result(group_session, content=f'群预览{idx}', topic_hint='热搜', status='preview',
                                dt=now_dt, is_private=False)
        for idx in range(15):
            store.record_result(private_session, content=f'私聊预览{idx}', topic_hint='随口', status='preview',
                                dt=now_dt, is_private=True)
        snapshot = self.plugin.proactive.snapshot(self.plugin.config.data['proactive'], dt=now_dt,
                                                  private_config=self.plugin.config.data['private_chat'])
        self.assertEqual(snapshot['group_today_total'], 0)
        self.assertEqual(snapshot['private_today_total'], 1)
        self.assertEqual(snapshot['today_total'], 1)
        group_records = [r for r in snapshot['records'] if not r.get('is_private')]
        private_records = [r for r in snapshot['records'] if r.get('is_private')]
        self.assertEqual([r['content'] for r in group_records], [f'群预览{i}' for i in range(25, 35)])
        self.assertEqual([r['content'] for r in private_records], [f'私聊预览{i}' for i in range(5, 15)])

    async def test_private_proactive_only_injects_live_feeds_for_live_share_opener(self):
        from unittest.mock import AsyncMock, patch

        from astrbot_plugin_hsi_group_chat.core.topic_feeds import FeedItem

        session = 'qq:FriendMessage:u1'
        self.plugin.proactive.store.mark_human_activity(session, user_id='u1', target_name='Alice',
                                                        is_private=True, platform='qq_official')
        self.plugin.config.update({
            'private_chat': {'proactive_enabled': True, 'proactive_users': ['u1'], 'proactive_use_live_feeds': True},
            'proactive': {'use_live_feeds': True},
            'segment': {'enabled': False},
        })
        feeds = [FeedItem('贴吧热议', '灭霸玩瓷娃娃', '十年老帖考古')]
        with (patch.object(self.plugin.feeds, 'fetch_candidates', AsyncMock(return_value=feeds)),
              patch.object(self.plugin, '_livingmemory_recall_bundle',
                           AsyncMock(return_value={'memories': ('昨天说想吃火锅',), 'profile': ''})),
              patch.object(self.main, 'pick_private_opener', return_value=('memory_checkin', '自然想起记忆'))):
            non_share = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
        self.assertEqual(non_share['opener_kind'], 'memory_checkin')
        self.assertEqual(non_share['feed_items'], [])
        self.assertNotIn('[顺手刷到的素材]', self.llm_generate.await_args.kwargs['prompt'])
        self.assertNotIn('灭霸玩瓷娃娃', self.llm_generate.await_args.kwargs['prompt'])

        with (patch.object(self.plugin.feeds, 'fetch_candidates', AsyncMock(return_value=feeds)),
              patch.object(self.plugin, '_livingmemory_recall_bundle',
                           AsyncMock(return_value={'memories': ('昨天说想吃火锅',), 'profile': ''})),
              patch.object(self.main, 'pick_private_opener', return_value=('live_share', '顺手分享梗'))):
            share = await self.plugin.trigger_proactive(session, dry_run=True, force=True)
        self.assertEqual(share['opener_kind'], 'live_share')
        self.assertEqual(len(share['feed_items']), 1)
        self.assertIn('[顺手刷到的素材]', self.llm_generate.await_args.kwargs['prompt'])
        self.assertIn('灭霸玩瓷娃娃', self.llm_generate.await_args.kwargs['prompt'])
