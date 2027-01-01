# ConTheme

ConTheme is a terminal program that builds a ConsoleUI theme. It shows real widgets painted with the theme while you edit it, checks the colours with numbers, and saves the theme file. It is an application of its own, like ConVU and ConMux; it is not part of the `console_ui` package.

## Run

From the repository root, run `python -m apps.contheme` with Python 3.9 or newer. From inside `apps/contheme`, run `python .`. No installation is needed.

To make the `contheme` command available outside the checkout, install both packages.

```sh
python -m pip install . ./apps/contheme
contheme                          # the theme named by the config file, else syard
contheme dracula                  # a theme by its key
contheme ./mytheme.json           # a theme file
contheme mytheme --out ./themes   # Save writes into ./themes
contheme --new night --from dracula
contheme --check ./mytheme.json
contheme --list
```

The program needs a terminal of at least 100 x 30 with true colour. A smaller one shows one line that names the size needed.

| Argument | Meaning |
| --- | --- |
| `THEME_OR_FILE` | A theme key or a theme file to open. Without it the program opens the theme named by the key `theme` of the config file, else `syard`. |
| `--out DIR` | The folder that Save writes to. |
| `--new KEY` | Start a new theme with this key. Needs `--from`. |
| `--from THEME` | The theme that `--new` copies. |
| `--check FILE` | Print the findings of a theme file and exit. No screen. |
| `--list` | Print key, name and folder of every theme and exit. No screen. |

Exit codes of the program: 0 after a normal run, 1 when there is no console window, 2 for an unknown theme or file, a file that does not load, or `--new` without `--from`. `--check` exits 0 without an ERROR, 1 with one, 2 when the file does not load. `--list` exits 0; a theme that does not load is listed with the reason.

## The screen

```text
  ≡   Theme   Edit   View                                                                                       120×36
▏type to filter                        ▕ ┌ Page ┬ Form ┬ Windows ┬ Text ┬ Dialog ┬ Choices ────────────────────────────┐
┌──────────────────────────────────────▲ │ Sidebar (part sidebar)   ┌────────────────────────────────────────────────┐ │
│ Main theme                           █ │ ┌──────────────────────▲ │Node    │Role ▲        │CPU  │State             │ │
│   surfaces                           ░ │ │ Overview             █ ├────────┼──────────────┼─────┼──────────────────▲ │
│   ██ desktopBg        #1e1f29        ░ │ │ Nodes                █ │idx01   │indexer       │   41│running           █ │
│   ██ desktopFg        #282a36        ░ │ │ Search heads         █ │idx02   │indexer       │   38│running           █ │
│   ██ winBg            #282a36        ░ │ │ Indexers             █ │sh01     search head       22 running           █ │
│   ██ winBg2           #343746        ░ │ │ Forwarders           █ │sh02    │search head   │   19│stopped           █ │
│   ██ shadow           #14151a        ░ │ │ Licences             █ │cm01    │manager       │    3│running           █ │
│   borders and titles                 ░ │ │ Certificates         ░ │lb01    │load balancer │    2│running           █ │
│   ██ border           #44475a        ░ │ │ Ports                ░ │lb02    │load balancer │    1│standby           █ │
│   ██ borderStrong     #6272a4        ░ │ │ Firewall             ░ │hf01    │forwarder     │   15│running           █ │
│   ██ borderFocus      #bd93f9        ░ │ └──────────────────────▼ │hf02    │forwarder     │   14│running           ░ │
│   ██ title            #f8f8f2        ░ │ List (part list)         │ds01    │deployment    │    4│running           ░ │
│   ██ titleBarActiveFg #282a36        ░ │ ┌──────────────────────▲ └────────────────────────────────────────────────▼ │
│   text                               ░ │ │ Overview             █ ┌────────────────────────────────────────────────▲ │
│   ██ text             #f8f8f2        ░ │ │ Nodes                █ │▾ site-a                                        ▓ │
│   ██ textDim          #bfbfbf        ░ │ │ Search heads         █ │  ▸ rack 1                                      ▓ │
│   ██ textMuted        #6272a4        ░ │ │ Indexers             █ │  ▸ rack 2                                      ▓ │
│   ██ label            #8be9fd        ░ │ │ Forwarders           █ │  ▸ rack 3                                      ▓ │
│   ██ link             #8be9fd        ░ │ │ Licences             ░ │▸ site-b                                        ▓ │
│   ██ disabled         #44475a        ░ │ │ Certificates         ░ │                                                ▓ │
│   accent and selection               ░ │ │ Ports                ░ │                                                ▓ │
│   ██ accent           #bd93f9        ░ │ └──────────────────────▼ └────────────────────────────────────────────────▼ │
└──────────────────────────────────────▼ │ ┌─ Log ───────────────────────────────────────────────────────────────────┐ │
┌─ Colour ─────────────────────────────┐ │ │log.info: checking 12 nodes.                                             │ │
│ winBg  (main theme)                  │ │ │log.success: idx01, all ports open.                                      │ │
│ Hex ▏#282a36              ▕          │ │ │log.warning: sh02 is stopped.                                            │ │
│ R ━━━━●───────────────────────  40   │ │ │log.danger: lb02, no answer on 443.                                      │ │
│ G ━━━━●───────────────────────  42   │ │ │log: a line without a level.                                             │ │
│ B ━━━━━━●─────────────────────  54   │ │ └─────────────────────────────────────────────────────────────────────────┘ │
│ [ Same as role… ] [ Inherit ]        │ │ ███████████████████████████████████████████░░░░░░░░░░░░░░░░░░░░░░░░░░  62%  │
└──────────────────────────────────────┘ └─────────────────────────────────────────────────────────────────────────────┘
 ^S Save  F2 Save as  F3 Colour  F4 Role  F5 Copy  F6 Paste  F7 Check  F8 Inherit  F9 Start theme  F10 Menu  ^Z Undo
 HLISTBOX winBg = #282a36 (main theme)                                                          dracula.json (bundled)
```

