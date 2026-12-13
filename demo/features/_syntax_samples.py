"""
_syntax_samples.py: the short sample text of each shipped language, for the
syntax page. A module of its own (the leading underscore keeps the page
scan away from it) so the page reads as a page; the tests of the library
keep their own, larger samples and are not shipped.
"""

__all__ = ["SAMPLES", "FALLBACK", "sample"]

#: Shown for a language this table does not know (a user definition).
FALLBACK = "# no sample for this language\nthe quick brown fox 42 jumps\n"

SAMPLES = {
    "bash": '''#!/usr/bin/env bash
# Count the lines of every Python file
set -euo pipefail
total=0
for f in "$@"; do
  n=$(wc -l < "$f")
  echo "$f: ${n} lines"
  total=$((total + n))
done
[ "$total" -gt 100 ] && echo 'big project'
''',
    "c": '''#include <stdio.h>
#define LIMIT 10

/* Sum of the squares below LIMIT */
int main(void) {
    unsigned long sum = 0;
    for (int i = 0; i < LIMIT; i++) {
        sum += (unsigned long)i * i;
    }
    printf("sum = %lu\\n", sum);
    return 0;
}
''',
    "cpp": '''#include <iostream>
#include <vector>

template <typename T>
T total(const std::vector<T>& xs) {
    T acc{};
    for (const auto& x : xs) acc += x;   // plain loop
    return acc;
}

int main() {
    std::vector<int> v = {1, 2, 3, 0x10};
    std::cout << "total: " << total(v) << std::endl;
}
''',
    "css": '''/* Cards */
:root { --accent: #3a86ff; }

.card > h2:first-child {
  margin: 0 0 .5rem;
  color: var(--accent);
  font: 600 1.25em/1.2 "Inter", sans-serif;
}
@media (max-width: 40rem) {
  .card { padding: 8px !important; }
}
''',
    "diff": '''diff --git a/greet.py b/greet.py
index 3b18e51..a4c0d2f 100644
--- a/greet.py
+++ b/greet.py
@@ -1,4 +1,5 @@
 def greet(name):
-    return "Hello " + name
+    if not name:
+        name = "world"
+    return "Hello, " + name + "!"
''',
    "dockerfile": '''# Small web image
FROM python:3.12-slim AS base
WORKDIR /app
ENV PORT=8080 \\
    PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8080
CMD ["python", "-m", "server"]
''',
    "go": '''package main

import (
	"fmt"
	"strings"
)

// Shout repeats and upper-cases a word.
func Shout(word string, n int) string {
	parts := make([]string, 0, n)
	for i := 0; i < n; i++ {
		parts = append(parts, strings.ToUpper(word))
	}
	return strings.Join(parts, " ")
}

func main() { fmt.Println(Shout("hey", 3)) }
''',
    "html": '''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Hello</title>
  <style>p { color: #444; }</style>
</head>
<body>
  <!-- a greeting -->
  <p class="lead">Hello &amp; welcome to <a href="/docs">the docs</a>.</p>
  <script>document.title += " (" + 42 + ")";</script>
</body>
</html>
''',
    "ini": '''; Application settings
[server]
host = 127.0.0.1
port = 8080
debug = true

[paths]
data = /var/lib/app
log  = "/var/log/app.log"   # rotated weekly
''',
    "javascript": '''// Debounce a function
const debounce = (fn, ms = 200) => {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn.apply(this, args), ms);
  };
};

class Counter {
  #n = 0;
  inc() { return `count: ${++this.#n}`; }
}
console.log(new Counter().inc(), /ab+c/i.test("xABBC"), 0xff);
''',
    "json": '''{
  "name": "console_ui",
  "version": "2.15.0",
  "private": false,
  "tags": ["tui", "python", "no-dependencies"],
  "limits": { "cols": 120, "ratio": 0.75, "retries": null },
  "note": "quotes \\" and \\u00e9 inside"
}
''',
    "log": '''2026-12-11 09:14:02 INFO  server: listening on 0.0.0.0:8080
2026-12-11 09:14:07 DEBUG request GET /index.html 200 3ms
2026-12-11 09:14:09 WARN  slow query took 1250ms (limit 500ms)
2026-12-11 09:14:11 ERROR upstream 10.0.0.7 refused the connection
Traceback (most recent call last):
  File "worker.py", line 42, in run
2026-12-11 09:14:12 INFO  retry 1 of 3
''',
    "makefile": '''CC ?= gcc
CFLAGS := -O2 -Wall
OBJS = main.o util.o

# Link the program
app: $(OBJS)
\t$(CC) $(CFLAGS) -o $@ $^

%.o: %.c
\t$(CC) $(CFLAGS) -c $<

.PHONY: clean
clean:
\t@rm -f app $(OBJS)
''',
    "markdown": '''# Release notes

Some **bold**, some *italic*, and `inline code`.

- [x] Syntax highlighting
- [ ] More languages

> A quote with a [link](https://example.com).

```python
print("fenced")
```
''',
    "powershell": '''# Stop idle services
param([int]$Limit = 5)

function Get-Idle {
    Get-Process | Where-Object { $_.CPU -lt 1 } |
        Select-Object -First $Limit
}

foreach ($p in Get-Idle) {
    Write-Host "Stopping $($p.Name) (id $($p.Id))" -ForegroundColor Yellow
}
''',
    "python": '''"""Fibonacci numbers."""
from functools import lru_cache


@lru_cache(maxsize=None)
def fib(n: int) -> int:
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)


class Report:
    def __init__(self, upto=10):
        self.rows = [f"{i:>2}: {fib(i)}" for i in range(upto)]

    def show(self):
        print("\\n".join(self.rows))  # one per line


if __name__ == "__main__":
    Report(8).show()
''',
    "rust": '''use std::collections::HashMap;

/// Count the words of a text.
fn count(text: &str) -> HashMap<&str, usize> {
    let mut map = HashMap::new();
    for word in text.split_whitespace() {
        *map.entry(word).or_insert(0) += 1;
    }
    map
}

fn main() {
    let counts = count("a rose is a rose");
    let mut keys: Vec<_> = counts.keys().collect();
    keys.sort();
    println!("{:?} {}", keys, counts["a"]);
}
''',
    "spl": '''index=web sourcetype=access_combined status>=500 earliest=-4h
| eval size_mb=round(bytes/1048576, 2)
| stats count AS errors, avg(size_mb) AS avg_mb BY host, uri_path
| where errors > 10
| sort - errors
| head 20
| rename host AS "Web host"
''',
    "sql": '''-- Top customers of the year
SELECT c.name,
       COUNT(o.id)      AS orders,
       SUM(o.total)     AS revenue
FROM customers c
JOIN orders o ON o.customer_id = c.id
WHERE o.created >= '2026-01-01'
  AND o.status IN ('paid', 'shipped')
GROUP BY c.name
HAVING SUM(o.total) > 1000.50
ORDER BY revenue DESC
LIMIT 10;
''',
    "toml": '''# Project file
[package]
name = "demo"
version = "0.3.1"
authors = ["Ada <ada@example.com>"]
edition = 2021

[dependencies]
serde = { version = "1.0", features = ["derive"] }

[[bin]]
name = "tool"
path = "src/main.rs"
released = 2026-12-11T09:00:00Z
''',
    "typescript": '''interface User {
  id: number;
  name: string;
  email?: string;
}

type Id = User["id"] | null;

export function find<T extends { id: number }>(items: T[], id: Id): T | undefined {
  return items.find((it) => it.id === id);
}

const users: User[] = [{ id: 1, name: "Ada" }];
console.log(find(users, 1)?.name ?? "nobody");
''',
    "xml": '''<?xml version="1.0" encoding="UTF-8"?>
<!-- A tiny catalogue -->
<catalog xmlns="urn:example:books">
  <book id="b1" lang="en">
    <title>Syntax &amp; Style</title>
    <price currency="EUR">12.50</price>
    <note><![CDATA[1 < 2 && 3 > 2]]></note>
  </book>
</catalog>
''',
    "yaml": '''# CI pipeline
name: build
on:
  push:
    branches: [main, "release/*"]
env:
  PYTHON: "3.12"
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Run the tests
        run: |
          python -m pytest -q
        timeout-minutes: 10
''',
}


def sample(name):
    """The sample text of language ``name`` (``FALLBACK`` when unknown)."""
    return SAMPLES.get(name, FALLBACK)
