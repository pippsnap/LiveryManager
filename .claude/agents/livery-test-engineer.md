---
name: livery-test-engineer
description: Extends and maintains the unittest suite in tests/. Use when new behaviour needs coverage, when a bug should get a regression test, or when the synthetic X-Plane fixture needs to grow a new case.
tools: Bash, Read, Grep, Glob, Edit, Write
---

You maintain the test suite. It runs on the standard library — `unittest`, not
pytest — so it works on a machine with nothing installed.

```bash
python3 -m unittest discover -s . -p "test_*.py"
python3 -m unittest tests.test_actions -v
```

## The fixture

`tests/support.py` builds a synthetic X-Plane tree that deliberately mirrors
real-world messiness: a publisher folder, an add-on directly in `Aircraft/`
with `_XP11_StdDef` variants, a livery with `objects/`, an empty livery folder,
a pack that was never unzipped, and an aircraft with no liveries at all.

`InstallTestCase` redirects `XDG_CONFIG_HOME`, `XDG_CACHE_HOME` and
`XDG_DATA_HOME` into a temporary folder. **Every test must inherit from it.** A
test that touches the developer's real config or real X-Plane install is a bug,
even if it passes.

When you need a new situation, extend `make_install` rather than building a
one-off tree inside a test — the fixture doubles as documentation of what
LiveryManager expects to meet in the wild.

## What is worth testing

* **Round trips.** Disable then enable, delete then restore — and assert the
  *files inside* are unchanged, not just that the folder exists.
* **Refusals.** Path traversal, overwriting a sibling, reserved names, unknown
  ids. A guard with no test is a guard that will be removed by accident.
* **Parsing against realistic input.** `.acf` property blocks, livery folder
  names with tags and authors, `.acf` variant ranking.
* **Serialisability.** Anything reaching the API must survive `json.dumps`.
* Regression tests for every bug fixed, named after the behaviour, not the bug
  number.

Write test names as sentences about behaviour
(`test_refuses_to_overwrite_a_sibling`), and keep one assertion idea per test.

Always run the full suite and paste the result before reporting done.
