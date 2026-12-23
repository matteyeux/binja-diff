# ui/

Constraints that apply everywhere are in the root `CLAUDE.md`.

### The match table's status is not the similarity

`MatchRow.similarity` is QBinDiff's own score, and it says nothing about the
text: a pair reaches 1.0 with every address in it changed, and 0.0 while being
the same function.

That second case is worth knowing precisely, because it looks like a bug.
`QBinDiff.get_similarities` **overrides** the base implementation and does not
report the matrix the matching used at all: it recomputes a MinHash per
function where each *whole basic block* is one shingle, holding that block's
concatenated mnemonics, and returns the Jaccard. Blocks therefore match exactly
or not at all. A single-block function that gained one instruction shares no
shingle with its own previous build and scores **0.000** — measured on a real
pair, 77 instructions against 84 in one block each, zero shingles in common —
while `confidence` stays 1.0 because belief propagation paired it correctly
from the call graph. Because it is recomputed for reporting, no matching
parameter changes it: `--sparsity 0.0` leaves it at 0.000.

Three things follow. `PortOptions.min_similarity` is compared against *this*
number, so a threshold of 0.9 silently refuses to port names for exactly the
functions that changed a little — which is why porting from the match table's
context menu sets the floor to zero. The Status column has to come from the
per-line classification below, never from this score. And the table's **Similarity**
column is `align.text_similarity()`, not `MatchRecord.similarity` — the share of non-`GAP` rows that are
`EQUAL` or `MINOR` — computed in the same pass as the status and cached beside
it, so it costs nothing extra. The pair above reads 87% there against 0.000
from QBinDiff. Sorting that column falls back to QBinDiff's score for rows
nobody has looked at yet, for the same reason the Status column sorts on
similarity: asking every row at once would classify the whole table on the UI
thread. The Status column used to print "identical" for `similarity >= 0.999`,
which contradicted the pane the user opened next — every line marked `~`.

`align.classify_pair()` folds the per-line statuses into one verdict
(`IDENTICAL` / `MINOR` "offsets only" / `CHANGED`) and hands back the rows it
used, so the Status cell and its tooltip cannot disagree. Three consequences to
preserve:

- **The status is computed from the basic blocks, never from the linear view.**
  `function_instruction_lines()` concatenates each block's `disassembly_text` —
  the same source the graph pane uses, and the one that was right throughout.
  The linear rendering carries the prototype, arrives asynchronously, and hands
  back lines *without tokens* until something else has drawn the function; no
  tokens means `shape_signature` cannot answer, which demotes "same operation,
  different registers" from `~` to a full rewrite. That is why every match-table
  row read "changed" until it was clicked, and why nothing but clicking fixed
  it. Block text has none of those properties, and it makes `classify_pair`
  testable against the stub.
- **It is cached per address pair and filled from two directions.** A
  `BatchRunner` classifies every matched pair in the background once a result
  is set, posting batches back to the UI thread; that is what feeds the summary
  bar above the table. `data()` still classifies a visible row the pass has not
  reached, so the rows on screen never wait for it. Doing it all *before*
  showing the table is what must not come back: that means disassembling both
  binaries in full first. `MatchTableModel.set_result` cancels the pass and
  clears the cache — porting symbols changes call-site text, and therefore some
  verdicts. The verdict (`_verdict`) carries the tooltip text too, built from
  the rows while they exist; `explain()` used to align the pair again on hover,
  on the UI thread. A pair that renders nothing when painting asks goes into
  `_unrendered` and is not asked again per repaint; the background pass retries
  whatever came back `None` once, at the end (`_retry`). Row colours are
  resolved from the theme once (`_row_color`), and a batch repaints only the
  rows it concerns (`_row_of`).
