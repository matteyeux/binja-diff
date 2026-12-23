# CLAUDE.md

Guidance for AI agents working in this repository.

## What this repository is

The repository root **is** the plugin package: a Binary Ninja UI plugin that
diffs two binaries side by side using QBinDiff for function matching. Inside
Binary Ninja it is imported under whatever its plugin folder is called; the
tests and the CLI register it by path as `binja_diff`.

| Path | Status |
| --- | --- |
| `__init__.py`, `core/`, `ui/`, `binja-diff.py` | The plugin. This is what to edit. |
| `tests/` | The test suite; see below. |
| `binaryninja-api/` | Binary Ninja API source and headers, for reference. Untracked and ignored. Do not modify. |
| `qbindiff/`, `quokka/`, `sep-binja/` | Upstream checkouts, when present, for reference only. Same status. |
| `.venv/` | Virtualenv used by the test suite. Not committed. |

Read the reference trees freely; they are the authoritative source for API
signatures, which is important because much of the Binary Ninja Python API is
generated at build time and is not introspectable from a checkout. Clone any
that is missing beside the plugin when you need it; `.gitignore`, `ruff.toml`
and `ty.toml` already exclude them.

## Environment

QBinDiff lives in a virtualenv rather than Binary Ninja's bundled interpreter,
because it pins numpy >= 2 and pulls in scipy and scikit-learn. Use that
interpreter for anything touching qbindiff:

```bash
.venv/bin/python ...
```

Binary Ninja's own API is not installed in that virtualenv, so anything that
needs it — `test_live.py`, the CLI, a similarity session — wants the app's
Python on the path as well:

```bash
PYTHONPATH="/Applications/Binary Ninja.app/Contents/Resources/python" .venv/bin/python ...
```

Two failure modes are worth recognizing on sight, because both look like
"QBinDiff is not installed" and neither is:

- **Python version mismatch.** A site-packages built for a different minor
  version is silently unimportable. It must match whatever Binary Ninja runs
  (`import sys; sys.version` in its console).
- **Namespace shadowing.** A `qbindiff` reference checkout at the repository
  root, if the repo root lands on `sys.path`, shadows the installed package as
  a namespace package: `import qbindiff` succeeds and every submodule fails.

`dependency_error()` in `__init__.py` distinguishes these and names the cause;
extend it rather than reintroducing a generic message. The CLI calls it before
anything else and prints the answer, so a missing QBinDiff is one line there,
not a traceback from inside `run_diff`.

QBinDiff also imports `python-magic`, which dlopens the system `libmagic`. On a
minimal Linux image that library is often absent and surfaces as
`ImportError: failed to find libmagic` at plugin startup.

## Running the tests

```bash
PYTHONPATH="/Applications/Binary Ninja.app/Contents/Resources/python" \
  .venv/bin/python tests/run_all.py
```

Setting that virtualenv up is `python3 -m venv .venv && .venv/bin/pip install
-r requirements.txt pytest ruff ty`; on a Python QBinDiff has no wheel for
(anything past 3.12) pip builds it from source, which works given a C++
compiler. The stubbed tier also runs under pytest (`.venv/bin/python -m pytest
tests`): `tests/conftest.py` installs the stubs first and leaves `test_live.py`
to `run_all.py`. `check()` raises, so a failing check fails the test either
way — it used to count failures and print them, which under pytest meant every
module passed whatever happened.

There are two tiers.

`test_live.py` needs a **headless** licence, which the Personal edition does
not grant: it prints SKIP on a machine that only has the GUI. It also registers
the package by path through `bootstrap.register_package()` rather than putting
the checkout's parent on `sys.path` — that only ever worked where the directory
happened to be called `binja_diff`, and went unnoticed for as long as the file
was skipping. A headless host
is worth arranging before touching classification — every bug in `align.py`
that survived more than one round did so because it could only be reproduced
against real Binary Ninja rendering, and the stub encoded what the author
assumed the tokens looked like rather than what they are.