Left: every colour a theme holds, in a list with a colour editor under it. The list starts with the main theme (the 35 roles, in groups), then the parts. Right: six example tabs (Page, Form, Windows, Text, Dialog, Choices). The status line names the row under the cursor and the file with its place: bundled, my themes, or a folder; a long folder path is cut in the middle. An asterisk marks unsaved changes.

A click on an example selects its part in the list. So does Enter on a focused example. A click on the menu bar selects `menubar.bg`, a click on the status line selects `statusbar.bg`. The Page tab shows a sidebar next to a plain list: `sidebar` is a part that the program registers like `list`, to show how an application's own part is coloured.

## The samples of messages and choices

| Tab | What is on it | Parts |
| --- | --- | --- |
| Page | A log with one line of each level, and one line without a level | `log.info`, `log.success`, `log.warning`, `log.danger`, `log` |
| Dialog | A message box of each kind and one without a kind, and a toast of each kind, all drawn in place | `dialog.info` to `dialog.danger`, `dialog`, `toast.info` to `toast.danger` |
| Choices | Check box, radio, toggle, segmented, slider and spin box: off, on, focused, and disabled where there is such a state; a stepper; two check lists | `checkbox`, `radio`, `toggle`, `segmented`, `slider`, `spinBox`, `stepper`, `checkList`, and their template `choice` |

The boxes and toasts follow the colours while you change them: nothing is open, nothing has to be closed. The buttons under them open a real message box of each kind, a confirm, an input box, a toast, a tooltip and a dropdown menu.

When you pick one of these parts in the list, the tab with its sample opens. A tab that shows the part already stays open.

The program registers the draft as the theme `_draft` and switches to it after every change. Its own menu bar, key row and dialogs are the preview too.

## Inheritance

The main theme is the 35 roles, and they are always all set. Parts are sparse: a slot that the theme does not set is not in the file. It takes its colour from the part it is like, and if that sets none, from the catalogue's role of the main theme. A part value is a role of the same theme or a hex colour.

Example: set only `menubar.bg` to `#202040`. The file gets `"parts": {"menubar": {"bg": "#202040"}}`. Every other slot of every part inherits, and the menu bar text, selection and hint colours still follow `text`, `selBg` and `textDim`. Inherit (F8) on `menubar.bg` removes the slot again.

A message box, a toast and a log line have a part for each kind, such as `dialog.danger`; `checkbox`, `radio` and `toggle` follow `choice`; `checkList` follows `list` and `spinBox` follows `input`. The part that another follows is its template: the list names it beside the part ("like dialog"). A colour is looked for in this order: the theme's value for the part, the theme's value for the template, the part's own default, the template's default.

The list shows an inherited slot as "inherited" with the role, or as "from" with the template when the theme sets the slot there, and a part with its count of own slots.

### Slots that paint nothing

A part has every slot of its template, also the ones its widget never paints. They can be set, and the list marks them with `×`:

| Part | Slots |
| --- | --- |
| `dialog.info` to `dialog.danger` | `muted`, `label`, `accent`, `hotkey`, `divider`, `listBg`, `selBg`, `selFg` |
| `log.info` to `log.danger` | `border`, `borderFocus`, `title` |
| `radio` | `disabled` |
| `toggle` | `fg`, `focusFg`, `mark`, `disabled` |
| `checkList` | `match` |
| `spinBox` | `caret`, `muted`, `selBg`, `selFg`, `label` |

The `fg` of `dialog.info` to `dialog.danger` colours blank cells only; the text of a box is `dim`.

## Keys and menus

