# imozuru for Codex

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo/imozuru-lockup-light.svg">
  <img alt="imozuru" src="assets/brand/logo/imozuru-lockup.svg" width="420">
</picture>

[日本語](README.md) | English

This Codex port of [MaryCache/imozuru](https://github.com/MaryCache/imozuru) follows references, authors and links back to the original sources. Each point in a report links to the file and lines that support it.

This fork adds Codex instructions and optional autosave.

## Check four quotations offline

**Take one paper away.** Open sample-paper.txt in the first panel of the example report. The blending question loses its only citation. The other claim still has a studio note. Can that note alone support “9 of 12”? Follow the link to check. No files are deleted.

If a claim keeps another citation but loses its only quoted occurrence of a number, look for 「残る引用から消える数字」. Try 12 and 9 in the example. This checks digit strings in the original excerpts, folding full-width digits and punctuation. A quotation cannot clip “112 cases” to “12 cases”, even at an ellipsis. Decimal points and comma-separated thousands count as part of the number. Check units and meaning yourself.

[Save the example HTML](https://github.com/nomuman/imozuru-codex/raw/refs/heads/main/examples/demo/report.html) and open it locally.

Run `python3 skills/imozuru/scripts/report.py examples/demo` from the repo root, then open `examples/demo/report.html`. Look for 「この資料を外したら？」 below the title.

The [example](examples/demo/map.md) asks which shading layer to paint first. It includes a fictional [studio note](examples/demo/sources/sample-blog.md#L5-L6) and [comparison of two painting orders](examples/demo/sources/sample-paper.txt#L6-L8).

From the repository root, run these commands with Python 3.10 or later. This example works without Codex or a network connection.

```sh
python3 skills/imozuru/scripts/report.py examples/demo --check
folder=$(mktemp -d) &&
  folder=$(cd "$folder" && pwd -P) &&
  python3 skills/imozuru/scripts/dashboard.py examples --bundle "$folder" &&
  printf '%s\n' "$folder/index.html"
```

After the four excerpts pass the check, open the printed `index.html` path. Select 抜き書きを読む, then 前後を読む to read the surrounding lines. Try `kage` in 調査を検索 to find the same topic.

The export includes excerpts, HTML pages and an editable `map.md`. The source folder stays on your machine.

## Start a study

```text
$imozuru Does tree count or shade area predict how much a street cools?
Separate air and surface temperatures. Show where each paper describes the measurement site.
```

Live research requires web search and a shell with Python. The skill keeps original texts under `sources/` and tracks the question and research points in `map.md`. You can also see which sources were unavailable and why the search stopped.

[Research guide](docs/guide.md) · [Skill instructions](skills/imozuru/SKILL.md) · [Changes](CHANGELOG.md)

<img src="assets/screenshots/dashboard.webp" alt="A dashboard linking research questions to excerpts and reports" width="720">

## Install

Copy the complete skill folder using the [Codex skills guide](https://learn.chatgpt.com/docs/build-skills).
These commands stop the copy if a skill with the same name already exists.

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

For one project, copy the folder to that project's `.agents/skills/imozuru/` instead.
Check that the destination does not exist and include everything in `skills/imozuru/`.
Restart the Codex session if the skill does not appear.

Copied skills do not update automatically. To update, run `git pull --ff-only` in this repository and review the changes.
Preserve any local edits, move the installed folder to a backup location, and copy the new folder.

Standalone script commands below run from the repository root.
For an installed skill, use an absolute path such as `python3 ~/.agents/skills/imozuru/scripts/<name>.py ...`.
The `examples/demo/` sample belongs to the repository and is not included when copying only the skill.

## Autosave research records

The skill asks about autosave on first use and remembers your choice. If enabled, it copies the registered research records into an existing local Git repository. Review and trust optional Codex hooks in `/hooks` to save at the end of a session.

**The copy includes queries, URLs and source excerpts.** Check who can access the destination before enabling autosave. The source directory and generated HTML stay in the working folder.

Commits and pushes require explicit configuration. A push stops if it would include unpublished local history. See [autosave and recovery](skills/imozuru/references/autosave.md) for the file list and recovery steps.

Run the autosave tests with Python 3.10 or later. They use temporary Git repositories.

```sh
python3 -m unittest discover -s tests -p test_autosave.py
```

## What the tests cover

`python3 -B -m unittest discover -s tests` checks local quote matching, page generation and autosave boundaries. A complete live research and monitoring cycle in Codex is still unverified. Keep your own bundles private. They may contain queries and excerpts.

## License

MIT. The original MaryCache copyright and permission notice is retained in [LICENSE](LICENSE) and included in the standalone skill folder.