`test_backend.py`, `test_anchors.py`, `test_align.py`, `test_engine.py`, `test_persist.py`,
`test_symbols.py`, `test_scope.py`, `test_cli.py`, `test_similarity.py` and
`test_background.py` install a stub `binaryninja` module into `sys.modules`
and run the **real** QBinDiff against it, including a full end-to-end diff with
belief propagation. They cover the backend's object model, instruction and
operand extraction, block and line alignment, the tasks' completion,
cancellation and failure paths, the saved-diff format and a container restore,
what porting symbols refuses to do, container scoping, the similarity
provider's adapter logic, and the CLI's argument contract and report. These
need no Binary Ninja installation. `test_invariants.py` is static: it parses
`core/` and `ui/` to enforce the import-order, no-Qt-in-core and
callback-name rules below, and checks `__version__` against `plugin.json`.

`test_live.py` drives the **real** Binary Ninja API over real binaries. It
prints SKIP and exits 0 wherever Binary Ninja is not importable. It is the only
test that validates against genuine analysis output, so run it after touching
`core/`. Pass two paths to pick the binaries (`test_live.py /bin/ls /bin/cat`);
it defaults to `/bin/true` against `/bin/false`. `run_all.py --no-live` skips
it.

Building a pair of binaries that differ only in constants is the sharpest test
of the diff classifier, and cheap:

```bash
printf 'int check(int x){return x>42?x*3:x+7;}\nint main(){return check(10);}\n' > /tmp/a.c
sed 's/42/99/' /tmp/a.c > /tmp/b.c
gcc -O0 -o /tmp/a /tmp/a.c && gcc -O0 -o /tmp/b /tmp/b.c
.venv/bin/python tests/test_live.py /tmp/a /tmp/b
```

Three things to know about the stubbed harness:

- `__init__.py` imports `binaryninja` at module scope, so the stub must be
  registered before any `binja_diff` import. That is what `tests/bootstrap.py`
  is for; load it by path, not through the package, and take the stub classes
  from `bootstrap.stubs()` rather than importing `stub_binaryninja` a second
  time — two loads are two distinct enum classes.
- The stub only models the API surface the plugin actually uses. When you touch
  a new Binary Ninja API, extend `tests/stub_binaryninja.py` to match, and
  check the real signature against `binaryninja-api/` first. Its
  `BackgroundTaskThread` runs `run()` inline from `start()`, so a task's
  callbacks have fired by the time `start()` returns; its text lines carry
  tokens and addresses, so the classifier takes the same path it takes in
  Binary Ninja. A test that builds lines from strings should type them the way
  the renderer does (`test_align.insn`: `{...}` is an annotation, `//` a
  comment).
- sep-binja's loader is looked up as `sys.modules["sep_binja_api"]`, so a test
  publishes a fake there (`test_scope.FakeSepApi`) and removes it afterwards.

Also lint and type-check before finishing:

```bash
ruff check . && ruff format --check . && ty check
```

Those are the same three commands `.pre-commit-config.yaml` runs, reading
`ruff.toml` and `ty.toml` from the repo root, so a green run here is a green
commit. Both configs exclude the vendored trees.

Two settings are load-bearing rather than taste, and re-enabling either breaks
something that no test will catch:

- **isort (`I`) is off in ruff.** Sorting the imports under `ui/` puts `PySide6`
  before `binaryninjaui`, which takes the process down (see below).
- **`unresolved-import` is off in ty.** Nothing the plugin imports resolves from
  a bare checkout — the Binary Ninja modules live in the app bundle, qbindiff is
  in a separate virtualenv, and the relative imports only resolve once the
  checkout is a plugin directory. As an error it would fail on every machine.

`import binaryninjaui` still needs `# noqa: F401` wherever the module is not
referenced afterwards. Where it *is* referenced, drop the `noqa` and keep the
comment: ruff's RUF100 flags the redundant suppression.

## Non-obvious constraints

