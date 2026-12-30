#!/usr/bin/env python3
import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

BEFORE_CHARS = 400
TYPED_CHARS = 600

# スキルやコマンドの本文、通知、中断の印は、発言と同じ type: user で記録される
NOT_TYPED_PREFIXES = (
    '<task-notification', '<system-reminder', '<local-command', '<bash-stdout', '<bash-stderr',
    'Caveat: The messages below', 'Base directory for this skill:',
    'This session is being continued from a previous conversation', '[Request interrupted by user',
)
REJECTED_WITH_FEEDBACK = 'the user said:\n'
COMMAND_NAME = re.compile(r'<command-name>\s*(.*?)\s*</command-name>', re.S)
COMMAND_ARGS = re.compile(r'<command-args>\s*(.*?)\s*</command-args>', re.S)
SYSTEM_REMINDER = re.compile(r'<system-reminder>.*?</system-reminder>', re.S)


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content
                         if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def one_line(text):
    return re.sub(r'\s+', ' ', text).strip()


def head(text, limit):
    text = one_line(text)
    return text if len(text) <= limit else text[:limit] + f'…（全 {len(text)} 字）'


def tail(text, limit):
    text = one_line(text)
    return text if len(text) <= limit else '…' + text[-limit:]


def parse_time(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone()
    except (AttributeError, ValueError):
        return None


def is_human(record):
    if record.get('turnOrigin'):
        return record['turnOrigin'] == 'human'
    origin = record.get('origin')
    if isinstance(origin, dict) and origin.get('kind'):
        return origin['kind'] == 'human'
    return True


def typed_text(record):
    if record.get('isSidechain') or record.get('isMeta') or record.get('isCompactSummary'):
        return None
    if str(record.get('entrypoint', '')).startswith('sdk-') or not is_human(record):
        return None

    if record.get('type') == 'attachment':
        # Claude の作業中に送った発言は、user ではなくこの形で残る
        queued = record.get('attachment') or {}
        if queued.get('type') != 'queued_command' or not is_human(queued):
            return None
        if queued.get('commandMode', 'prompt') != 'prompt':
            return None
        text = text_of(queued.get('prompt'))
    elif record.get('type') == 'user':
        text = text_of((record.get('message') or {}).get('content'))
    else:
        return None

    command = COMMAND_NAME.search(text)
    if command:
        args = COMMAND_ARGS.search(text)
        return f"{command.group(1)} {args.group(1) if args else ''}".strip()
    text = SYSTEM_REMINDER.sub('', text).strip()
    if not text or text.startswith(NOT_TYPED_PREFIXES):
        return None
    return text


def blocks(record, block_type):
    content = (record.get('message') or {}).get('content')
    if not isinstance(content, list):
        return []
    return [b for b in content if isinstance(b, dict) and b.get('type') == block_type]


def read_session(path, since, seen):
    session = {'id': path.stem, 'cwd': '', 'title': '', 'turns': [], 'used': Counter()}
    before, before_time, questions = '', None, {}
    with path.open(encoding='utf-8', errors='replace') as lines:
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            session['cwd'] = session['cwd'] or record.get('cwd', '')
            session['title'] = record.get('customTitle') or record.get('aiTitle') or session['title']
            time = parse_time(record.get('timestamp'))
            in_range = time is not None and time >= since

            if record.get('type') == 'assistant' and not record.get('isSidechain'):
                text = text_of((record.get('message') or {}).get('content'))
                if text.strip():
                    before = text
                before_time = time or before_time
                for tool in blocks(record, 'tool_use'):
                    tool_input = tool.get('input') or {}
                    if tool.get('name') == 'AskUserQuestion':
                        questions[tool.get('id')] = ' / '.join(
                            q.get('question', '') for q in tool_input.get('questions') or []
                            if isinstance(q, dict))
                    if in_range:
                        name = tool.get('name', '')
                        session['used'][f"Skill:{tool_input.get('skill')}" if name == 'Skill' else name] += 1
                continue

            if not in_range:
                continue
            for result in blocks(record, 'tool_result'):
                tool_id, answer = result.get('tool_use_id'), text_of(result.get('content'))
                question = questions.pop(tool_id, None)
                _, rejected, feedback = answer.partition(REJECTED_WITH_FEEDBACK)
                if record.get('isSidechain') or tool_id in seen:
                    continue
                if result.get('is_error') and rejected:
                    kind, context, text = '却下', before, feedback
                elif question is not None:
                    kind, context, text = '選択', question, answer
                else:
                    continue
                seen.add(tool_id)
                session['turns'].append({
                    'time': time, 'gap': None, 'kind': kind,
                    'before': tail(context, BEFORE_CHARS), 'text': head(text, TYPED_CHARS)})

            text = typed_text(record)
            if text is None:
                continue
            # 分岐したセッション（/branch、--fork-session）は、元の発言を同じ uuid のまま写して持つ
            key = record.get('uuid') or (record.get('timestamp'), text)
            if key in seen:
                continue
            seen.add(key)
            gap = round((time - before_time).total_seconds() / 60) if before_time else None
            session['turns'].append({
                'time': time, 'gap': gap, 'kind': '発言',
                'before': tail(before, BEFORE_CHARS) if before else '（セッション開始）',
                'text': head(text, TYPED_CHARS)})
    return session


def render(sessions):
    out = []
    for s in sessions:
        out += [f"## {s['title'] or '（無題）'}", '', f"- session: {s['id']}", f"- cwd: {s['cwd']}"]
        used = ', '.join(f'{name}×{count}' for name, count in s['used'].most_common())
        out += [f"- 使ったツール: {used or 'なし'}", '']
        for turn in s['turns']:
            gap = '' if turn['gap'] is None else f"（直前の応答から {turn['gap']} 分）"
            out += [f"### {turn['time']:%m-%d %H:%M} {gap}".rstrip(),
                    f"- 直前: {turn['before']}", f"- {turn['kind']}: {turn['text']}", '']
    return '\n'.join(out)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--days', type=int, default=7)
    parser.add_argument('--since', help='YYYY-MM-DD。指定すると --days より優先する')
    parser.add_argument('--projects', type=Path,
                        default=Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'projects')
    parser.add_argument('--exclude-session', default=os.environ.get('CLAUDE_CODE_SESSION_ID', ''),
                        help='既定は実行中のセッション')
    args = parser.parse_args()

    now = datetime.now().astimezone()
    since = (datetime.strptime(args.since, '%Y-%m-%d').astimezone() if args.since
             else now - timedelta(days=args.days))
    paths = [p for p in args.projects.glob('*/*.jsonl')
             if p.stem != args.exclude_session and p.stat().st_mtime >= since.timestamp()]
    if not paths:
        sys.exit(f'{args.projects} に、{since:%Y-%m-%d %H:%M} 以降に更新された会話ログがありません')

    seen = set()
    sessions = [read_session(p, since, seen) for p in sorted(paths, key=lambda p: p.stat().st_mtime)]
    sessions = sorted((s for s in sessions if s['turns']), key=lambda s: s['turns'][0]['time'])
    if not sessions:
        sys.exit(f'会話ログ {len(paths)} 件から発言を 1 件も取り出せませんでした。'
                 'ログの形式が変わっていないかを確かめてください')

    total = sum(len(s['turns']) for s in sessions)
    print(f'# {since:%Y-%m-%d %H:%M} 〜 {now:%Y-%m-%d %H:%M}\n\n'
          f'読んだログ {len(paths)} 件 / 発言のあったセッション {len(sessions)} 件 / 発言と選択 {total} 件\n')
    print(render(sessions))


if __name__ == '__main__':
    main()
