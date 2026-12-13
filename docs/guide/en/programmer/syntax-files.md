# Writing a syntax file

A language is one JSON file in schema 1. It names the language, says how to find it, and lists rules in states. The tokenizer reads a line at a time, keeps a stack of states between lines, and emits tokens from a fixed vocabulary; the theme decides the colours. This page is the reference for the format and the rules the engine follows, then builds a small language step by step, tests it and installs it. Using the result in widgets is covered in [Syntax highlighting](syntax.md).

## Shipped languages

23 definitions ship in `console_ui/syntax/langs/`. A name, an alias or an extension finds a language (`get_language(name="sh")`), compared case-insensitively.

| Name | Title | Aliases | Extensions | File names |
|---|---|---|---|---|
| `bash` | Shell script | `sh`, `shell`, `zsh`, `ksh`, `shellscript` | `.sh`, `.bash`, `.zsh`, `.ksh` | `.bashrc`, `.bash_profile`, `.bash_login`, `.bash_logout`, `.bash_aliases`, `.profile`, `.zshrc`, `.zshenv`, `.zprofile`, `.zlogin`, `.zlogout`, `.envrc`, `PKGBUILD`, `APKBUILD` |
| `c` | C | `h` | `.c`, `.h` |  |
| `cpp` | C++ | `c++`, `cxx`, `hpp`, `cc`, `hxx`, `hh` | `.cpp`, `.cc`, `.cxx`, `.c++`, `.hpp`, `.hh`, `.hxx`, `.h++`, `.ipp`, `.tpp`, `.inl` |  |
| `css` | CSS |  | `.css` |  |
| `diff` | Diff / patch | `patch`, `udiff` | `.diff`, `.patch`, `.rej` |  |
| `dockerfile` | Dockerfile | `docker`, `containerfile` | `.dockerfile` | `Dockerfile`, `Containerfile` |
| `go` | Go | `golang` | `.go` | `go.mod`, `go.sum`, `go.work` |
| `html` | HTML | `htm`, `xhtml` | `.html`, `.htm`, `.xhtml`, `.shtml`, `.jsp`, `.vue`, `.svelte` |  |
| `ini` | INI / config | `conf`, `cfg`, `properties`, `dosini` | `.ini`, `.cfg`, `.conf`, `.properties`, `.inf`, `.desktop`, `.service`, `.timer`, `.socket`, `.mount` | `.gitconfig`, `.gitmodules`, `.editorconfig`, `.npmrc`, `.pylintrc`, `.flake8`, `tox.ini`, `setup.cfg`, `my.cnf`, `php.ini`, `.hgrc`, `pip.conf`, `.wgetrc` |
| `javascript` | JavaScript | `js`, `mjs`, `cjs`, `jsx`, `node` | `.js`, `.mjs`, `.cjs`, `.jsx` |  |
| `json` | JSON | `jsonc` | `.json`, `.jsonc`, `.jsonl`, `.geojson` | `.babelrc`, `.eslintrc` |
| `log` | Log file | `logs`, `syslog` | `.log` | `syslog`, `messages`, `dmesg`, `auth.log`, `kern.log`, `daemon.log` |
| `makefile` | Makefile | `make`, `mk` | `.mk`, `.mak`, `.make` | `Makefile`, `GNUmakefile`, `makefile` |
| `markdown` | Markdown | `md`, `mkd`, `mdown` | `.md`, `.markdown`, `.mkd`, `.mdown`, `.mdx` |  |
| `powershell` | PowerShell | `ps1`, `pwsh`, `psm1` | `.ps1`, `.psm1`, `.psd1` |  |
| `python` | Python | `py`, `python3`, `py3` | `.py`, `.pyw`, `.pyi` | `SConstruct`, `SConscript` |
| `rust` | Rust | `rs` | `.rs` |  |
| `spl` | Splunk SPL | `splunk`, `splunk-spl` | `.spl` |  |
| `sql` | SQL | `mysql`, `pgsql`, `postgres`, `postgresql`, `tsql`, `plsql` | `.sql`, `.ddl`, `.dml`, `.psql`, `.pgsql` |  |
| `toml` | TOML |  | `.toml` | `Cargo.lock`, `Pipfile`, `poetry.lock`, `uv.lock` |
| `typescript` | TypeScript | `ts`, `tsx` | `.ts`, `.tsx`, `.mts`, `.cts` |  |
| `xml` | XML | `svg`, `xsd`, `xsl`, `xslt`, `plist`, `rss`, `atom`, `wsdl` | `.xml`, `.svg`, `.xsd`, `.xsl`, `.xslt`, `.plist`, `.rss`, `.atom`, `.wsdl`, `.csproj`, `.vbproj`, `.fsproj`, `.props`, `.targets`, `.xaml`, `.resx`, `.kml`, `.gpx`, `.config` |  |
| `yaml` | YAML | `yml` | `.yaml`, `.yml` | `.clang-format`, `.clang-tidy` |

