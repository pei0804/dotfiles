---
description: |
  自分の draft PR を、セルフレビューが Approved になるまで直してから ready for review にし、
  Copilot にレビューを依頼して、返ってきた指摘のうち妥当なものを取り込み、
  最後にもう一度セルフレビューで Approved を取るまでを一気通貫で回すスキル。
  取り込むかどうかは Claude が判断し、取り込まなかった指摘は理由と一緒に最後に報告する。
  「Approved になるまで回して」「セルフレビュー回してから Copilot に投げて」
  「レビューループ回して」「Approved まで回して Copilot のも取り込んで」などと言われたときに使う。
  指摘ごとにユーザーが取り込みを判断したいときは self-review、
  人のレビュアーに依頼するときは request-review、人のレビューコメントへの対応は review-response を使う。
argument-hint: "<pr-number-or-url>"
allowed-tools:
  - Bash(gh *)
  - Bash(git *)
  - Bash(sleep *)
  - Read
  - Edit
---

# Approved まで回す

自分の PR を、次の順で仕上げる。

1. セルフレビューを Approved になるまで回す
2. ready for review にして Copilot にレビューを依頼する
3. Copilot の指摘のうち妥当なものを取り込む
4. 最後のセルフレビューで Approved を取る

self-review と同じ観点でレビューする。違いは取り込みの判断を Claude が行い、ループを止めずに回す点にある。
ユーザーが確認するのは最後の報告だけになるので、何を取り込み、何をなぜ取り込まなかったかを報告に必ず残す。

## 前提

- 対象は自分が作った PR。引数で PR 番号か URL を受け取る。未指定ならユーザーに確認する
- PR はマージしない。マージを提案もしない
- 人のレビュアーにはレビューを依頼しない。依頼先は Copilot だけにする
- リポジトリの規約（AGENTS.md・CLAUDE.md・コミットメッセージの形式・PR 本文の形式）に従う。このスキルと規約が食い違ったら規約を優先する

## 1. PR 情報を取得する

```bash
gh pr view <number> --json number,title,body,isDraft,headRefName,headRefOid,baseRefName,url
gh pr diff <number>
gh api user --jq .login
```

PR の作者が自分でなければ止めてユーザーに確認する。
作業ツリーが PR の head ブランチを指していなければ、self-review の Step 6 に従って worktree を用意する。

## 2. セルフレビューを Approved まで回す

### レビューを実行する

self-review（`~/.agents/skills/self-review/SKILL.md`）の Step 2 に従い、レビューとファクトチェックを新しいサブエージェントで並行して実行する。
出力フォーマットも self-review のものを使う。
今のコンテキストで PR の変更を書いた場合は、必ずサブエージェントに委譲する。書き手の前提を引きずったレビューになるため。

レビュー用のサブエージェントは、ループの間ずっと同じものを使う。
再レビューは新しく起動せず、同じサブエージェントに「何を直したか」と新しい head の SHA を送って依頼する。
前回の指摘が解消したかを同じ目で判定できるため。

### 指摘を判断して取り込む

要検討・軽微・ファクトチェックの要修正を 1 件ずつ判断する。

- 取り込むのは、指摘の内容をコードか一次ソースで確かめられ、PR の目的の範囲に収まるもの
- 取り込まないのは、事実と食い違うもの、PR の目的の外に広がるもの、好みの問題にとどまるもの
- PR の外で扱うべき指摘（別の PR でやる作業、後続の確認事項）は、コードを変えずに PR 本文へ書いて解消する
- 判断に迷う指摘、仕様や方針の決定を含む指摘は取り込まずに保留し、最後の報告でユーザーに渡す。保留が残っていても、ほかの指摘でループは回してよい

取り込みが決まったら、関連する指摘ごとにコミットして push する。
push する前に、リポジトリの lint・format・テストのうち変更したファイルにかかる速いものを実行する。
上流が進んでいて fast-forward できない場合は force push せず止めて、ユーザーに確認する。
PR 本文を更新したら、本文の各文が diff と合っているかを読み直す。

### 再レビューする

結論が Approved になるまで、取り込みと再レビューを繰り返す。
保留にした指摘だけが残っている場合は、それを理由に Approved を出さないレビューもある。その場合はレビュアーに保留の理由を伝え、保留分を除いて判定するよう依頼する。

