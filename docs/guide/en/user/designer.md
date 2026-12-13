# Page designer

The page designer builds a console_ui page without writing its JSON by hand. A page is a file that the designer opens and saves, and an application can load it. The file format is described in the [Page specs](../programmer/specs.md) page of the programmer guide.

## Start the designer

```powershell
python -m console_ui.designer page.json
python -m console_ui.designer --check page.json
```

The first command opens the page in `page.json`, or starts a new page if the file does not exist. The second command checks the file, prints the result and exits. The exit code is 0 when the file is valid and 1 when it is not or does not exist. A wrong command line prints the usage and exits with 2.

## Screen

The designer has four panes:

- **Tree.** The page as a tree of containers and widgets.
- **Palette.** The kinds of widget that can be added. It lists every widget kind the program knows, including those added by plugins.
- **Preview.** The page as it will look.
- **Properties.** The settings of the selected node.

## Keys

| Key | Action |
|---|---|
| Enter on a kind | Adds the widget at the selection. Inside a container or an empty place, it goes there. Otherwise it goes after the selected widget |
| Del | Removes the selected widget or tab page |
| Alt+↑, Alt+↓ | Moves the selected item among its siblings |
| Alt+←, Alt+→ | Moves out of the container, or into the container before it |
| F5, F6, F7 | Copy, cut, paste |
| F8 | Adds a tab page |
| Ctrl+Z, Ctrl+Y | Undo and redo, up to 200 steps |
| Ctrl+S | Save |
| Ctrl+O | Open another file |
| Ctrl+Q | Quit. The designer asks first when there are unsaved changes |

## Properties

Numbers, flags and choices have their own editors. Text is taken as typed, and an empty value means none where none is the default. An action is a name. The name `save` is stored as `"action:save"`.

Lists, sizes, cell positions and table columns are typed as JSON. The designer refuses a value that does not parse and says why.

A value that parses but cannot be built shows the error in the preview. Undo takes the value back.

## Layout

There is no mouse placement. A page is built from `Flex` and `Grid`, which place their children. A new page starts with a vertical `Flex` that fills the screen. Tab pages, scrolling areas and collapsible sections do not place their children, so a new one starts with a filling `Flex` inside it.

The `x`, `y`, `w` and `h` properties can be typed for a widget outside a layout. In the preview, row 1 is the first row of the page, because row 0 holds an application's menu bar.

## Saving

Saving replaces the file in one step. Anything the designer does not know about stays as it was: application keys in the file, properties a widget entry leaves out, action names, and `@key` text for translation.

The preview works on a copy of the page with control characters removed. A widget that fails to build or to draw shows its reason in place of the page.
