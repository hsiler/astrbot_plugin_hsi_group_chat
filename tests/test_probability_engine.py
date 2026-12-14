import unittest

from astrbot_plugin_hsi_group_chat.core.config import Config
from astrbot_plugin_hsi_group_chat.core.probability_engine import ProbabilityBreakdown, ProbabilityEngine, RhythmState


class ProbabilityEngineTests(unittest.TestCase):
    def setUp(self):
        self.rhythm = Config().data['rhythm']

    def test_quality_interest_and_probability_clamp(self):
        rhythm = self.rhythm
        rhythm.update(base_probability=0.03, interest_words=['Python'])
        engine, state = ProbabilityEngine(), RhythmState()
        question = engine.evaluate(state, '你们怎么学 python？', 100, rhythm)
        self.assertTrue(isinstance(question, ProbabilityBreakdown))
        self.assertAlmostEqual(question.quality, rhythm['question_boost'])
        self.assertEqual(question.interest_hits, ('Python',))
        self.assertAlmostEqual(question.interest, rhythm['interest_boost'])
        self.assertAlmostEqual(question.content, rhythm['content_boost'])
        self.assertAlmostEqual(question.idle, rhythm['idle_boost'])
        self.assertAlmostEqual(
            question.probability,
            question.base + question.quality + question.interest + question.content + question.idle,
        )
        water = engine.evaluate(state, '嗯', 100, rhythm)
        self.assertEqual(water.quality, -rhythm['water_penalty'])
        self.assertEqual(water.content, 0.0)
        self.assertEqual(water.idle, 0.0)
        self.assertEqual(water.probability, 0.0)
        rhythm['interest_boost'] = 2.0
        self.assertEqual(engine.evaluate(state, 'Python', 100, rhythm).probability, 1.0)
        self.assertEqual(engine.evaluate(state, 'Python', 100, rhythm, multiplier=0).probability, 0.0)

    def test_after_reply_boost_expires_after_configured_turns(self):
        rhythm = self.rhythm
        rhythm.update(after_reply_turns=2, density_enabled=False)
        engine, state = ProbabilityEngine(), RhythmState()
        engine.sent(state, 100, rhythm)
        for expected_turns in (2, 1):
            result = engine.evaluate(state, '正常的长消息', 101, rhythm)
            self.assertEqual(result.after_turns_left, expected_turns)
            self.assertAlmostEqual(result.probability, rhythm['after_reply_probability'] + rhythm['content_boost'])
            engine.advance(state, result)
        self.assertEqual(engine.evaluate(state, '', 102, rhythm).probability, rhythm['base_probability'])
        # After idle_boost_minutes without replying, substantive chatter gets idle_boost.
        reheated = engine.evaluate(state, '今天外面应该一直都会很热吧', 100 + rhythm['idle_boost_minutes'] * 60, rhythm)
        self.assertAlmostEqual(reheated.idle, rhythm['idle_boost'])
        self.assertAlmostEqual(reheated.content, rhythm['content_boost'])

        # Two-stage hold (10m flat at 90%) + linear decay (20m from 90% down to 20% base) -> expires at 30m
        decay_cfg = dict(
            rhythm, base_probability=0.2, after_reply_probability=0.9, after_reply_minutes=10.0,
            after_reply_decay_minutes=20.0, after_reply_turns=5, fatigue_enabled=False,
            density_enabled=False, quality_enabled=False, content_boost=0.0, idle_boost=0.0,
        )
        decay_state = RhythmState()
        engine.sent(decay_state, 1000.0, decay_cfg)
        self.assertAlmostEqual(engine.evaluate(decay_state, 'hi', 1000.0, decay_cfg).probability, 0.9)
        self.assertAlmostEqual(engine.evaluate(decay_state, 'hi', 1000.0 + 600.0, decay_cfg).probability, 0.9)
        self.assertAlmostEqual(engine.evaluate(decay_state, 'hi', 1000.0 + 1200.0, decay_cfg).probability, 0.55)
        expired = engine.evaluate(decay_state, 'hi', 1000.0 + 1800.0, decay_cfg)
        self.assertEqual(expired.after_turns_left, 0)
        self.assertAlmostEqual(expired.probability, 0.2)

        # Extended after_reply_window (e.g. 1800s hold after proactive group send) outlives fatigue_reset_seconds
        proactive_state = RhythmState()
        engine.sent(proactive_state, 100, rhythm, after_reply_window=1800.0)
        later = 100 + rhythm['fatigue_reset_seconds'] + 300
        engine.observe(proactive_state, later, rhythm)
        boosted = engine.evaluate(proactive_state, '什么瓜？', later, rhythm)
        self.assertEqual(proactive_state.streak, 0)
        self.assertEqual(boosted.after_turns_left, rhythm['after_reply_turns'])
        self.assertAlmostEqual(boosted.probability, rhythm['after_reply_probability'] + rhythm['question_boost'])

    def test_density_sliding_window_and_hard_cap(self):
        rhythm = self.rhythm
        rhythm.update(density_window=10, density_max_replies=4, density_soft_ratio=0.5, fatigue_enabled=False)
        engine, state = ProbabilityEngine(), RhythmState()
        for now in (100, 101):
            engine.sent(state, now, rhythm)
        self.assertEqual(engine.evaluate(state, '', 101, rhythm).density_factor, 1)
        engine.sent(state, 102, rhythm)
        soft = engine.evaluate(state, '', 102, rhythm)
        self.assertEqual(soft.density_count, 3)
        self.assertAlmostEqual(soft.density_factor, 0.5)
        engine.sent(state, 103, rhythm)
        hard = engine.evaluate(state, '', 103, rhythm, strong=True)
        self.assertEqual((hard.density_count, hard.blocked, hard.probability), (4, 'density_cap', 0.0))
        reopened = engine.evaluate(state, '', 110, rhythm)
        self.assertTrue(reopened.density_count == 3 and reopened.blocked is None)
        self.assertEqual(engine.evaluate(state, '', 113, rhythm).density_count, 0)

    def test_fatigue_levels_and_expiration(self):
        rhythm = self.rhythm
        rhythm.update(density_enabled=False, fatigue_reset_seconds=20)
        engine, state = ProbabilityEngine(), RhythmState()
        thresholds = {rhythm[f'fatigue_{level}']: level for level in ('light', 'medium', 'heavy')}
        for turn in range(1, max(thresholds) + 1):
            engine.sent(state, 100 + turn, rhythm)
            if turn in thresholds:
                expected = thresholds[turn]
                result = engine.evaluate(state, '', 100 + turn, rhythm)
                self.assertEqual((result.fatigue_level, result.fatigue_streak), (expected, turn))
                self.assertEqual(result.fatigue_penalty, rhythm[f'fatigue_{expected}_penalty'])
        later = engine.evaluate(state, '', 100 + max(thresholds) + rhythm['fatigue_reset_seconds'], rhythm)
        self.assertEqual((later.fatigue_level, later.fatigue_streak), ('none', 0))
        total_seconds = (rhythm['after_reply_minutes'] + rhythm['after_reply_decay_minutes']) * 60
        after_window_end = engine.evaluate(state, '', 100 + max(thresholds) + total_seconds, rhythm)
        self.assertEqual(after_window_end.after_turns_left, 0)

    def test_silence_state_can_exit_by_budget_timeout_or_reply(self):
        rhythm = self.rhythm
        for exit_mode in (
            'messages',
            'time',
            'reply',
        ):
            with self.subTest(exit_mode=exit_mode):
                rhythm.update(silence_after=2, silence_messages=2, silence_seconds=10, candidate_cooldown=0)
                engine, state = ProbabilityEngine(), RhythmState()
                engine.decision(state, 100, rhythm, False)
                self.assertIs(engine.evaluate(state, '', 100, rhythm).blocked, None)
                engine.decision(state, 101, rhythm, False)
                quiet = engine.evaluate(state, '', 102, rhythm)
                self.assertEqual((quiet.blocked, quiet.silence_seconds, quiet.silence_messages), ('silence', 9, 2))
                self.assertEqual(engine.evaluate(state, '', 102, rhythm, strong=True).probability, 1)
                if exit_mode == 'messages':
                    engine.advance(state, quiet)
                    remaining = engine.evaluate(state, '', 103, rhythm)
                    self.assertEqual(remaining.silence_messages, 1)
                    engine.advance(state, remaining)
                elif exit_mode == 'reply':
                    engine.sent(state, 103, rhythm)
                now = 111 if exit_mode == 'time' else 104
                self.assertIs(engine.evaluate(state, '', now, rhythm).blocked, None)

    def test_frequency_adjusts_from_local_window_counts(self):
        rhythm = self.rhythm
        for replies, expected_factor in (
            (0, 1.2),
            (2, 1.0),
            (6, 0.75),
        ):
            with self.subTest(replies=replies, expected_factor=expected_factor):
                rhythm.update(density_enabled=False, fatigue_enabled=False, after_reply_turns=0,
                              frequency_window=30, frequency_min_messages=10, frequency_target=0.2)
                engine, state = ProbabilityEngine(), RhythmState()
                engine.observe(state, 70, rhythm)
                engine.sent(state, 70, rhythm)
                for now in range(90, 100):
                    engine.observe(state, now, rhythm)
                    if now < 90 + replies:
                        engine.sent(state, now, rhythm)
                result = engine.evaluate(state, '', 100, rhythm)
                self.assertAlmostEqual(result.observed_rate, replies / 10)
                self.assertAlmostEqual(result.frequency_factor, expected_factor)
                self.assertAlmostEqual(result.probability, rhythm['base_probability'] * expected_factor)
                expired = engine.evaluate(state, '', 130, rhythm)
                self.assertTrue(expired.frequency_factor == 1 and expired.observed_rate is None)

    def test_candidate_and_refusal_cooldowns_have_distinct_strong_trigger_behavior(self):
        rhythm = self.rhythm
        engine, state = ProbabilityEngine(), RhythmState()
        engine.decision(state, 100, rhythm, True)
        self.assertEqual(engine.evaluate(state, '', 101, rhythm).blocked, 'candidate_cooldown')
        self.assertIs(engine.evaluate(state, '', 101, rhythm, strong=True).blocked, None)
        engine.refusal(state, 101, 5)
        self.assertEqual(engine.evaluate(state, '', 105, rhythm, strong=True).blocked, 'refusal_cooldown')
        self.assertEqual(engine.evaluate(state, '', 106, rhythm, strong=True).probability, 1)
