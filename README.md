# imozuru for Codex

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo/imozuru-lockup-light.svg">
  <img alt="imozuru" src="assets/brand/logo/imozuru-lockup.svg" width="420">
</picture>

日本語 | [English](README.en.md)

[MaryCache/imozuru](https://github.com/MaryCache/imozuru) の Codex 版です。調べたい問いを渡すと、文献の引用や著者、リンクをたどって原文を集めます。レポートの各論点には、根拠を読み返すためのファイル名と行番号が付きます。

このフォークには、Codex向けの手順と、希望した場合にだけ使う自動保存を加えています。

## まず見本で引用を確かめる

**この論文がなかったら？** 見本の抜き書きで sample-paper.txt を開くと、ぼかしの論点だけが最後の引用を失います。残った制作メモで「12例中9例」まで言えるか、本文に戻ってみてください。

資料を外しても別の引用が残るとき、その資料だけにあった論点中の数字を示します。見本では「12、9」。原文の抜粋と論点で数字の表記を比べ、全角の数字と小数点・カンマ・正負の符号は半角にそろえます。原文の「112例」を「12例」と切るような引用は、省略記号の前後でも照合を通しません。小数と3桁区切りに対応します。訳文、単位、数式の意味は確認しません。同じ数字でも別の実験の値かもしれません。

[HTMLの見本を保存](https://github.com/nomuman/imozuru-codex/raw/refs/heads/main/examples/demo/report.html)してブラウザで開けます。

見本を作るには、リポジトリ直下で `python3 skills/imozuru/scripts/report.py examples/demo` を実行して `examples/demo/report.html` を開きます。

[影を2色で塗る順番](examples/demo/map.md)を調べた架空の例です。暗い色を先に置くという[個人の記録](examples/demo/sources/sample-blog.md#L5-L6)を、[比較実験の結果](examples/demo/sources/sample-paper.txt#L6-L8)と読み比べられます。

Python 3.10以上があれば、リポジトリのルートから通信なしで試せます。Codexへの導入も不要です。

```sh
python3 skills/imozuru/scripts/report.py examples/demo --check
folder=$(mktemp -d) &&
  folder=$(cd "$folder" && pwd -P) &&
  python3 skills/imozuru/scripts/dashboard.py examples --bundle "$folder" &&
  printf '%s\n' "$folder/index.html"
```

抜き書き4件と原文の照合後、表示された `index.html` を開き、「抜き書きを読む」→「前後を読む」と進みます。「調査を検索」では「かげ」でも見つかります。

書き出し先には閲覧用の HTML と編集用の `map.md` が残ります。原文のフォルダは含まず、抜き書きは残ります。

## 調査を始める

```text
$imozuru 街の暑さを和らげるには、木の本数と日陰の広さのどちらが効く？
気温と路面温度を分けて、どこで測ったかを原論文の該当箇所と一緒に示して。
```

実際の調査には、Web検索とPythonを使えるCodexの環境が必要です。見つけた原文は `sources/` に、問いと論点は `map.md` に残します。取得できなかった文献や調査を打ち切った理由も確認できます。

[調査の流れとレポートの読み方](docs/guide.ja.md) ・ [検索と引用のルール](skills/imozuru/SKILL.md) ・ [変更履歴](CHANGELOG.md)

<img src="assets/screenshots/dashboard.webp" alt="調査を選び、論点ごとに原文とレポートをたどるダッシュボード" width="720">

## 入れ方

[Codex のスキルガイド](https://learn.chatgpt.com/docs/build-skills)に沿って、スキルのフォルダをコピーします。
次のコマンドは、同名のスキルがある場合はコピーを止めます。

```sh
git clone https://github.com/nomuman/imozuru-codex.git
cd imozuru-codex
if [ -e "$HOME/.agents/skills/imozuru" ] || [ -L "$HOME/.agents/skills/imozuru" ]; then
  printf '%s\n' 'imozuru already exists; inspect it before installing.'
else
  mkdir -p "$HOME/.agents/skills"
  cp -R skills/imozuru "$HOME/.agents/skills/imozuru"
fi
```

特定のプロジェクトだけで使う場合は、そのプロジェクトの `.agents/skills/imozuru/` にコピーします。
コピー先に既存のファイルがないことを確認し、`skills/imozuru/` の中身をすべて含めてください。
Codex の一覧に現れない場合は、セッションを再起動します。

コピーしたスキルは自動更新されません。更新時は、このリポジトリで `git pull --ff-only` を実行して差分を確認します。
インストール先の変更があれば残し、既存のフォルダをバックアップ先へ移してから、新しいフォルダをコピーしてください。

以下の単体スクリプトのコマンドはリポジトリのルートで実行します。
インストール先から使う場合は `python3 ~/.agents/skills/imozuru/scripts/<名前>.py ...` のように絶対パスで実行してください。
見本の `examples/demo/` はリポジトリに含まれ、スキルだけのコピーには含まれません。

## 調査記録の自動保存

初回に自動保存を使うか選びます。断るとその選択を記憶します。有効にした場合、既存のローカル Git リポジトリを指定すると、セッションに登録した調査記録をコピーします。Codex の hooks を使う場合は `/hooks` で内容を確認して信頼を承認してください。

**検索語、訪問先の URL、原文の抜き書きも保存されます。** 調査内容に合わせて保存先の公開範囲を確認してください。取得した原文のディレクトリや生成 HTML はコピーしません。

commit と push はそれぞれ明示した場合に限ります。push 前にはリモートの履歴を照合し、未送信のコミットが混ざる場合は停止します。[保存対象と失敗時の手順](skills/imozuru/references/autosave.md) に詳細があります。

Python 3.10 以上で次のコマンドを実行すると、一時リポジトリで保存と送信の境界を確かめられます。

```sh
python3 -m unittest discover -s tests -p test_autosave.py
```

## 検証範囲

`python3 -B -m unittest discover -s tests` でローカルの照合、HTMLの生成、保存範囲を検査できます。実際の検索から定期確認までの一連の運用は未検証です。手元の調査には検索語や引用が含まれます。見本以外の書き出し先は非公開にしてください。

## ライセンス

MIT。原作者 MaryCache の著作権・許諾表示を [LICENSE](LICENSE) に保持しています。スキル単体のコピーにも同じ表示を含めています。
