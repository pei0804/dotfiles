#!/usr/bin/env python3
import argparse
import re
import sys
from datetime import datetime, timedelta

VERSION = re.compile(r'^\*\*(\d+\.\d+\.\d+)\*\*$')
DATE = re.compile(r'^[A-Z][a-z]+ \d{1,2}, \d{4}$')
LABELS = r'(?:\\\[[^\]]+\] )?(?:[^:`]+: )?'


def releases(markdown):
    version = date = None
    for line in markdown.splitlines():
        found = VERSION.match(line)
        if found:
            version, date = found.group(1), None
        elif version and date is None and DATE.match(line):
            date = datetime.strptime(line, '%B %d, %Y').date()
        elif version and date and line.startswith('* '):
            yield version, date, line[2:]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--days', type=int, default=30)
    parser.add_argument('--kind', default='', help='Added、Improved、Changed、Fixed など、項目の最初の語')
    parser.add_argument('--grep', default='')
    args = parser.parse_args()

    entries = list(releases(sys.stdin.read()))
    if not entries:
        sys.exit('changelog から変更点を取り出せませんでした。取得に失敗したか、ページの形式が変わっています')

    oldest = datetime.now().date() - timedelta(days=args.days)
    kind = re.compile(rf'{LABELS}{args.kind}\b')
    pattern = re.compile(args.grep, re.I)
    for version, date, text in entries:
        if date >= oldest and (not args.kind or kind.match(text)) and pattern.search(text):
            print(f'{version} {date} {text}')


if __name__ == '__main__':
    main()