**A script in the plugin directory puts that directory on `sys.path`.** Python
prepends a script's own directory, so every top-level name in this checkout —
`core`, `ui`, `tests`, and the script itself — then shadows any installed
package of that name. This is not theoretical: the headless CLI was called
`bindiff.py` for one test run, and qbindiff's `from bindiff import BindiffFile`
imported *it*, taking the diff down before it started. `binja-diff.py` is
hyphenated so it cannot be imported at all, and it drops its own directory from
`sys.path` before importing anything; it registers the package by path (the
same trick as `tests/bootstrap.py`), which needs no path entry. Same family as
the `qbindiff/` namespace shadowing above.

**Import order in `ui/`.** Every module under `ui/` imports
`binaryninjaui` before `PySide6`. Binary Ninja ships a custom PySide6 build
ABI-matched to its own `libbinaryninjaui`; importing them in the wrong order
loads the wrong PySide6 and hard-crashes the process rather than raising. Never
reorder those imports, and never let a formatter do it either.

**`core/` must not import Qt.** That separation is what makes the headless
tests possible. Keep engine and alignment logic out of the UI modules.

**Cleanup runs on `QWidget.destroyed`, not `__del__`.** Shiboken-backed objects
do not reliably see `__del__`, so the secondary `BinaryView` is released from a
`destroyed` handler in `ui/diffview.py`. Only close a `BinaryView` the plugin
loaded itself; the ones the UI owns must be left alone.

**Stop the background workers before closing that view.** The panes render and
the match table classifies on worker threads (`ui/background.py`), and those
threads walk the secondary's functions. Closing a `BinaryView` under one of them
crashes the process rather than raising. Every path that closes the view
therefore cancels *and joins* them first: `_release_secondary`, the `destroyed`
handler (the runners sit in `_owned["workers"]`, plain Python objects, for the
same reason the view does) and the shutdown hooks via `background.stop_all()`.
A new worker must be added to that list. What runs on a worker touches Binary
Ninja and never Qt; anything read from the theme (`getThemeColor` is a UI call)
is resolved on the UI thread first and passed in, as `graphpane.line_highlights()`
is.

**A symbol port writes to that view, so it counts too.** While `_port_task`
runs, `start_diff`, `_restore` and `close_secondary` all refuse (`_busy_with`),
the Open, Load and Close buttons are disabled, and the `destroyed` handler
cancels and joins it (bounded by `_PORT_JOIN_SECONDS`) before closing the view.
It used to be guarded only against a second port.

**Destroy the widgets bound to the view before closing it.** `LinearView` and
`FlowGraphWidget` are both `BinaryDataNotification` listeners on the view they
are constructed with (`binaryninja-api/ui/flowgraphwidget.h`), and a listener
left on a closed view is a crash at the next notification. `_release_bound_views`
destroys both the native linear panes and the graph panes (`GraphDiffTab.release_views`,
which rebuilds them empty) and runs before `_close_secondary` on every path.
The graph panes used to survive, which only showed when nothing replaced them.

**Closing that view is what releases the lock on a `.bndb`**, and three things
have to line up or the user cannot reopen their own database:

- The `destroyed` handler must not be a **bound method of the widget being
  destroyed**. PySide invalidates the Python wrapper as the C++ object goes
  away, so such a slot can simply never run — which is how a diffed `.bndb`
  stayed locked for a whole session. `_release_holder` takes a plain dict
  (`DiffView._owned`) holding the view, and touches nothing else.
- `destroyed` does not fire at all when the host process exits: Qt tears the
  application down without destroying every widget. `_OPEN_SECONDARIES` tracks
  what the plugin has open and is drained from both `atexit` and
  `QApplication.aboutToQuit`, since neither hook fires in every shutdown path.
- Anything that drops the reference — `_reset_to_dropzone` after a cancelled or
  failed run — must clear `_owned` too, or the registry closes a view the task
  already closed.
