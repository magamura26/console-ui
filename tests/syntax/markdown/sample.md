# Sample for the markdown definition

Setext heading
==============

## Second level heading ##

###### Sixth level

Plain paragraph with *emphasis*, _underscore emphasis_, **strong text**, __strong too__,
a snake_case_identifier that is not emphasis, 2 * 3 * 4 maths, and a `code span`.
Double backticks work too: ``code with ` a backtick`` and a lone ` stays plain.
Escapes: \* \_ \# \\ and entities &amp; &#169; &#xA9; are marked.

Links: [inline link](https://example.com/path?q=1 "A title"), [no title](./local.md),
an ![image alt](img/logo.png), a [reference link][ref], a [collapsed][] one, a footnote[^1],
the autolink <https://example.org/auto> and a bare URL https://example.net/bare.

[ref]: https://example.com/ref
[^1]: The footnote text.

> A block quote with **strong** text
> > and a nested quote with a [link](x.md)

- bullet item with `code`
* star bullet
+ plus bullet
  - nested bullet
1. first numbered
2) second numbered
- [ ] open task
- [x] done task

---
***
_ _ _

| Name | Value |
|:-----|------:|
| a    | `1`   |
| b    | *two* |
--- | --- | ---

<!-- single line comment -->
<!-- multi line
     comment with *no emphasis* -->
Inline <span class="x">html</span> and <br/> tags.
<div align="center">block html</div>

```python
def hello(name):
    """Greet."""
    return f"hello {name}"  # comment
```

```bash title="deploy.sh"
echo "$HOME" | wc -l
```

~~~json
{"key": [1, true, null]}
~~~

```yml
key: value
list:
  - one
```

    indented code block stays plain

```diff
--- a/x.txt
+++ b/x.txt
@@ -1 +1 @@
-old
+new
```

```nosuchlang
unknown language gives the code token
```

```
no info string: code token
```

Final paragraph after the fences.