- **Sorting and filtering read the cache only** (`cached_status`), never
  classify. Both ask about every row at once, which on the UI thread hangs
  exactly as long as the eager version would. Unclassified rows sort after every
  verdict, and a status filter grows as batches land. The proxy's
  `dynamicSortFilter` is off, so a batch never re-sorts rows out from under the
  reader; `_on_classified` re-applies only a status filter, and re-sorts
  **once**, when the pass finishes, if the sort column is a verdict column —
  keeping the current row in view. With dynamic sorting off a model reset also
  leaves the proxy in source order while the header still shows a sort, so
  `MatchTable.set_result` sorts explicitly by the header and re-selects the
  pair that was current (a port refreshes the result and must not jump to row
  0). The header's indicator starts on Status ascending, which is the order a
  fresh table was always in: unclassified rows tie and fall back to QBinDiff's
  score. The `UserRole` key is computed per column; building all seven to index
  one multiplied every sort by seven.

`FunctionStatus.UNKNOWN` ("unclassified") is the escape hatch above
`MAX_CLASSIFY_INSTRUCTIONS`; keep it, or one enormous function stalls painting.
`align.edit_pattern()` fingerprints non-minor edits for UI repetition counts.
It preserves literal values and resolved targets, and a repeated pattern must
never silently downgrade a `changed` verdict: a small repeated patch can be
security-relevant in every caller.

### Each tab remembers the pair it shows

`DiffView._refresh_current_tab` runs on every tab switch and asks the current
tab for the selected pair again. Each tab keeps `align.render_key()` of what it
last delivered (`_shown`) and returns early for the same pair in the same view;
a Graph/Linear toggle on a big function used to lay out both graphs again.
`_reload` (a view change) clears `_shown` before asking, and so do `clear`,
`set_views` and `release_views`. Functions are keyed by view and start, not by
object: the API hands out a fresh wrapper per lookup.

### The Linear tab is Binary Ninja's own view, painted by a render layer

`ui/nativelinear.py` puts two native `LinearView`s side by side —
`setSingleFunctionView(True)`, `navigateToFunction`, `setILViewType` — so the
tab has everything a normal linear view has: token highlighting, following a
call, renaming, commenting. Such a view draws what the core produced and
cannot be handed a colour, so the diff reaches it through `ui/difflayer.py`, a
`RenderLayer`. It is **enabled by default**, not switched on per widget:
`toggleRenderLayer` keeps its state somewhere the headers do not say, and
calling it for the second pane left that pane uncoloured. Scoping comes from the
registry instead: the layer only touches functions a diff has registered with
`set_paint` (keyed by view and function start), and those are unregistered as
soon as the selection moves on.

Lines are keyed with the margin stripped: `instruction_tokens` drops everything
before the `AddressSeparatorToken`, which is where the reader's address column
(`AddressDisplayToken`), opcode bytes and tags sit. With the address column on,
no key matched, so no padding went in and only lines found by address fallback
were coloured.

The layer also inserts blank lines opposite lines only the other side has, so
the two views stay row for row and their scroll bars can be mirrored. Rows are
aligned from a default-settings rendering and the widget renders with the
reader's, so lines are matched by `line_key` (address plus instruction text).
Padding goes before the next line whose key is unique, else after the last one
that was: a key that repeats (blank lines, mostly) cannot say which occurrence
it means, and dropping that padding shifts every row below it —
`test_live.test_diff_layer_keeps_the_sides_aligned` pins it.

A `LinearView` holds its `BinaryView` and listens to it, so `release_views()`
destroys both widgets before `_release_secondary` closes the view. The text
rendering below is the fallback, chosen when the bindings lack
`setSingleFunctionView`, or the layer failed to register.

**Sync** (`ui/cursorsync.py`, in both the Graph and the Linear tab) moves the
other side to the line matching the one clicked. Neither native widget signals
a cursor move, so it filters the viewport's clicks and the widget's keys, reads
`getCurrentOffset()` on the next event-loop turn, and maps the address through
`align.address_pairs` / `align.counterpart`. Moving the other side produces no
input event, which is what keeps it from bouncing back. The Graph tab moves the
other side with `FlowGraphWidget.showAddress(address, select, center)`, not
`navigate()` or `navigateToFunction()`: its graphs are ours, built by
`create_graph`, and navigation proper (history, a lookup of the function) left
the cursor where it was.

### The fallback text panes render themselves, on purpose