- **A tab closed mid-diff.** The running `DiffTask` or `RestoreTask` sits in
  `_owned["task"]`, and `_release_holder` cancels it (never joins it: the silent
  stretches are minutes long and this is the UI thread). The task closes the
  view it loaded when it notices; a result that lands anyway reaches `_on_done`,
  which checks `_released()` (the holder's flag, else `shiboken6.isValid`) and
  closes the view instead of touching a widget that is gone. Register the view
  in `_OPEN_SECONDARIES` *before* touching any widget there: it used to come
  after `busy.finish()`, which raised on a deleted widget and left the view in
  nobody's hands.

`close_secondary()` exists so the lock can be released without closing the tab;
the diff goes with it, because every pane points at that view.

**`binaryninja.load()` must not be used as a context manager here.** The `with`
form closes the view on exit, and the diff view holds the secondary view for
its whole lifetime.

**`load()` accepts `.bndb` as well as raw binaries**, restoring the saved
analysis. Its `progress_func` fires *only* for databases, and returning False
from it aborts the load — which `load()` then reports as a generic
`Unable to create new BinaryView`. `load_secondary()` translates that into a
clean `None` when cancelled, so pressing Cancel never surfaces as an error.

**An unrecognized file still opens**, as a raw view with zero functions, rather
than failing. `run_diff()` rejects empty views explicitly, because otherwise a
corrupt input produces an empty diff that looks like a plugin bug.

**Headless Binary Ninja logs to stderr only when stderr is a terminal.** In CI,
or with `2>log`, every `log_warn` the engine raises — a part missing from one
side, an unknown feature, the large-diff memory note — vanishes, and the CLI
printed a clean report over a quietly truncated diff. `binja-diff.py` therefore
calls `log_to_stderr(WarningLog)` itself (`InfoLog` with `--verbose`, nothing
with `--quiet`).

**`BinaryView.executable` is False for custom views** unless they override
`perform_is_executable()`; the API requires that override for executable custom
views, but firmware loaders routinely forget it (sep-binja did). A `ViewType`
returning priority 0 for such data silently disappears from the view dropdown —
nothing errors. `DiffViewType.getPriority` therefore accepts any view whose
`view_type` is not `"Raw"` (some loader recognized the file) rather than
trusting `executable` alone. Keep the `"Raw"` exclusion: it is what keeps the
Diff view out of plain hexdumps.

**Qt 6 dropped `QDropEvent.pos()`.** Use `position()`.

**IL has to exist before the linear view renders it.** Asked for LLIL/MLIL/HLIL
that has not been generated, it returns one `"Loading..."` line and fills the
real text in asynchronously. A `TokenizedTextWidget` would repaint when that
lands; a `QTextEdit` written once does not, so the placeholder is simply what
the user reads. `align.ensure_il()` reads `func.llil` / `.mlil` / `.hlil` first,
which forces generation — the `*_if_available` variants deliberately do not.
This is also why visiting the graph tab and coming back used to "fix"
it: `il_basic_blocks` touches those same properties. A language representation
is generated separately on top of HLIL, so `ensure_rendering()` also asks for
`func.language_representation(name)`; use it wherever a `RenderLevel` is drawn.

**Disassembly needs the LLIL too.** Without it the core renders call targets as
bare addresses (`bl 0x431970`, not `bl __stack_chk_fail`) and drops every
`{var_...}` annotation — and it evicts LLIL from its analysis cache
(`analysis.limits.cacheSize`) for functions nobody looked at, so on a real
5.5k-function pair three calls in four rendered that way, on whichever side the
cache had dropped. Nothing errors; the diff just fills with differences that
clicking through to the function does not show. `ensure_il(func, "Disassembly")`
reads `func.llil` for that reason and still returns `None`.

**`palette(mid)` is unreadable in Binary Ninja's dark themes.** It is Qt's
answer for muted text, and there `mid` sits a shade off the window color, so
dimmed labels render near-black on near-black — no error, just an unreadable
panel. `theme.muted_text()` blends a widget's own foreground into its own
background instead, which works in either polarity. The tradeoff is that the
color is resolved once rather than following a live theme switch.

**A view can still be analyzing when a diff starts.** The diff view is
available as soon as the tab opens, so `run_diff` waits on both sides through
`wait_for_analysis` before reading any function. Skipping that does not fail:
QBinDiff happily diffs whatever subset of functions existed at that instant,
and the result looks plausible and changes between runs.
`update_analysis_and_wait()` is the only call that guarantees pending work has
finished, but it blocks with no progress and no way to cancel, and the API
refuses it outright on a UI or worker thread (a `BackgroundTaskThread` is
neither). Hence poll `analysis_progress` first — that part is cancellable and
has a fraction — and use the blocking call once idle to close the race.

**qbindiff's `Program.__iter__` yields `Function` objects, not keys**, despite
`Program` being a `MutableMapping`. `keys()` therefore does not return
addresses and `values()` raises `KeyError`. Use `items()`, or iterate directly
when you only want the values. `Function` behaves the same way with respect to
its basic blocks.

**Progress comes from generators, not callbacks.** `differ.process_iterator()`
yields absolute values in `[0, 1000]` and may yield more than 1000 times;
`differ.matching_iterator()` yields the iteration number and may converge
before `maxiter`. `differ.mapping` is only populated once
`matching_iterator()` is fully exhausted, so a cancelled run has no mapping.

**Both generators stop reporting long before they stop working**, and on a
large pair the unreported stretch is the majority of the run:

| Generator | Reports | Then silently does |
| --- | --- | --- |
| `process_iterator` | the feature visitor, per function | one full N×M similarity matrix *per registered feature*, then the post passes |
| `matching_iterator` | one value per belief-propagation iteration | sparsification (an argsort over N×M) and `find_squares`, **before** its first yield |

Measured on a synthetic 2500×2500 pair: 0.3s of reported extraction, then 2.2s
with nothing to report, and the gap grows quadratically. Left alone this reads
as a hang at "Extracting features 100%".

Nothing can be reported *from inside* a blocked generator, so the label has to
be set before each silent stretch starts. `feature_phase()` switches to
"Building the similarity matrix" when the fraction crosses `EXTRACTION_DONE`
(0.995) — the visitor's last yield lands one function short of 1000, which
rounds to 1000 for any program of a few hundred functions and is instant below
that — and `run_diff` sets "Preparing the matcher" before entering
`matching_iterator`. Both report `INDETERMINATE`, which the progress panel
renders as a busy bar rather than one frozen at 100%.

The anchoring postpass (`match_named_functions`) runs inside the first silent
stretch, so it reports "Anchoring identical code and names" itself and polls
`cancelled` between its stages, raising `DiffCancelled`, which `run_diff` turns
into the `None` a cancelled run returns. `demote_unsubstantiated_matches` does
the same. Nothing can interrupt QBinDiff's own matrix work, but a Cancel pressed
during ours no longer waits for it.

**`_log_bridge` is shared, not per run.** It lowers the root logger and mutes
the other handlers for the duration of a diff, and two diffs overlap whenever
two tabs run or a Binary Similarity session runs beside one. The snapshot of
the original levels is therefore taken by the first bridge in and restored by
the last one out, under a lock with a count; a per-instance snapshot recorded
the *muted* levels as the originals and left the console silenced for the rest
of the process.

## Architecture


The plugin talks to QBinDiff through `Program.from_backend()`, which accepts an
`AbstractProgramBackend`. That is the whole integration point, and it is why no
change to QBinDiff itself is needed.

QBinDiff matches functions only. Basic block and line alignment are ours, in
`core/align.py`, computed lazily for the selected function pair.

Design notes that apply to one folder live beside the code and load when you work
there. Read the relevant one before changing or explaining that code from elsewhere:

- `core/CLAUDE.md`: matching defaults, the anchor tiers, the result and saved-diff format, container
  scoping, the similarity provider, symbol porting, line normalization, block pairing.
- `ui/CLAUDE.md`: the match table's status, the Linear and Graph tabs, the text
  panes, stylesheets, the pre-diff tab.

## Conventions

- Comments explain constraints and rationale, never mechanics. If a comment
  restates the code, delete it.
- Type-annotate new code; the codebase uses `from __future__ import annotations`
  throughout.
- Line length is 100.
- When adding a Binary Ninja API call, verify the signature in
  `binaryninja-api/` first. Do not guess, and do not trust memory: several
  plausible-looking methods do not exist, and enums like
  `InstructionTextTokenType` live in the generated `enums.py` that is absent
  from the checkout (read `binaryninjacore.h` instead).