## File layout

```json
{
  "schema": 1,
  "name": "python",
  "title": "Python",
  "aliases": ["py", "python3"],
  "extensions": [".py", ".pyw", ".pyi"],
  "filenames": ["SConstruct"],
  "first_line": ["^#!.*\\bpython[0-9.]*\\b"],
  "case_insensitive": false,
  "vars": {"ident": "[A-Za-z_][A-Za-z0-9_]*"},
  "keywords": {"keyword": ["def", "class"], "constant": ["True", "False", "None"]},
  "resync": "^(?:def|class)\\b",
  "states": {
    "root": [
      {"match": "#.*$", "token": "comment"},
      {"match": "{{ident}}", "keywords": true}
    ]
  }
}
```

JSON strings carry regexes, so every regex backslash is doubled: `\d` is written `"\\d"`.

### Top-level keys

Any other key is an error.

| Key | Required | Meaning |
|---|---|---|
| `schema` | yes | Must be `1` |
| `name` | yes | Lower-case name, `[a-z0-9][a-z0-9_.+#-]*`. Registering a name again replaces the language |
| `title` | no | Display name; defaults to `name` |
| `aliases` | no | Extra names for lookup (`"py"`, `"sh"`) |
| `extensions` | no | File extensions, each starting with `.` (`".py"`). Compared lower-case; the longest match wins (`.d.ts` before `.ts`) |
| `filenames` | no | Exact base names (`"Makefile"`) or globs with `*`, `?`, `[` (`"Dockerfile.*"`) |
| `first_line` | no | Regexes tried against the first line of a text. A global flag at the start is allowed here (`(?i)`) |
| `case_insensitive` | no | `true` makes the `keywords` lookup ignore case. It does not touch patterns |
| `vars` | no | Named regex fragments, used as `{{name}}` |
| `keywords` | no | Token name to a list of words |
| `states` | yes | State name to a state. `root` is required |
| `resync` | no | A regex that matches lines where the highlighter may safely start after a jump (see [Large sources](syntax.md#large-sources)) |

### vars

`"vars": {"ident": "[A-Za-z_][A-Za-z0-9_]*"}` defines `{{ident}}`. A var may use other vars; cycles are an error. Names are `[A-Za-z_][A-Za-z0-9_]*`, and `param` is reserved. Vars expand in `match`, `first_line`, `resync` and an embed's `end`.

Group a var that is an alternation: `"num": "(?:0x[0-9a-f]+|[0-9]+)"`. The expansion is plain text substitution.

### keywords

`"keywords": {"keyword.control": ["if", "else"], "constant": ["true", "false"]}`. A word may appear under one token only. A rule with `"keywords": true` looks its matched text up in this table.

### states

A state is a list of rules, or an object:

```json
"tdq": {"default": "string", "eol_pop": false, "rules": [ ... ]}
```

| Key | Meaning |
|---|---|
| `rules` | The rule list |
| `default` | Token for text no rule matched. Without it, such text has no token |
| `eol_pop` | `true` pops this state at the end of the line. For contexts that cannot span lines, such as a preprocessor line or a one-line string |

State names are `[A-Za-z_][A-Za-z0-9_.-]*`. Every state must be reachable from `root` through `include`, `push` or `next`; an unreachable state is an error.

## Rules

```json
{"match": "(def)(\\s+)({{ident}})", "groups": ["keyword", null, "function"]}
```

| Key | Meaning |
|---|---|
| `match` | The regex. Required, except in an `include` rule |
| `token` | The token for the whole match: a vocabulary name, or `null` |
| `groups` | One token or `null` per capture group of `match`. The count must equal the pattern's group count |
| `keywords` | `true`: look the matched text up in the `keywords` table; `token` is the fallback for a word not listed |
| `push` | A state name, or a list of names pushed in order |
| `pop` | `true` (one frame) or a count |
| `next` | Replace the top state |
| `include` | A state name: inline that state's rules here, at compile time. Alone in its rule |
| `embed` | Enter another language; see below |
| `param` | `{"group": n}`: store capture group `n` with the pushed state |

Rules for combining keys:

- A rule has at least one of `token`, `groups`, `keywords`. `groups` cannot be combined with `token` or `keywords`.
- At most one of `push`, `pop`, `next`, `embed` per rule.
- `include` cannot be combined with any other key. Include cycles are an error.
- A pattern has capture groups only when the rule has `groups`, or uses them for `param` or `embed.language_group`. Write `(?:...)` for plain grouping.
- `keywords: true` needs a `keywords` table.

### Null tokens

A `null` token (`"token": null`, a `null` in `groups`, a `null` `end_token`) means the state's `default` token, or no token when the state has none. Use it to match text for its side effect (a `push`) or to skip whitespace.

### Groups

In a `groups` rule, text of the match outside every group gets the state's `default`. A group nested inside an earlier one is clipped: the earlier group wins. A group that did not take part in the match is skipped.

### Actions

- `push`: the new state starts with the next character. With a list, the names are pushed in order and the last one is on top.
- `pop`: removes frames. It never removes the bottom frame, and never an embed's root frame; only the embed's `end` does that.
- `next`: replaces the top state and keeps its embed guard.
- `push` and `next` may carry a `param`.

A zero-width match that changes the stack is legal (a rule that only pushes, such as `{"match": "(?=\"\"\")", "token": null, "push": "tdq"}`); see [Limits](#limits).

### embed

```json
{"match": "<script[^>]*>", "token": "tag",
 "embed": {"language": "javascript", "end": "(?i:</script)", "end_token": "tag"}}
```

| Key | Meaning |
|---|---|
| `language` | Name, alias or extension of the embedded language |
| `language_group` | Instead of `language`: the capture group whose text names the language (a Markdown fence's info string). Exactly one of the two |
| `end` | Regex, required. No capture groups, no `{{param}}` |
| `end_token` | Token for the text `end` matches; `null` means the state's default |

The embed pushes the other language's `root` state, guarded by `end`: while that frame or anything above it is on the stack, `end` is tried first, in the same alternation as the rules of the current state, so the embedded language cannot run past it. The guard of an outer embed is tried before an inner one, and an outer `end` pops the inner embeds with it. An unknown embedded language, or an empty group, gives the body the `code` token until `end`.

The linter checks `language` against the shipped names and the files it is checking.

### param

A state that must match text it captured earlier (a heredoc delimiter, the `#` count of a Rust raw string, a Lua long-bracket level) uses `param`:

```json
{"match": "(<<-?)(\\s*)({{id}})(.*)$", "groups": ["operator", null, "label", null],
 "push": "heredoc", "param": {"group": 3}}
...
"heredoc": {"default": "string", "rules": [
  {"match": "^([ \\t]*)({{param}})([ \\t]*)$", "groups": [null, "label", null], "pop": true}
]}
```

`param.group` stores the capture, regex-escaped, with the pushed state (the last one of a `push` list, or the `next` state). The state's patterns may then contain `{{param}}`. The engine compiles one program per distinct value (an LRU of 256 per language). A state that uses `{{param}}` must always be entered with a `param`, and a `param` must go to such a state; `root` cannot use it. This replaces backreferences, which are banned.

## Token vocabulary

A definition may use only these tokens. A dotted token falls back to its parent when a theme gives it no style (`string.escape` is drawn as `string`). Widgets see the role `"syn." + token`. The last column is the default mapping from `console_ui/syntax/theme.py`; "text" means the widget's own text colour.

| Token | Use for | Default colour | Attributes |
|---|---|---|---|
| `comment` | Comments | `textMuted` | italic |
| `comment.doc` | Doc comments | as `comment` | |
| `keyword` | Declaration and storage keywords | `accent` | |
| `keyword.control` | Flow control | `accent` | bold |
| `builtin` | Built-in functions and names | `secondary` | |
| `type` | Type names | `secondary` | |
| `function` | Function names | `info` | |
| `class` | Class and struct names | `info` | bold |
| `constant` | `true`, `null`, named constants | `warning` | |
| `number` | Numeric literals | `warning` | |
| `string` | String literals | `success` | |
| `string.escape` | Escapes inside strings | `warning` | |
| `regex` | Regex literals | `warning` | |
| `operator` | Operators | text | |
| `punctuation` | Brackets, separators | text | |
| `variable` | Variables | text | |
| `property` | Keys, fields | `label` | |
| `tag` | Markup tags | `accent` | |
| `attribute` | Markup and decorator attributes | `label` | |
| `heading` | Headings | `title` | bold |
| `emphasis` | Emphasised text | text | italic |
| `strong` | Strong text | text | bold |
| `link` | URLs and links | `link` | underline |
| `code` | Code in prose (Markdown) | `inputFg` | |
| `inserted` | Added lines | `success` | |
| `deleted` | Removed lines | `danger` | |
| `changed` | Modified lines | `warning` | |
| `meta` | Directives, preprocessor, fence info | `hotkey` | |
| `label` | Labels, names in headers | `label` | |
| `error` | Invalid text | `danger` | underline |

Each default has fallback roles (for example `keyword` tries `accent`, `link`, `info`) used when the first one equals the text colour or has too little contrast against `winBg2` and `inputBg`; a colour is then blended toward the text colour. Bundled themes that stay poor after that have overrides in `tuning.json`; a user theme can override any token ([themes](syntax.md#themes)). An unknown token in a definition is an error that names it.

## How the engine matches

A state compiles to one regex: the `end` guards of the embeds on the stack (outermost first), then the state's rules in order, with includes inlined, each wrapped in a capture group. The tokenizer calls `search` from the current position, so:

1. The leftmost match wins.
2. Among matches that start at the same place, the first rule in the list wins (the first alternative of the alternation).
3. A rule listed later never wins over an earlier one at the same position, whatever the match lengths. Put longer or more specific rules first: `===` before `==` before `=`; `"""` before `"`; a keyword rule after the rule for the names it must not shadow.
4. Text between two matches gets the state's `default` token.
5. Rules are not tried one by one. One `search` per token, no loop over characters.

Pitfall of rule 1: an operator class such as `[-+*/=]+` that can start before `/*` swallows the `/` of a comment opener that follows it (`=/*`). Put the opener first and keep `/` out of the class, or guard it with `/(?!\*)`.

Other facts the semantics rest on:

- The text a rule sees is one line without its newline. `^` matches at the start of the line only, never at the scan position; `$` matches at the end of the line. A lookbehind and `\b` see the characters before the scan position.
- Tokens are merged: adjacent text with the same token becomes one span.
- `keywords: true` takes the whole match, and with `case_insensitive` the lower-cased match, as the key.
- The state stack is a tuple that is the line's end state. It is hashable, and is how the highlighter finds that an edit no longer changes later lines.
- At the end of a line, `eol_pop` states on top of the stack pop, one after another, never an embed's root frame.

### Limits

| Limit | Value | Effect |
|---|---|---|
| Stack depth | 32 frames | A deeper `push` or `embed` is ignored (counted in `engine.stats()["overflow"]`) |
| Line length | 20 000 characters | Longer lines are tokenized up to the cap; the rest gets the default token |
| Stack-changing empty matches at one position | 8 | The next one is skipped |
| Compiled param programs | 256 per language | Least recently used are dropped |

Zero-width matches. An empty match that does not change the stack is skipped: the tokenizer advances one character and gives it the state's default. An empty match that changes the stack is allowed, but at most 8 times at one position. A rule like `{"match": "(?:)", "push": "x"}` where `x` has the same rule would otherwise loop.

Catastrophic backtracking is the author's to avoid: nested quantifiers over overlapping classes (`(a+)+`, `(\s*\w*)*`) can make one line take seconds. Python's `re` has no timeout.

### Banned regex features

The validator rejects these in every `match` and `end`. Each has a reason in Python 3.9, in the alternation the engine builds, or in the Rust `regex` crate.

| Feature | Why |
|---|---|
| Atomic groups `(?>...)`, possessive quantifiers (`*+`, `++`, `?+`, `}+`) | Python 3.11 added them; the target is 3.9. The Rust engine has neither |
| Backreferences `\1` to `\9`, `(?P=name)` | The rules of a state sit in one alternation, so group numbers shift; Rust has no backreferences. Use `param` |
| Named groups `(?P<name>...)` | The same renumbering problem; the engine reads its own numbered groups |
| Global inline flags `(?i)`, `(?s)`... | A pattern is never at the start of the alternation, and Python 3.11 makes a flag elsewhere an error. Use a scoped group: `(?i:...)` |

Escapes and character classes are skipped by the scan, so `[*+]` and `[\1]` are fine. `first_line` and `resync` patterns are used on their own and may start with global flags.

Lookahead and lookbehind are allowed. They keep a definition working in Python but may send a state to Python-only (below).

### The Rust subset

The Rust tokenizer takes a state when the translator can express every pattern in it. It cannot take lookbehind, a lookahead that is not at the end of a rule's top-level branch (a trailing negative lookahead of one character is fine), conditionals, or the `x`, `a`, `L`, `u` flags. Such a state is Python-only: lines that reach it are tokenized by Python, with identical results and Python's speed. `python tools/syntax_check.py --rust` lists them. Prefer a construct the Rust engine takes when the same colouring is available without the lookaround, for example consuming the delimiter and giving it a token.

## Building a language step by step

A small language, `tiny`: `#` comments, `/* */` block comments across lines, strings with escapes, `fn name` definitions, keywords, numbers, operators.

### 1. Skeleton and one rule

```json
{
  "schema": 1,
  "name": "tiny",
  "title": "Tiny",
  "extensions": [".tiny"],
  "states": {
    "root": [
      {"match": "#.*$", "token": "comment"}
    ]
  }
}
```

`name`, `schema` and `states.root` are the minimum. Save it as `tiny.json` and check it:

```
python tools/syntax_check.py tiny.json
1 file(s) clean
```

### 2. Multi-line comments and strings

A comment that spans lines is a state. The opener pushes it, the closer pops it, and the state's `default` colours everything between:

```json
"root": [
  {"match": "#.*$", "token": "comment"},
  {"match": "/\\*", "token": "comment", "push": "block"},
  {"match": "\"", "token": "string", "push": "string"}
],
"block": {"default": "comment", "rules": [
  {"match": "\\*/", "token": "comment", "pop": true}
]},
"string": {"default": "string", "eol_pop": true, "rules": [
  {"match": "\\\\.", "token": "string.escape"},
  {"match": "\"", "token": "string", "pop": true}
]}
```

`block` carries over the end of the line, so the next line starts inside the comment. `string` has `eol_pop`: an unterminated string ends with its line.

### 3. Keywords, names and numbers

```json
"vars": {"ident": "[A-Za-z_][A-Za-z0-9_]*"},
"keywords": {
  "keyword": ["let", "fn"],
  "keyword.control": ["if", "else", "while", "return"],
  "constant": ["true", "false", "nil"]
},
```

and in `root`:

```json
{"match": "{{ident}}", "keywords": true, "token": "variable"},
{"match": "\\b\\d+(?:\\.\\d+)?\\b", "token": "number"},
{"match": "/(?!\\*)|[-+*=<>!]+", "token": "operator"},
{"match": "[(){}\\[\\],;]", "token": "punctuation"}
```

Every identifier goes through one rule and one dictionary lookup. A word in the table gets its token; any other word gets the fallback `variable`.

### 4. Groups

`fn add` should colour the name as a function. A rule with `groups` gives each capture group its own token; `null` leaves the group on the state's default:

```json
{"match": "(fn)(\\s+)({{ident}})", "groups": ["keyword", null, "function"]}
```

It sits before the `{{ident}}` rule: at the position of `fn` both match, and the first one in the list wins.

### 5. The complete file

```json
{
  "schema": 1,
  "name": "tiny",
  "title": "Tiny",
  "extensions": [".tiny"],
  "first_line": ["^#!.*\\btiny\\b"],
  "vars": {"ident": "[A-Za-z_][A-Za-z0-9_]*"},
  "keywords": {
    "keyword": ["let", "fn"],
    "keyword.control": ["if", "else", "while", "return"],
    "constant": ["true", "false", "nil"]
  },
  "states": {
    "root": [
      {"match": "#.*$", "token": "comment"},
      {"match": "/\\*", "token": "comment", "push": "block"},
      {"match": "\"", "token": "string", "push": "string"},
      {"match": "(fn)(\\s+)({{ident}})", "groups": ["keyword", null, "function"]},
      {"match": "{{ident}}", "keywords": true, "token": "variable"},
      {"match": "\\b\\d+(?:\\.\\d+)?\\b", "token": "number"},
      {"match": "/(?!\\*)|[-+*=<>!]+", "token": "operator"},
      {"match": "[(){}\\[\\],;]", "token": "punctuation"}
    ],
    "block": {"default": "comment", "rules": [
      {"match": "\\*/", "token": "comment", "pop": true}
    ]},
    "string": {"default": "string", "eol_pop": true, "rules": [
      {"match": "\\\\.", "token": "string.escape"},
      {"match": "\"", "token": "string", "pop": true}
    ]}
  }
}
```

Try it:

```python
from console_ui import syntax

syntax.register_language("tiny.json")
src = 'fn add(a, b) { return a + b; }  /* multi\nline */ let s = "x\\n";\n'
for line in syntax.highlight(src, "tiny"):
    print([(s, e, r[4:]) for s, e, r in line])
# [(0, 2, 'keyword'), (3, 6, 'function'), (6, 7, 'punctuation'), (7, 8, 'variable'), ...
#  (32, 40, 'comment')]
# [(0, 7, 'comment'), (8, 11, 'keyword'), (12, 13, 'variable'), (14, 15, 'operator'),
#  (16, 18, 'string'), (18, 20, 'string.escape'), (20, 21, 'string'), (21, 22, 'punctuation')]
```

The second line starts in `block`: its first seven characters are the comment's tail. Pass `"tiny"` or the `Language` that `register_language` returned.

## Testing

Three tools, all in the repository.

**The linter.** `python tools/syntax_check.py [FILE|DIR ...] [--json] [--rust [--strict]]` validates definitions and exits 1 on any problem. With no path it checks the shipped languages. A directory means every `*.json` in it. Each problem is one line that names the file, the state and the rule index (rules count from 0):

```
tiny.json: state 'root' rule 2: unknown token 'strng'
```

It checks: schema, names, unknown keys at every level, unknown tokens, unknown states, unreachable states, include and var cycles, regex compile errors in Python 3.9 syntax, banned features, group counts, `param` use, and embedded language names. `--json` prints `{"files": n, "ok": bool, "problems": [{"file", "message"}]}`; with `--rust` it adds, per language, the programs the Rust tokenizer takes and the reason for the others.

**Golden snapshots.** `tests/test_syntax_golden.py` tokenizes every sample under `tests/syntax/<language>/` and compares with the `.tokens` file beside it. For a shipped language the folder name is the language name; `tests/syntax/_engine/` holds test-only definitions (`*.json`) next to their samples, found by extension. A golden has one line per source line, rows from 1, tokens without the `syn.` prefix:

```
3: [0,2,keyword] [3,8,function] [8,9,punctuation]
```

`CONUI_UPDATE_SNAPSHOTS=1 python -m pytest tests/test_syntax_golden.py` writes the missing and changed goldens. Read each new golden once, line by line, before committing: a snapshot of wrong tokens passes forever. A good sample touches every state, every `groups` rule and every embed.

**Your own tests.** For a definition outside the repository, a unit test needs only the public API: register the file, call `syntax.highlight(text, name)` and compare spans, or tokenize line by line with `tokenize_line` to check the end state of a multi-line construct. A `Highlighter` test that edits a line and asserts the later lines still match a fresh `highlight` covers the incremental path.

## Installing

- **In code**: `syntax.register_language("tiny.json")` or `register_language(dict)`. It validates, replaces a registered language of the same name, and returns the `Language`. A problem raises one `ValueError` naming the file, state and rule.
- **By directory**: set `CONUI_SYNTAX_DIR` to a directory of `*.json` files (not recursive). It is read once, at import, and the files register before the first lookup. A broken file raises its `ValueError` at that lookup, as a broken user theme does.
- **Replacing a shipped language**: use the same `name`. The user definition wins, and the shipped file is never loaded. `unregister_language(name)` brings the shipped one back.
- **Shipping it with console_ui**: put the file in `console_ui/syntax/langs/`, add `tests/syntax/<name>/sample.<ext>` and its golden, and run the linter over the directory. The package data glob `syntax/langs/*.json` picks the file up.

## Detection

`get_language(name=None, filename=None, first_line=None)` tries, in order, and the first hit wins:

1. `name`: a language name or alias, case-insensitive. An extension also works (`"py"` finds `.py`), so Markdown info strings resolve. Names win over aliases, aliases over extensions.
2. `filename` (a path or a base name): an exact entry of a `filenames` list, then the same compared case-insensitively; then a glob entry (`Dockerfile.*`) case-sensitive, then case-insensitive; then the longest matching extension.
3. `first_line`: the `first_line` patterns of all languages (a leading BOM is ignored), then the interpreter of a `#!` line, looked up as a name or alias. `#!/usr/bin/env -S python3.11 -u` tries `python3.11`, `python3`, `python`.

No hit returns `None`: plain text, which widgets draw unhighlighted. When two languages declare the same extension, file name or pattern, the alphabetically first name wins, so the result does not depend on load order.

## Next

- [Syntax highlighting](syntax.md): widgets, the hook protocol, themes and performance.
- [Themes and localization](themes-i18n.md): palettes and the 35 roles the tokens are derived from.