5 周回しても Approved にならなければ止める。同じ指摘が行き来している可能性があるので、残っている指摘と各周で何を直したかをユーザーに報告する。

## 3. ready for review にして Copilot に依頼する

```bash
gh pr ready <number>
gh pr edit <number> --add-reviewer @copilot
```

`gh pr` が使えない環境では REST API を使う。

```bash
gh api -X POST repos/<owner>/<repo>/pulls/<number>/requested_reviewers \
  -f 'reviewers[]=copilot-pull-request-reviewer[bot]'
```

依頼できたかは、レスポンスの `requested_reviewers` では判定できないことがある。timeline に Copilot 宛ての `review_requested` があるかで確かめる。

```bash
gh api "repos/<owner>/<repo>/issues/<number>/timeline?per_page=100" \
  --jq '.[] | select(.event == "review_requested") | .requested_reviewer.login'
```

依頼できなかった場合（リポジトリで Copilot のレビューが有効でないなど）は止めて、ユーザーに報告する。

## 4. Copilot のレビューを待つ

Copilot のレビューは数分で返ることが多い。ポーリングはバックグラウンドで実行し、待っている間はユーザーに待っていることだけを伝える。
30 分待っても返らなければ止めて報告する。

```bash
for i in $(seq 1 40); do
  n=$(gh api repos/<owner>/<repo>/pulls/<number>/reviews \
    --jq '[.[] | select(.user.login | test("copilot"; "i"))] | length')
  [ "${n:-0}" -gt 0 ] && echo arrived && exit 0
  sleep 45
done
echo timeout
```

PR のアクティビティを購読する仕組みがある環境では、ポーリングの代わりにその通知を待ってよい。

## 5. Copilot の指摘を取り込む

レビュー本文と行コメントを全件取得する。

```bash
gh api repos/<owner>/<repo>/pulls/<number>/reviews \
  --jq '.[] | select(.user.login | test("copilot"; "i")) | {id, state, body}'
gh api repos/<owner>/<repo>/pulls/<number>/comments \
  --jq '.[] | select(.user.login | test("copilot"; "i")) | {id, path, line, body}'
```

各指摘は、コードか一次ソースで確かめてから判断する。Copilot の指摘は実際のコードと合わないことがあるため、指摘の文面だけで取り込まない。
判断の基準と、取り込むときの手順は Step 2 と同じにする。

行コメントには、対応の結果をスレッドに返信する。

- 取り込んだ指摘には、修正したコミットの SHA を書いて返信し、スレッドを resolve する
- 取り込まなかった指摘には、確かめた内容と取り込まない理由を書いて返信する。resolve はしない
- 保留にした指摘には返信しない。最後の報告でユーザーに渡す

返信の文面は、リポジトリの言語と規約に合わせる。
指摘がゼロ件なら、返信も変更もせず次に進む。

## 6. 最後のセルフレビュー

Step 2 のレビュー用サブエージェントに、Copilot の指摘と、取り込んだ内容・取り込まなかった理由を渡して最終レビューを依頼する。
Approved にならなければ Step 2 の手順で取り込みと再レビューを繰り返す。周回の上限は Step 2 と合わせて数える。

Approved になったら、PR の CI が通っているかを確かめる。

```bash
gh pr checks <number>
```

CI が落ちていたら原因を調べて直し、もう一度最終レビューを依頼する。この PR の変更と関係のない失敗なら、直さずに報告に書く。

## 7. 報告

ユーザーに次をまとめて報告する。この段階で初めてユーザーが判断に加わるので、判断を求める項目を先頭に置く。

```
## Approved まで回しました

- PR
    - <PR の URL>（ready for review、Copilot のレビュー済み）
- 周回
    - セルフレビュー N 回、最終レビュー M 回
- CI
    - [結果]

### 判断が必要な指摘

- [保留にした指摘と、保留にした理由]

### 取り込んだ指摘

- <commit-hash>: [内容]（セルフレビュー / Copilot）

### 取り込まなかった指摘

- [指摘]: [理由]（セルフレビュー / Copilot）
```

判断が必要な指摘がなければ、その節は「なし」と書く。
