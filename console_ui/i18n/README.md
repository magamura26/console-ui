# console_ui string tables

One flat JSON table per language, UTF-8, the text-mode equivalent of a macOS
`.strings` file. `en.json` is the source of truth; every other file carries
exactly the same keys (`tests/test_conui_i18n.py` enforces it).

```json
{
  "_meta": {"language": "Magyar", "code": "hu", "locale": "hu-HU", "direction": "ltr",
            "decimal": ",", "group": " "},
  "dialog.yes": "Igen",
  "file.hint": "Tab: mező   →: belép   Enter: {action}   Esc: mégse"
}
```

* Keys are dotted by area. Library namespaces: `app.*`, `dialog.*`, `hint.*`,
  `file.*`, `cmd.*`, `help.*`, `cal.*`, `fmt.*`, `units.*`. An application
  picks its own namespaces and must not reuse these.
* `{name}` placeholders are filled at runtime; keep every placeholder of the
  English value (order may change).
* Plurals: `key.one` / `key.other`. `i18n.plural(key, n)` picks `.one` when
  `n == 1` and it exists, else `.other`. Hungarian puts the same text in both.
* Lists (`cal.weekday.short`, `cal.month.long`, `units.bytes`) are
  `|`-joined strings; `i18n.list(key)` splits them.
* Dates and numbers are table-driven: `fmt.*` hold `strftime` patterns
  without `%a %A %b %B %p %c` (names come from `cal.*`), `_meta.decimal` /
  `_meta.group` drive `fmt_number`. `locale.setlocale` is never used.
* Key names (`Enter`, `Esc`, `Tab`, `Space`, `PgUp/PgDn`, `Home`, `End`,
  `Ctrl+R`) and data values (hosts, paths, state codes) are not translated.
* `_meta.language` is the language's own name; it is what the Language menu
  shows. `_meta.locale` is informational (BCP 47).

## Add a language

1. `python tools/i18n_check.py --stub xx console_ui/i18n` (BCP 47 primary
   subtag, lower case).
2. Translate the values only. Keep the keys, keep the `{placeholders}`.
3. Fill `_meta.language`, `_meta.locale`, `_meta.decimal`, `_meta.group`.
4. `python tools/i18n_check.py console_ui/i18n`, then
   `python -m pytest tests/test_conui_i18n.py -q`.

A translator only needs one rule: translate the values of this JSON, keep
the keys and `{placeholders}` unchanged, and set `_meta`.

## Runtime

```python
from console_ui import App, i18n

i18n.add_dir("myapp/i18n")          # your tables merge over the library's
app = App()                          # no lang: CONUI_LANG if set, else en
app = App(lang="auto")               # CONUI_LANG > LC_ALL > LC_MESSAGES > LANG > en
i18n.t("myapp.greeting", name=user)  # active language, en fallback, key as last resort
i18n.plural("myapp.hosts", n)
app.set_lang("hu")                   # repaints; lang_menu() builds a menubar entry
```

`lang=None` (the default) never reads the OS locale, so an application that
does not opt in keeps its English output on a Hungarian or German desktop;
`CONUI_LANG` is the explicit per-run override. Pass `lang="auto"` (or call
`i18n.load("auto")`) to follow `LC_ALL` / `LC_MESSAGES` / `LANG` as well.
An explicit code with no table falls back to `en` and logs a warning.

The built-in system menu (`≡`, see README § "System menu and help") and the
F1 help chain read `menu.*` and `help.keys.title`; a widget's `help` prop and
`Page.help` may be `"@key"` strings.

Page specs may hold keys instead of text: `"label": "@myapp.save"` (see
`docs/spec-format.md` §9). `i18n.on_change(fn)` is called with the new code
after a switch; `App` uses it to force a full repaint and `PageManager` to
rebuild the mounted page, so `@key` text and a `SpecPage` title re-resolve.
Bound-method listeners are held weakly; `i18n.off_change(fn)` removes one.
`App()` without `lang` keeps a language chosen earlier (`i18n.set`) and only
loads the tables if nothing has yet (`i18n.ensure_loaded()`).
