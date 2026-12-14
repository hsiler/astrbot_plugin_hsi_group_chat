import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from astrbot_plugin_hsi_group_chat.core.alias_manager import AliasManager

ALICE_ID = 'A' * 32
BOB_ID = 'B' * 32


class AliasManagerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp_path = Path(directory.name)
        self.aliases = AliasManager(self.tmp_path)

    def test_first_load_starts_empty_and_reset_clears_aliases(self):
        aliases = self.aliases
        tmp_path = self.tmp_path
        entries = json.loads((tmp_path / 'aliases.json').read_text(encoding='utf-8'))
        self.assertEqual(entries, [])
        self.assertEqual(json.loads((tmp_path / 'seen_members.json').read_text(encoding='utf-8')), {})
        aliases.upsert_alias(user_id=ALICE_ID, alias='Alice', alt_aliases=['Ali'], qq_nicknames=['Alice_01'], note='好友')
        self.assertEqual(AliasManager(tmp_path).find(ALICE_ID)['alias'], 'Alice')
        self.assertEqual(aliases.reset_presets(), [])
        self.assertIs(AliasManager(tmp_path).find(ALICE_ID), None)

    def test_first_seen_nickname_binds_unlinked_entry_and_persists(self):
        aliases = self.aliases
        tmp_path = self.tmp_path
        aliases.upsert_alias(alias='Carol', group_nicknames=['Carol_Card'], qq_nicknames=['Carol_QQ'], note='同学')
        aliases.upsert_alias(alias='Dave', group_nicknames=['Dave_Card'], qq_nicknames=['Dave_QQ'], note='小号')
        for nickname, uid, expected, note in (
            ('Carol_QQ', 'C' * 32, 'Carol', '同学'),
            ('Dave_QQ', 'D' * 32, 'Dave', '小号'),
        ):
            with self.subTest(nickname=nickname, uid=uid, expected=expected, note=note):
                self.assertIs(aliases.find(uid), None)
                aliases.record_seen(uid, nickname, 'g1', now=42)
                aliases.record_seen('other', nickname, 'g1', now=43)
                reloaded = AliasManager(tmp_path)
                self.assertEqual(reloaded.display(uid.lower(), group_id='g1'), f'{expected}({nickname})')
                self.assertEqual(reloaded.note(uid), note)
                self.assertIs(reloaded.find('other'), None)
                self.assertEqual(reloaded.snapshot()['seen_members'][uid]['groups']['g1'], {
                    'nickname': nickname, 'group_nickname': '', 'qq_nickname': '', 'last_seen': 42,
                })
                self.assertIn(f'qq_official:{uid}={expected}', reloaded.export_livingmemory().splitlines())

    def test_legacy_aliases_migrate_to_qq_nicknames_and_keep_compatibility(self):
        path = self.tmp_path / 'aliases.json'
        legacy = dict(key='legacy', user_id='', alias='旧称呼', nicknames=['旧昵称', '旧昵称'], alt_aliases=[],
                      note='留着', group_overrides={'g1': {'alias': '群内旧称呼'}})
        path.write_text(json.dumps([legacy]), encoding='utf-8')
        aliases = AliasManager(self.tmp_path)
        migrated = json.loads(path.read_text(encoding='utf-8'))[0]
        self.assertEqual(migrated, dict(legacy, group_nicknames=[], qq_nicknames=['旧昵称'], nicknames=['旧昵称']))
        aliases.record_seen('legacy-user', group_id='g1', qq_nickname='旧昵称')
        self.assertEqual(aliases.display('legacy-user', group_id='g1'), '群内旧称呼(旧昵称)')
        saved = aliases.upsert_alias(user_id='legacy-api', alias='兼容', nicknames=['另一个昵称'])
        self.assertEqual((saved['group_nicknames'], saved['qq_nicknames'], saved['nicknames']),
                         ([], ['另一个昵称'], ['另一个昵称']))

    def test_group_and_qq_nicknames_bind_and_display_by_group(self):
        aliases = self.aliases
        entry = aliases.upsert_alias(alias='熟人', group_nicknames=['群名片', '共用'],
                                     qq_nicknames=['QQ名字', '共用'], nicknames=['过时'],
                                     group_overrides={'g1': '群内称呼'})
        self.assertEqual(entry['nicknames'], ['群名片', '共用', 'QQ名字'])
        aliases.record_seen('member', group_id='g1', group_nickname='群名片', qq_nickname='QQ名字', now=1)
        aliases.record_seen('member', group_id='g2', group_nickname='另一个群名片', qq_nickname='QQ名字', now=2)
        self.assertEqual(aliases.find('member')['key'], entry['key'])
        reloaded = AliasManager(self.tmp_path)
        self.assertEqual(reloaded.display('member', group_id='g1'), '群内称呼(群名片)')
        self.assertEqual(reloaded.display('member', group_id='g2'), '熟人(另一个群名片)')
        self.assertEqual(reloaded.display('member'), '熟人(QQ名字)')
        reloaded.record_seen('member', group_id='g1', qq_nickname='新QQ名字', now=3)
        member = reloaded.snapshot()['seen_members']['member']
        self.assertEqual((member['nickname'], member['qq_nickname']), ('新QQ名字', '新QQ名字'))
        self.assertEqual(member['groups']['g1'], dict(group_nickname='', qq_nickname='新QQ名字',
                                                      nickname='新QQ名字', last_seen=3))
        self.assertEqual(reloaded.display('member', group_id='g1'), '群内称呼(新QQ名字)')
        self.assertEqual(reloaded.display('member', group_id='g2'), '熟人(另一个群名片)')

    def test_typed_nickname_binding_requires_a_unique_record(self):
        aliases = self.aliases
        aliases.upsert_alias(alias='甲', group_nicknames=['撞名片'])
        aliases.upsert_alias(alias='乙', qq_nicknames=['撞QQ'])
        aliases.upsert_alias(alias='丙', group_nicknames=['专属名片'])
        aliases.record_seen('ambiguous', group_id='g1', group_nickname='撞名片', qq_nickname='撞QQ')
        self.assertIsNone(aliases.find('ambiguous'))
        aliases.record_seen('qq-match', group_id='g1', qq_nickname='撞QQ')
        self.assertEqual(aliases.find('qq-match')['alias'], '乙')
        aliases.record_seen('card-match', group_id='g1', group_nickname='专属名片')
        self.assertEqual(aliases.find('card-match')['alias'], '丙')
        with self.assertRaises(ValueError):
            aliases.upsert_alias(alias='缺少匹配信息', group_nicknames=[' '], qq_nicknames=[])
        with self.assertRaises(ValueError):
            aliases.upsert_alias(qq_nicknames=['没有称呼'])

    def test_legacy_seen_nickname_remains_available(self):
        legacy = {'old': {'nickname': '旧显示名', 'last_seen': 12,
                          'groups': {'g1': {'nickname': '旧群显示名', 'last_seen': 12}}}}
        (self.tmp_path / 'seen_members.json').write_text(json.dumps(legacy), encoding='utf-8')
        aliases = AliasManager(self.tmp_path)
        member = aliases.snapshot()['seen_members']['old']
        self.assertEqual((member['group_nickname'], member['qq_nickname'], member['nickname']), ('', '', '旧显示名'))
        self.assertEqual(aliases.display('old', group_id='g1'), '旧群显示名')

    def test_display_and_group_overrides(self):
        aliases = self.aliases
        aliases.upsert_alias(user_id=ALICE_ID, alias='Alice', qq_nicknames=['Alice_01'], note='默认备注')
        aliases.record_seen(ALICE_ID, 'Alice_01', 'g1')
        aliases.upsert_alias(user_id=ALICE_ID, group_overrides={'g1': {'alias': '群主', 'note': '群内备注'}})
        self.assertEqual(aliases.display(ALICE_ID, group_id='g1'), '群主(Alice_01)')
        self.assertEqual(aliases.display(ALICE_ID, 'Alice_01', 'g2'), 'Alice(Alice_01)')
        self.assertTrue(aliases.display(ALICE_ID, '') == aliases.display(ALICE_ID, 'Alice') == 'Alice')
        self.assertEqual(aliases.display('other', '路人'), '路人')
        self.assertEqual(aliases.note(ALICE_ID, 'g1'), '群内备注')
        self.assertEqual(aliases.note(ALICE_ID, 'g2'), '默认备注')

    def test_text_mentions_resolve_nickname_and_flags(self):
        aliases = self.aliases
        aliases.upsert_alias(user_id=BOB_ID, alias='Bob', qq_nicknames=['Bob_02'])
        for syntax in (
            '<@{}>',
            '<@!{}>',
            '<qqbot-at-user id="{}"/>',
            '[At:{}]',
        ):
            with self.subTest(syntax=syntax):
                result = aliases.parse_mentions(f'{syntax.format(BOB_ID)} {syntax.format("bot")} [At:all]', bot_id='bot')
                self.assertEqual(result.text, '@Bob(Bob_02) @你 @全体成员')
                self.assertTrue(result.has_at_others and result.has_at_bot and result.has_at_all)

    def test_at_components_dedupe_rendered_tokens_and_export(self):
        aliases = self.aliases
        aliases.upsert_alias(user_id=ALICE_ID, alias='Alice', qq_nicknames=['Alice_01'])
        aliases.upsert_alias(user_id=BOB_ID, alias='Bob', qq_nicknames=['Bob_02'])
        aliases.upsert_alias(alias='Unbound', qq_nicknames=['NoIdNick'])
        At = type('At', (SimpleNamespace,), {})
        AtAll = type('AtAll', (SimpleNamespace,), {})
        result = aliases.parse_mentions(f'<@{BOB_ID}> [AtAll] 内容', bot_id='bot', components=(
            At(qq='bot'), At(qq=BOB_ID.lower(), name='现昵称'), AtAll(),
        ))
        self.assertEqual(result.text, '@你 @Bob(现昵称) @全体成员 内容')
        self.assertTrue(result.has_at_others and result.has_at_bot and result.has_at_all)
        exported = aliases.export_livingmemory(platform='qq_official').splitlines()
        self.assertEqual(len(exported), 2)
        self.assertIn(f'qq_official:{ALICE_ID}=Alice', exported)
        self.assertIn(f'qq_official:{BOB_ID}=Bob', exported)
        self.assertFalse(any(('Unbound' in row for row in exported)))
        with self.assertRaises(ValueError):
            aliases.export_livingmemory('invalid:platform')
