#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
NOW = datetime.now(timezone.utc)


def at(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace('+00:00', 'Z')


def user(text, minutes_ago, **extra):
    return {'type': 'user', 'uuid': f'u{minutes_ago}', 'timestamp': at(minutes_ago),
            'message': {'role': 'user', 'content': text}, **extra}


def assistant(minutes_ago, *content):
    return {'type': 'assistant', 'timestamp': at(minutes_ago), 'message': {'content': list(content)}}


def extract(logs, *args):
    with tempfile.TemporaryDirectory() as root:
        for name, records in logs.items():
            path = Path(root) / 'project' / f'{name}.jsonl'
            path.parent.mkdir(exist_ok=True)
            path.write_text('\n'.join(r if isinstance(r, str) else json.dumps(r) for r in records))
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CODE_SESSION_ID'}
        return subprocess.run([sys.executable, HERE / 'extract_turns.py', '--projects', root, *args],
                              capture_output=True, text=True, env=env)


class ExtractTurns(unittest.TestCase):
    def test_typed_message_comes_with_the_preceding_reply(self):
        out = extract({'a': [assistant(20, {'type': 'text', 'text': '進めてよいですか？'}), user('はい', 10)]}).stdout
        self.assertIn('- 直前: 進めてよいですか？\n- 発言: はい', out)
        self.assertIn('直前の応答から 10 分', out)

    def test_records_not_typed_by_hand_are_dropped(self):
        out = extract({'a': [
            user('KEEP', 10),
            user('DROP meta', 9, isMeta=True),
            user('DROP sidechain', 8, isSidechain=True),
            user('DROP summary', 7, isCompactSummary=True),
            user('DROP scheduled', 6, turnOrigin='scheduled'),
            user('DROP peer', 5, origin={'kind': 'peer'}),
            user('DROP headless', 4, entrypoint='sdk-cli'),
            user('<task-notification>DROP</task-notification>', 3),
            user('[Request interrupted by user for tool use] DROP', 3),
            user([{'type': 'tool_result', 'tool_use_id': 't', 'content': 'DROP'}], 2),
        ]}).stdout
        self.assertIn('KEEP', out)
        self.assertNotIn('DROP', out)

    def test_slash_command_is_shown_as_typed(self):
        out = extract({'a': [user('<command-name>/merge-pr</command-name><command-args>12</command-args>', 5)]}).stdout
        self.assertIn('- 発言: /merge-pr 12', out)

    def test_message_queued_while_claude_was_working_is_kept(self):
        queued = {'type': 'attachment', 'uuid': 'q', 'timestamp': at(5),
                  'attachment': {'type': 'queued_command', 'prompt': 'KEEP', 'commandMode': 'prompt'}}
        notice = {'type': 'attachment', 'uuid': 'n', 'timestamp': at(4),
                  'attachment': {'type': 'queued_command', 'prompt': 'DROP', 'commandMode': 'task-notification'}}
        out = extract({'a': [queued, notice]}).stdout
        self.assertIn('KEEP', out)
        self.assertNotIn('DROP', out)

    def test_answer_to_a_question_dialog_is_kept(self):
        out = extract({'a': [
            assistant(9, {'type': 'tool_use', 'id': 't', 'name': 'AskUserQuestion',
                          'input': {'questions': [{'question': 'どちらにしますか？'}]}}),
            user([{'type': 'tool_result', 'tool_use_id': 't', 'content': '案 A'}], 8),
        ]}).stdout
        self.assertIn('- 直前: どちらにしますか？\n- 選択: 案 A', out)

    def test_instruction_given_when_rejecting_a_tool_is_kept_once(self):
        rejection = ("The user doesn't want to proceed with this tool use. "
                     'To tell you how to proceed, the user said:\n先にテストを流して')
        records = [
            assistant(9, {'type': 'text', 'text': 'push します。'},
                      {'type': 'tool_use', 'id': 't', 'name': 'Bash', 'input': {}}),
            user([{'type': 'tool_result', 'tool_use_id': 't', 'is_error': True, 'content': rejection}], 8)]
        out = extract({'original': records, 'fork': records}).stdout
        self.assertEqual(out.count('- 直前: push します。\n- 却下: 先にテストを流して'), 1)

    def test_used_skills_are_listed(self):
        out = extract({'a': [user('x', 9), assistant(8, {'type': 'tool_use', 'id': 't', 'name': 'Skill',
                                                         'input': {'skill': 'merge-pr'}})]}).stdout
        self.assertIn('Skill:merge-pr×1', out)

    def test_message_copied_into_a_forked_session_is_listed_once(self):
        out = extract({'a': [user('ONCE', 10)], 'b': [user('ONCE', 10), user('later', 5)]}).stdout
        self.assertEqual(out.count('ONCE'), 1)

    def test_message_before_the_period_is_dropped(self):
        out = extract({'a': [user('OLD', 60 * 24 * 8), user('NEW', 5)]}).stdout
        self.assertNotIn('OLD', out)
        self.assertIn('NEW', out)

    def test_running_session_is_excluded(self):
        out = extract({'a': [user('SELF', 5)], 'b': [user('OTHER', 5)]}, '--exclude-session', 'a').stdout
        self.assertNotIn('SELF', out)
        self.assertIn('OTHER', out)

    def test_broken_line_does_not_stop_the_run(self):
        self.assertIn('KEEP', extract({'a': ['{broken', user('KEEP', 5)]}).stdout)

    def test_fails_when_logs_exist_but_nothing_could_be_read(self):
        result = extract({'a': [{'type': 'renamed', 'timestamp': at(5)}]})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ログの形式', result.stderr)


class RecentChanges(unittest.TestCase):
    def run_script(self, markdown, *args):
        return subprocess.run([sys.executable, HERE / 'recent_changes.py', *args],
                              input=markdown, capture_output=True, text=True)

    def changelog(self):
        recent, old = NOW - timedelta(days=5), NOW - timedelta(days=400)
        return (f'**2.0.1**\n\n{recent:%B} {recent.day}, {recent.year}\n\n**Added**\n\n'
                    '* Added `/new` command: try it\n* Windows: Added sound\n* Fixed a crash in `/new`\n\n'
                    f'**1.0.0**\n\n{old:%B} {old.day}, {old.year}\n\n* Added `/old` command\n')

    def test_kind_lists_only_recent_entries_of_that_kind(self):
        day = f'{NOW - timedelta(days=5):%Y-%m-%d}'
        self.assertEqual(self.run_script(self.changelog(), '--kind', 'Added').stdout,
                         f'2.0.1 {day} Added `/new` command: try it\n2.0.1 {day} Windows: Added sound\n')

    def test_searching_a_feature_name_also_finds_its_fixes(self):
        out = self.run_script(self.changelog(), '--grep', '/new').stdout
        self.assertIn('Fixed a crash in `/new`', out)
        self.assertNotIn('sound', out)

    def test_fails_on_an_unreadable_page(self):
        self.assertNotEqual(self.run_script('<html></html>').returncode, 0)


if __name__ == '__main__':
    unittest.main()
