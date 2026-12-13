# How this guide shows pictures

You have been reading Markdown with pictures in it, in a terminal, with a
text-UI library whose Markdown widget cannot show pictures. This chapter is
the guide explaining itself.

## The problem

The library's `MarkdownView` lays Markdown out as styled rows of text. A
picture line such as `![alt](ridge.png)` comes out as its alt text, linked to
the file. Pictures are drawn by a different widget, `Image`, which turns a
bitmap into half-block characters. Neither widget knows about the other.

## The trick

The reader does not ask either widget to do more. It cuts each chapter apart
and stacks the pieces:

1. Read the chapter and split it at every line that holds only a picture.
   Lines inside a fenced code block are left alone, so the example above
   stays text.
2. Each run of text between pictures becomes its own `MarkdownView`, with
   no frame and no scroll of its own.
3. Each picture becomes an `Image` widget, followed by a one-line caption
   made from the alt text.
4. All the pieces go into one `ScrollView`, one under the other, so they
   scroll together as a single document.

![How a chapter becomes a stack of widgets: text, picture, text, picture, text](layout.png)

## Getting the heights right

A `ScrollView` places its children where it is told, so every piece needs
its height before anything is drawn. For text the reader asks the Markdown
renderer directly:

```
rows = markdown.render(text, width).rows
height = len(rows)
```

For a picture it uses the bitmap's aspect ratio: a character cell shows two
pixels stacked, so a picture `w` pixels wide and `h` high needs about
`h / w * columns / 2` rows. When the window is resized the widths change,
and the whole stack is measured again.

## What still works

Because every piece is an ordinary widget, the usual features carry over:

| Feature | How |
|---|---|
| links between chapters | each text piece reports a followed link to the reader |
| anchors such as `#the-trick` | headings are collected from every piece |
| the outline | the same headings, with their row in the stack |
| search | each piece highlights the term; `n` jumps across pieces |
| pictures with transparency | the moon in [Field notes](fieldnotes.md) is drawn over the page colour |

Try it: resize the terminal and watch the pictures and the text reflow, or
jump to [the trick](#the-trick) from here.

[Back to the welcome page](index.md)
