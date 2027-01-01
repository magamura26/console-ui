# Settings

[Contents](index.md)

The settings are in the Options menu. ConNAV keeps them for the next run.

## The Options menu

| Entry | What it sets |
|---|---|
| Keys… | shows the keys of the commands and lets you change them |
| Next layer of the key bar | what the [key bar](panels.md#key-bar) shows |
| Confirmations… | [which questions are asked](#confirmations) |
| Viewer and editor… | [which programs](view.md#viewer-and-editor-settings) `F3` and `F4` use |
| File associations… | [what `Enter`, `F3` and `F4` do](view.md#file-associations) for a mask |
| Colour groups… | [colours of files](views.md#colour-groups) |
| Units of sizes | [how sizes are written](views.md#units-of-sizes) |

Theme and Language are in the menu `≡` at the end of the menu bar.

## Confirmations

| Box | When it is off |
|---|---|
| Ask before a delete to the trash | `F8` starts at once where there surely is a [trash](files.md#the-trash) |
| Ask before an overwrite | copy and move begin with the rule "overwrite" |
| Show a command for several files or of a folder's menu before it runs | the [command](shell.md#command-for-each-marked-file) runs at once |

The question before a delete for good cannot be switched off.

## Start options

```
connav [left] [right] [--desk] [--layout NAME] [--version]
```

| Option | What it does |
|---|---|
| `left`, `right` | the folders of the two panels; without them those of the last run |
| `--desk` | start in [desk mode](desk.md) |
| `--layout NAME` | start with a saved [layout](desk.md#layouts) |
| `--version` | show the version and end |

## Where ConNAV keeps its files

The configuration folder is `%APPDATA%\conui` on Windows and `~/.config/conui` elsewhere. The variable `CONUI_CONFIG` moves it.

- `config.json` has the settings, among them the viewer, the editor and the file associations.
- The folder `connav` beside it has one file for each list, for example `hotlist`, `layouts`, `usermenu` and `sessions`, each with the ending `.json`.
- `secrets.json` there has the [saved passwords](remote.md#saved-passwords), encrypted.

Close ConNAV before you change one of these files by hand.