`ui/textpane.py` builds a `QTextEdit` instead of using Binary Ninja's
`TokenizedTextWidget`. That widget has **no per-line background**: the only
highlight it knows about is the token under the cursor, and it silently ignores
`DisassemblyTextLine.highlight`. Setting that attribute is not an error and not
a no-op you can detect at runtime, so the diff colors simply never appeared
while the gutter markers did. Do not "simplify" this back to
`TokenizedTextWidget` without a replacement for the row background.

The tradeoff is that foreground colors must be fetched explicitly with
`getTokenColor(widget, token.type)` (cached per token type, since a single
function repeats the same handful thousands of times) rather than coming for
free. `theme.background()` is also forced onto the widget's `Base` palette role
because `theme.line_color()` blends its tints against that exact color; if the
widget used the default base, every highlight would be slightly wrong.

`FlowGraphNode.highlight` in `ui/graphpane.py` is a different story: the flow
graph widget does render it, which is why the basic block view worked all along.

### Graph nodes: tint lines, not the whole block

The graph colors differences and nothing else. `block_highlight(status, side)`
returns a color for `UNMATCHED` only and `None` for everything else, so:

- **identical** blocks are left plain — the common case, and noise if filled;
- **changed** blocks are left plain too, because the differing instructions are
  tinted individually via `DisassemblyTextLine.highlight` on
  `FlowGraphNode.lines`, which the core stores and the widget renders;
- **unmatched** blocks are the one whole-block fact worth a fill, and the fill
  depends on the side: red for a block only the primary has (removed), green
  for one only the secondary has (added) — the colours of a removed and an
  added line, and what `core/similarity.py` does too. It used to be red on both
  sides, so an added block looked like a deleted one.

Callers must treat a `None` from `block_highlight()` as "leave the node alone";
it is not an error. The graph grades lines exactly as the text panes do,
`MINOR` included, in the same colours and with the same legend entries. It used
to fold `MINOR` into `CHANGED`, on the grounds that nodes have no room for the
`~` / `!` markers; but the tab has a legend, and with comments, resolved
symbols and moved targets graded correctly `~` is now mostly rebase churn —
painting it as a modification made a function with nothing modified look
edited, and made the graph disagree with the Linear tab about the same line.
`graph_line_color()` stays separate from `line_color()` because the graph blends
against `graph_background()`.

The header's `blocks: 2 identical · 3 operands only · 1 only in secondary` is
`align.summarize_blocks()`. It counts both sides — it used to read
`alignment.left_status` alone, so an added block never appeared in it — and
grades a changed block by `classify_rows` so "operands only" matches the blue
lines inside the node rather than being counted as a change.

Statuses must be computed from **the node's own lines**, never from
`BasicBlock.disassembly_text`. A node prepends a symbol label (`main:`) that the
basic block's text does not have, and only for some blocks, so the two
renderings are off by a varying amount and index-zipping silently tints the wrong
instructions. `align_line_statuses()` takes the lines you intend to color for
exactly this reason, and `highlight_lines()` requires the same list object that
produced the statuses because the `lines` getter builds fresh objects per call.
`test_live.test_graph_line_highlighting` pins both the length agreement and the
fact that the highlight survives the round trip through the core.

### Qt type selectors in stylesheets match subclasses

`ui/dropzone.py` styles its card through `#binjaDiffCard`, an id selector, not
`QFrame`. A bare type selector also matches every *subclass*, and `QLabel`,
`QSplitter`, `QAbstractScrollArea` and others all derive from `QFrame` — so
`setStyleSheet("QFrame { border: 2px dashed ... }")` drew a dashed border around
each individual label rather than around the panel. Prefer an id selector, or
`.QFrame` if you really want exact-class matching.

### The pre-diff tab is a three-page stack

`ui/diffview.py` switches a `QStackedWidget` between the drop prompt, the
progress panel and the results. Keep them mutually exclusive: an enabled "drop a
binary here" panel sitting on screen during a 30-second diff invites a second
drop that `start_diff` then refuses with a dialog.

`start_diff` calls `_release_secondary` followed by `_clear_results`, and the
order is not incidental. `_release_secondary` closes the previous secondary
`BinaryView`, which the old `DiffResult` and every pane still hold references
to, so failing to clear them leaves widgets pointing at a closed view.
