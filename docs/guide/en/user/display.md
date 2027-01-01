# Display and terminal

This page covers what the terminal has to support and the settings that adapt the output to a terminal that lacks it.

## Colour

console_ui draws in 24-bit colour by default. The colour depth follows this order:

1. `CONUI_COLORS` set to `truecolor`, `256` or `16` sets the depth.
2. Otherwise, `COLORTERM` set to `truecolor` or `24bit` gives 24-bit colour.
3. Otherwise, `TERM` set to `linux`, `vt100` or `dumb` gives the 16 standard colours.
4. Otherwise the output is 24-bit colour. A plain `xterm-256color` terminal over SSH stays on 24-bit, because SSH often does not forward `COLORTERM`.

Set `CONUI_COLORS=256` for a terminal that cannot show 24-bit colour. Themes designed for 24-bit colour lose some of their shades at 256 colours, and at 16 colours each colour is reduced to the nearest of the 16.

## Plain ASCII

`CONUI_PLAIN=1` makes console_ui write ASCII for its drawing characters. It is for a Linux console, a serial line, or an SSH client whose font lacks box drawing.

| Normal | Plain |
|---|---|
| Single, double and rounded borders | `+`, `-`, `\|`, and `=` for a double border |
| Scrollbar and bar blocks | `#`, `.`, `\|`, `_` |
| Arrows and markers | `<`, `>`, `^`, `v` |
| `✓`, `✕`, `⚠`, `ℹ` | `v`, `x`, `!`, `i` |
| Ellipsis `…` | `~` |
| Spinner | `\|`, `/`, `-`, `\` |

The characters in the table are replaced wherever they appear, in text as well as in drawing. Letters are not changed: accented and CJK letters are kept.

## Bell

A console_ui application rings the terminal bell on some events, such as an error toast. Set `CONUI_NO_BELL` to any non-empty value to stop it.

## Clipboard

Copy with Ctrl+Insert. console_ui sends the text to the terminal, which places it on the clipboard. The terminal must support this, using a control sequence called OSC 52. The following accept it:

- xterm, when started with `allowWindowOps`
- kitty, WezTerm, foot, Alacritty and iTerm2
- Windows Terminal
- tmux, when `set-clipboard` is on

The text is sent over SSH too, because the local terminal acts on it. Text over 100 KB is not sent. The toast still reports the copy.

## Images

The Image widget draws a picture in one of three ways:

| Method | Looks like |
|---|---|
| Cells | Block characters. Works in every terminal |
| kitty | Full-resolution picture, in kitty, WezTerm and Ghostty |
| sixel | Full-resolution picture, in terminals with sixel support |

An application asks the terminal at its start which of them it has, and with the automatic setting takes the best one. If the terminal takes long to answer, over a slow line for example, the pictures are drawn with cells. Set `CONUI_GRAPHICS` to `kitty`, `sixel` or `cells` to choose by hand. The picture is drawn with cells while a menu, dialog or toast is on screen, because the terminal would draw over them otherwise.

## Wide characters

Chinese, Japanese, Korean and some emoji take two columns. Text is clipped at the column it really occupies, so a wide character is never cut in half. A control that measures a label by character can still leave a wide-character label one column short of a border. The layout stays otherwise intact.

## Focus and slow links

Some applications pause their work while the terminal window is in the background. They use focus reports from the terminal. Nothing needs to be set for this on the user side.

A full-screen fade sends the whole screen to the terminal for each step. Over a slow connection, turn it off with `"intro_fade": false` in the configuration file, in an application that reads it. See [Configuration and environment](config.md).
