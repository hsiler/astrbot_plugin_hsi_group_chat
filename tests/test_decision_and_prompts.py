import tempfile
import time
import unittest
from types import SimpleNamespace

from astrbot_plugin_hsi_group_chat.core.alias_manager import AliasManager
from astrbot_plugin_hsi_group_chat.core.config import Config
from astrbot_plugin_hsi_group_chat.core.context_store import ChatMessage, ContextStore, TurnItem
from astrbot_plugin_hsi_group_chat.core.decision_ai import DecisionAI, build_decision_prompt, parse_decision
from astrbot_plugin_hsi_group_chat.core.reply_bridge import build_group_prompt, preview_reply_prompt


class DecisionAndPromptTests(unittest.TestCase):
    def test_decision_tolerates_common_small_model_output(self):
        for raw, expected in (
            ('<think>先说 no，再判断</think>\nYes.', True),
            ('YES', True),
            ('是。', True),
            ('回复', True),
            ('<think>先说 yes</think>\n否', False),
            ('答案：No.', False),
            ('```text\nyes\n```', True),
            ('不回复', False),
            ('yesterday', None),
            ('<think>yes', None),
            ('', None),
        ):
            with self.subTest(raw=raw, expected=expected):
                self.assertIs(parse_decision(raw), expected)

    def test_compact_decision_prompt_and_bias(self):
        for bias, hint in (
            ('aggressive', '不确定时优先输出 yes。'),
            ('balanced', ''),
            ('cautious', '不确定时优先输出 no。'),
        ):
            with self.subTest(bias=bias, hint=hint):
                config = Config({'rhythm': {'decision_bias': bias, 'decision_context_limit': 1}}).data
                static = config['prompts']['decision_prompt']
                self.assertTrue(160 <= len(static) <= 320)
                prompt = build_decision_prompt(
                    config, ['较旧的记录', '近期的一条'], '最后一条',
                    interest_hits=('游戏',), fatigue_level='heavy', streak=7, recent=(True, False),
                    latest_speaker='Alice(Alice_01)', dialogue_cue='[对话线索] 示例线索',
                )
                if hint:
                    self.assertIn(hint, prompt)
                else:
                    self.assertNotIn('不确定时优先', prompt)
                self.assertNotIn('{bias_hint}', prompt)
                self.assertNotIn('较旧的记录', prompt)
                self.assertIn('[近期群聊]\n近期的一条', prompt)
                self.assertTrue(prompt.endswith('[最新发言]\n发言人：Alice(Alice_01)\n最后一条\n\n[对话线索] 示例线索'))
                self.assertTrue('游戏' in prompt and '连续回复 7 轮' in prompt)
                self.assertNotIn('[近期判断]', prompt)

    def test_reply_preview_prefix_and_dynamic_hints(self):
        config = Config().data
        static = config['prompts']['reply_prompt']
        self.assertTrue(160 <= len(static) <= 320)
        self.assertEqual(preview_reply_prompt(config), static)
        preview = preview_reply_prompt(config, '已有的人设', emotion='开心', note='群主\n朋友', closing=True)
        self.assertTrue(preview.startswith(static + '\n\n已有的人设'))
        self.assertEqual(preview.splitlines()[-3:], ['[当前氛围情绪：开心]', '[对象备注：群主 朋友]', '[已连聊多轮，可自然收尾]'])
        self.assertEqual(
            build_group_prompt(['第一条'], ['第二条', '第三条'], latest_speaker='Bob(Bob_02)', dialogue_cue='[对话线索] 提示'),
            '[近期群聊]\n第一条\n\n[最新发言]\n发言人：Bob(Bob_02)\n第二条\n第三条\n\n[对话线索] 提示',
        )

    def test_turn_grouping_quote_sender_and_dialogue_cues(self):
        with tempfile.TemporaryDirectory() as directory:
            aliases = AliasManager(directory)
            aliases.upsert_alias(user_id='uA', alias='Alice', nicknames=['Alice_01'])
            aliases.upsert_alias(user_id='uB', alias='Bob', nicknames=['Bob_02'])
            store = ContextStore(aliases, None)
            stamp = time.mktime((2026, 12, 1, 8, 50, 0, -1, -1, -1))
            cfg = {'cache_ttl': 1800, 'cache_limit': 80}

            # Same-speaker burst + next speaker attribution separation
            m1 = ChatMessage('uA', 'Alice_01', '今天运气太差了', stamp, bot_id='bot', arrival_seq=1, message_id='m1')
            m2 = ChatMessage('uA', 'Alice_01', '刚打排位又输了', stamp + 5, bot_id='bot', arrival_seq=2, message_id='m2')
            m3 = ChatMessage('uB', 'Bob_02', '你中午吃了什么', stamp + 10, bot_id='bot', arrival_seq=3, message_id='m3')
            for msg in (m1, m2, m3):
                store.add('s1', msg, cfg, stamp)

            turns_a = [store.to_turn(m1, 'g1', session='s1'), store.to_turn(m2, 'g1', session='s1')]
            turn_b = store.to_turn(m3, 'g1', session='s1')
            blocks = store.format_turns([*turns_a, turn_b])
            self.assertEqual(len(blocks), 2)
            self.assertEqual(blocks[0], '08:50 Alice(Alice_01) 说：\n  - 今天运气太差了\n  - 刚打排位又输了')
            self.assertEqual(blocks[1], '08:50 Bob(Bob_02) 说：\n  - 你中午吃了什么')

            # Second-person after another human without bot participation produces addressee cue
            cue = store.infer_dialogue_cue(turns_a, [turn_b])
            self.assertIn('[对话线索]', cue)
            self.assertIn('Alice(Alice_01)', cue)

            # Quote sender resolution by reply_to_id and by quote text fallback (including quoting assistant)
            reply_by_id = ChatMessage(
                'uB', 'Bob_02', '真的假的 [引用消息：刚打排位又输了]', stamp + 15,
                bot_id='bot', arrival_seq=4, message_id='m4', reply_to_id='m2', reply_to_text='刚打排位又输了',
            )
            t_reply = store.to_turn(reply_by_id, 'g1', session='s1')
            self.assertEqual(t_reply.reply_target, 'Alice(Alice_01)')
            self.assertEqual(
                store.format_turns([t_reply])[0],
                '08:50 Bob(Bob_02) 回复 Alice(Alice_01)「刚打排位又输了」：\n  - 真的假的',
            )
            self.assertIn('正在回复 Alice(Alice_01)', store.infer_dialogue_cue(turns_a, [t_reply]))

            conv = SimpleNamespace(history=[{'role': 'assistant', 'content': '我昨晚熬夜写代码了'}])
            reply_bot = ChatMessage(
                'uB', 'Bob_02', '别熬太晚 [引用消息：我昨晚熬夜写代码了]', stamp + 20,
                bot_id='bot', arrival_seq=5, message_id='m5', reply_to_text='我昨晚熬夜写代码了',
            )
            t_reply_bot = store.to_turn(reply_bot, 'g1', session='s1', conversation=conv)
            self.assertEqual(t_reply_bot.reply_target, '你')
            self.assertEqual(store.infer_dialogue_cue(turns_a, [t_reply_bot]), '')

            # @Mentioning another human sets addressee and cue; @Bot suppresses cue
            at_other = ChatMessage('uB', 'Bob_02', '[At:uA] 你吃啥了', stamp + 25, bot_id='bot', arrival_seq=6, message_id='m6')
            t_at_other = store.to_turn(at_other, 'g1', session='s1')
            self.assertEqual(t_at_other.addressee, 'Alice(Alice_01)')
            self.assertIn('对 Alice(Alice_01) 说：', store.format_turns([t_at_other])[0])
            self.assertIn('明确 @了 Alice(Alice_01)', store.infer_dialogue_cue([], [t_at_other]))

            at_bot = ChatMessage('uB', 'Bob_02', '[At:bot] 你吃啥了', stamp + 30, bot_id='bot', arrival_seq=7, message_id='m7')
            t_at_bot = store.to_turn(at_bot, 'g1', session='s1')
            self.assertEqual(store.infer_dialogue_cue(turns_a, [t_at_bot]), '')

            # If bot spoke right before, do not emit two-party exclusion cue
            bot_turn = TurnItem('assistant', '', '你', '我也输了一把', stamp + 8)
            self.assertEqual(store.infer_dialogue_cue([*turns_a, bot_turn], [turn_b]), '')

            # Stale turns (>10 min ago) do not count as an ongoing two-person exchange
            stale_turn = TurnItem('user', 'uB', 'Bob(Bob_02)', '周末去哪玩啊', stamp + 900)
            self.assertEqual(store.infer_dialogue_cue([*turns_a, turn_b], [stale_turn]), '')

            # #4 remember_bot enables synchronous resolution without DB conversation lookup
            store.remember_bot('s1', '今天天气真不错')
            self.assertEqual(store.resolve_reply_sender('s1', reply_to_text='今天天气真不错', group_id='g1'), '你')

    def test_dropped_count_and_time_gap_cross_day_dividers(self):
        with tempfile.TemporaryDirectory() as directory:
            aliases = AliasManager(directory)
            aliases.upsert_alias(user_id='uA', alias='Alice', nicknames=['Alice_01'])
            store = ContextStore(aliases, None)
            base = time.mktime((2026, 12, 1, 9, 0, 0, -1, -1, -1))
            # #6 effective limit respects reply_context_limit and tracks dropped count
            for i in range(5):
                store.add('s1', ChatMessage('uA', 'Alice_01', f'm{i}', base + i, arrival_seq=i + 1),
                          {'cache_ttl': 1800, 'cache_limit': 2, 'reply_context_limit': 3}, base + i)
            self.assertEqual(len(store.pending('s1', {'cache_ttl': 1800, 'cache_limit': 2, 'reply_context_limit': 3}, base + 5)), 3)
            self.assertEqual(store.dropped_count('s1'), 2)
            store.clear('s1')
            self.assertEqual(store.dropped_count('s1'), 0)

            # #7 time-gap dividers (40 min, 2 hours, cross-day)
            t1 = TurnItem('user', 'uA', 'Alice(Alice_01)', '早安', base)
            t2 = TurnItem('user', 'uA', 'Alice(Alice_01)', '快十点了', base + 40 * 60)
            t3 = TurnItem('user', 'uA', 'Alice(Alice_01)', '中午了', base + 160 * 60)
            next_day = time.mktime((2026, 12, 2, 8, 30, 0, -1, -1, -1))
            t4 = TurnItem('user', 'uA', 'Alice(Alice_01)', '第二天早上', next_day)
            blocks = store.format_turns([t1, t2, t3, t4])
            self.assertIn('—— 约 40 分钟后 ——', blocks)
            self.assertIn('—— 约 2 小时后 ——', blocks)
            self.assertIn('—— 跨天（12-02） ——', blocks)
            self.assertTrue(blocks[-1].startswith('12-02 08:30 Alice(Alice_01) 说：'))

    def test_short_cross_day_gap_starts_dated_turn_without_a_divider(self):
        before = time.mktime((2026, 12, 1, 23, 59, 55, -1, -1, -1))
        first = TurnItem('user', 'a', '甲', '旧日', before)
        next_day = TurnItem('user', 'a', '甲', '新日', before + 10)
        following = TurnItem('user', 'a', '甲', '继续', before + 20)
        expected = ['23:59 甲 说：\n  - 旧日', '12-02 00:00 甲 说：\n  - 新日\n  - 继续']
        self.assertEqual(ContextStore.format_turns([first, next_day, following]), expected)
        self.assertEqual(ContextStore.format_turns([next_day, following], previous_timestamp=before), expected[1:])

    def test_decision_trace_cache_keeps_latest_fifty(self):
        decision = DecisionAI(None)
        for index in range(55):
            trace = decision.start('g1', f'消息 {index}', 'eligible')
            trace.outcome = 'decision_no'
        rows = decision.snapshot()
        self.assertEqual(len(rows), 50)
        self.assertTrue(rows[0]['message'] == '消息 54' and rows[-1]['message'] == '消息 5')
        self.assertTrue(all((row['outcome'] == 'decision_no' and row['group_id'] == 'g1' for row in rows)))
        rows[0]['outcome'] = '修改快照'
        self.assertEqual(decision.snapshot()[0]['outcome'], 'decision_no')