| Key | Action |
| --- | --- |
| Ctrl+S | Save |
| F2 | Save as |
| F3 | Edit the colour of the row |
| F4 | Same as role: a part slot takes a role of the main theme |
| F5 | Copy the colour |
| F6 | Paste the colour |
| F7 | Check: show the findings |
| F8 | Inherit: remove an own part slot |
| F9 | Show the start theme, and back to the draft |
| F10 | The menu bar |
| Ctrl+Z / Ctrl+Y | Undo / redo |
| Ctrl+N | New theme from another |
| Ctrl+O | Open a theme or a theme file |
| Ctrl+F | Filter the list |
| Alt+1 to Alt+6 | The tabs Page, Form, Windows, Text, Dialog, Choices |
| Ctrl+Q or Ctrl+C | Quit; unsaved changes ask Save, Discard or Cancel |

In the colour editor type a hex value (`#rgb`, `#rrggbb`) or a role name and press Enter, or move the R, G and B sliders (arrows: 1, Page Up and Page Down: 16).

Menu ≡: Help, Theme (opens another theme, as Open does), Language, FPS counter, Uncapped frame rate, About, Quit. Menu Theme: New from, Open, Save, Save as, Use as default, Check, Remove all parts, Quit. Menu Edit: Undo, Redo, Edit colour, Same as role, Inherit, Copy colour, Paste colour. Menu View: Start theme / draft, Filter the list, and the six example tabs.

F9 is a view only: the start theme can be shown at any time, because a draft can become unreadable. Any edit shows the draft again.

## Where a theme is saved

Save writes `KEY.json` into the folder the theme came from, or into `--out`. A theme without a folder goes to Save as, which asks for the key, the name and one of these folders:

| Folder | Path |
| --- | --- |
| Bundled themes | `console_ui/themes` of the framework (the checkout, or the installed package) |
| My themes | `$CONUI_THEMES_DIR` when set, else the folder `themes` beside the config file: `~/.config/conui/themes` on Linux (`$XDG_CONFIG_HOME/conui/themes` when set), `%APPDATA%\conui\themes` on Windows |
| Another folder | the one you pick, or `--out` |

An existing file is overwritten only after a question. A draft with an error is not saved. A draft with warnings asks before it is saved. The file is written through `themes.save_theme`, which reads it back before it replaces the old one.

The bundled folder is a normal target. After a save there the program says so and names what follows:

- The tests that pin the colours of the bundled themes fail until you update them: `tests/test_conui_themes.py` (`GOLDEN`) and `tests/snapshots/wire_2_14.json` (run `python tests/test_conui_wire_legacy.py --record`). Run the whole suite: it shows the rest.
- In an installed package the next update of `console-ui` replaces the file. Keep a theme of your own in My themes or in a folder of your own.

## Use as default

Theme > Use as default writes the key `theme` of the config file (`$CONUI_CONFIG`, else the default path). Every program of the framework applies that key at its start. It is offered only for a saved theme in My themes or in the bundled folder, because the next start finds only those. An existing config file gets only this key changed. When there is no config file, the program asks before it creates one.

## Check from the command line

`contheme --check FILE` prints the findings of a theme file, one per line, or "No findings." The Check key (F7) shows the same list. An ERROR blocks Save. A WARN does not: you may save all the same.

| Finding | Meaning |
| --- | --- |
| ERROR: the key is not valid | The key is not `[a-z0-9][a-z0-9_-]*`, or is longer than 40 characters. |
| ERROR: the name is empty | The name that the theme pickers show is missing. |
| WARN: text A on B has a contrast of N (under 3.0) | A pair of colours that carries text is under a WCAG contrast of 3.0. The finding lists every place that paints the pair: role pairs such as `text` on `winBg`, the dialog title, the window bar, and the `fg` on `bg` of each part that paints both. For a message box of a kind the pairs are `dim` on `bg` (its text) and `titleFg` on `titleBg`. |
| WARN: X and Y do not differ | Two surfaces that should differ are under a contrast of 1.15: the menu bar and the window background, the table head and the table rows. |
| WARN: the part P is not in the catalogue; it is kept | The file holds a part that the framework does not list. It is saved as it is. |

## Limits

- The keys F6, F8 and F9 of the program are not passed to the Windows example.
- Widgets outside the catalogue (labels, badges) follow the 35 roles only.
- The input box, the list to choose from and the dropdown menu have no sample in place: open them with the buttons on the Dialog tab (the list to choose from: F4 or Theme > Open). The slots `muted`, `label`, `accent`, `hotkey`, `divider`, `listBg`, `selBg` and `selFg` of `dialog` paint in such boxes only.
- The system theme picker of the framework is not in this program.
- The look in 256-colour terminals and the mouse on a real terminal were not tested.
- The text is English only.
- No editing of the `syntax` colours of a theme.
- No derived colours: a value is a role or a hex colour, never a function of one.
