# core/

Constraints that apply everywhere are in the root `CLAUDE.md`.

### Matching defaults are measured, not guessed

`DiffOptions` and `feature_extractors()` were tuned against symbol ground truth:
three Lua pairs (a small patch, `-O1` vs `-O2`, and 5.3.6 vs 5.4.3), with
FuncName and the name anchors disabled so the result is what a stripped diff
gets. Runs are deterministic, so small differences there are real. Wrong
matches, patch / compiler / version:

| Setting | Wrong matches |
| --- | --- |
| QBinDiff's sparsity 0.6, with `addr` (former defaults) | 2 / 4 / 45 |
| sparsity 0.15, `imp`, without `addr` (current) | 0 / 3 / 32 |

Only sparsity moved the result. tradeoff, epsilon, `canberra`, StrRef, MDIndex
and the graph features each changed it by a few matches either way. Things
that *look* like improvements and are not, all measured:

- **`addr` stays out.** Every numeric feature is compared as
  `|x - y| / (|x| + |y|)`, so two addresses in one 64-bit image score ~0.9999
  whatever they are. At 0.6 removing it was a wash; at 0.15 it is the
  difference between 2/5/39 and 0/3/32.
- **`children` keeps call targets that are no function.** Binary Ninja reports
  synthetic `__builtin_*` and `__got` slots as callees. Filtering them out of
  `children` cost 0/3/32 -> 2/5/38: ChildNb counting them is signal. The one
  consumer that cannot cope is QBinDiff's ImpName (KeyError on the lookup),
  which is why `imp` is registered as `backend.ImportCalls`. LibName (`lib`)
  has the same flaw and is not offered.
- **QBinDiff's confidence cannot filter matches.** It is ~1.0 for wrong
  matches too, and every function removed between versions is paired with
  something.
- Pinning pairs with identical feature vectors, unmatching on low feature
  similarity, and re-pairing doubtful matches by `align.text_similarity` were
  all tried; none helped, and the last made results worse.

The cost of 0.15 is matching time, about 2-2.5x. `scale_options_for_size`
keeps that bounded with `CANDIDATE_BUDGET`: the number of candidate pairs the
old 0.6 admitted at 10k x 10k. Below that budget the default applies; past it
sparsity rises just enough, reaching exactly 0.6 at the threshold, so no diff
below 10k functions is less accurate or more expensive than before. Above 10k
the 0.99 row-wise switch is unchanged.

`engine.DISTANCES` is the list of QBinDiff distance names both front ends
offer; the CLI keeps a copy (its parser runs before anything can import
qbindiff) and `test_cli` checks both against the real enum. "correlation" was
offered for a while and does not exist in QBinDiff.

### Anchors decide most pairs before the matcher runs

`core/anchors.py` fixes pairs inside `match_named_functions`, strongest evidence
first: identical bytes, the same code with its addresses masked, verified names,
the same strings, same code beside a pair, what two copies of one function call,
the same code but for its constants, and similar code between the same two anchors. Belief propagation gets what is
left, which is why it is also several times faster.

Measured on OpenSSL 3.5 against 4.1 (arm64, exported and local symbols as ground
truth, names hidden from the diff, functions fed through the test stub rather
than Binary Ninja). Wrong / missed pairs:

| Input | Known pairs | Before | With anchors |
| --- | --- | --- | --- |
| libssl | 2595 | 261 / 38 | 63 / 4 |
| libcrypto, first 2500 functions | 2240 | 506 / 54 | 27 / 11 |
| libcrypto, 2000 more, not used for tuning | 1677 | 341 / 32 | 80 / 11 |
| libssl with its symbols visible | 2595 | 47 / 2 | 17 / 2 |

On two SEP firmwares (26.6.1 against 27.4b1, 13 shared modules, function starts
recovered by the harness) there are no symbols, so the answer key was the strings
exactly one function uses on each side, hidden from the diff: 235 of 242 right
before, 237 after. That key only reaches functions that log, which were already
easy. The gain there is time: `sks` (2920 x 3033) went from 130 to 8 seconds.

An anchor is final, so precision is what matters. Things to preserve:

- **`neighbours` runs before `callees` and `unique_outline`.** Seeded from either
  it chains along runs of identical stubs one position off: 3 right and 22 wrong
  from callees, 14 wrong instead of 1 from outlines.
- **`unique_outline` runs before `gaps`.** A function that moved out of its gap
  leaves a hole that something merely similar fits into; the firmwares did this,
  OpenSSL hardly does.
- Letting a clear best match override the order inside a gap looks right and is
  not: it cost matches on all three OpenSSL inputs and gained nothing overall on
  the firmwares.
- **Gaps are aligned in order, not best score first.** Two-instruction accessors
  tie on every score; only their place in the run tells them apart.
- **`names_agree` vetoes a tier** when either symbol exists on the other side
  under a different function. A plain rename is still allowed.
- **Shapes are recorded during feature extraction** (`BlockShape`, filled by
  `BasicBlockBackendBinja.instructions`), because walking every instruction a
  second time is a second disassembly. The masked text keeps genuine constants;
  an immediate counts as an address only where the instruction has a data
  reference or builds a page address.

### Corrections live on the result

`DiffResult.unmatch()` and `set_match()` are how the table's context menu
breaks or makes a pair. Both move `FunctionRef`s between `matches` and the two
unmatched lists and `reindex()`; `set_match` frees whatever pair either side
was in first. A hand-made pair is a `MatchRecord` with `manual=True`,
`similarity=0.0` and `confidence=1.0`: the matcher's score does not exist for
it, so `pairing_needs_review` is skipped for manual rows and the Confidence
column prints "manual". The flag is the optional seventh element of a saved
match row — left off the rows the matcher made, so old files read unchanged.
`_take` looks the indexes up by side name on each step rather than through a
dict captured beforehand: `unmatch` rebuilds them, and a captured one is stale.

`core/context.py` answers "what else did this change touch": callees compared
*through the diff* (a callee counts as shared when the result pairs it with a
callee of the other side, or when an unmatched target sits at the same address
on both — a builtin, a GOT slot), and strings by value. Strings cost a
data-reference lookup per instruction, so it runs for the pair under the mouse
(`MatchTableModel.context_of`, cached) and under the CLI's `--context`, never
in the classification pass.

### A DiffResult holds records, not qbindiff objects

`DiffResult` copies the address, name, similarity and confidence out of each
`Match` instead of keeping the `Mapping`. Two reasons, and both are easy to
undo by accident:

- qbindiff's `Match` points back at the two `Program` graphs, which own every
  feature vector extracted during the diff. Holding one keeps tens of megabytes
  alive for the lifetime of the view, in order to read an address.
- A result made of plain records is serializable, which is what `core/persist.py`
  saves. Re-introducing a live qbindiff object into `DiffResult` breaks saving,
  not just memory use.

`nb_match` and friends are therefore properties of `DiffResult`; they used to be
read off `mapping`.

### Saved diffs, and what a saved diff cannot contain

`core/persist.py` serializes a `DiffResult` to JSON and stores it either as a
metadata string on the primary `BinaryView` or in a `.bndiff.json` file — same
payload, two sinks. Restoring re-opens the secondary binary (a `RestoreTask`,
because analysis is slow) and rebuilds the result from the file; nothing below
function level is stored, since alignment is recomputed on selection anyway.

Three constraints worth knowing before touching it:

- **`store_metadata` reaches disk only when the database does**, and a view that
  was never saved as a `.bndb` has no database at all — `store_metadata` still
  succeeds there, in memory. `is_persistent()` exists so the UI can say which
  case the user is in rather than promising a diff that will not survive.
- **A saved diff is addresses and nothing else**, so it silently pairs the wrong
  functions if a binary was rebuilt underneath it. `ViewInfo.differences()`
  fingerprints both sides (name, size, function count) to catch that. The
  primary can be checked before restoring; the secondary only after it has been
  loaded, which is why one is a prompt and the other a log warning.
- **`DiffResult.timings` is not saved**, on purpose. It describes the run that
  produced a result, not the result, and a restored diff sets it to its own
  load time. Writing the original phase durations into the file would put a
  "matched in 12 minutes" next to a restore that took twelve seconds.
- **The format is versioned and validated.** `from_dict` rejects a payload that
  is not ours or is newer than `VERSION`, because the metadata store and a
  `*.json` file are both places where someone else's data can turn up. Keep
  additive changes tolerant (`data.get`) rather than bumping `VERSION`.
- **A container diff saves its scope.** `DiffResult.scope` names the kexts or
  SEP modules the diff covered (`region_name`, or what `mirror_loaded`
  mirrored) and `SavedDiff` carries it as the additive `scope` key. A container
  holds no code until a part is mapped in, so `RestoreTask._restore_scope` maps
  those parts into *both* views (`scope.ensure_named_loaded`, one batch, one
  analysis) and waits for analysis before `to_result`; without it every saved
  address resolved to nothing and the whole table read as missing. A part the
  file no longer has fails the restore by name.

### Diffing one kext, or one SEP module

Matching is quadratic, so a kernelcache is not a slow diff, it is one that does
not finish: 256 kexts against 256 kexts. `core/scope.py` cuts the input to one
part, which brought an iPhone kernelcache pair down to **41 seconds for
`AppleSEPManager`** (2490 functions).

Both container formats are lazy, and that is what makes this cheap — but they
are loaded differently, and only one can be loaded at all:

- **Kernelcache** (`KCView`). A view starts with *zero* functions;
  `KernelCacheController.apply_image()` maps a kext in on demand. Public core
  API, reachable from any `BinaryView`, so `ensure_loaded()` really loads.
  Membership is asked of `get_image_containing()` rather than computed: an
  image announces where its header sits and nothing more.
- **SEP firmware** (sep-binja's `SEP Firmware` view). Also lazy, but its
  `load_module()` lives on the view's *Python* object, and `binaryninja.load()`
  hands back a generic `BinaryView` wrapper — `BinaryViewType.open()` returns
  `None`, and re-constructing the view raises "view type not registered".
  sep-binja closes that gap itself: `sep_api.py` keeps a weak registry of live
  views keyed by **the address of the core object** (every wrapper of one view
  shares it) and publishes itself as `sys.modules["sep_binja_api"]`. Looked up,
  never imported — the plugin's module name is whatever folder it was installed
  under, and importing its package pulls in the UI half. With it a module loads
  on demand exactly like a kext; without it only already-mapped modules appear,
  derived from the sections sep-binja leaves behind
  (`module:segment:section`), and `ensure_loaded()` reports False rather than
  pretending.

**Analyze a container after mapping its parts in, never before.** Binary
Ninja's initial analysis runs once, and a lazy container has no code in it at
that point; segments mapped afterwards get only what recursive descent reaches
from an entry point, never the linear sweep. Measured on a 26-module SEP image,
same file and same code both ways:

| How the 26 modules were mapped | Functions |
| --- | --- |
| all of them, then analyze once | 31499 |
| one at a time, analyzing after each | 26959 |
| analyze first, then map them all | 26896 |

The middle row is the trap inside the trap: mapping a part is not what costs
the functions, *completing an analysis* is, so a loop that settles the view
after every part is barely better than analyzing up front. Hence
`ensure_all_loaded()` takes a list and analyzes once, `sep_api.load_modules()`
is plural for the same reason, and `ensure_loaded()` is the one-element case
rather than the primitive. Nothing errors, and `reanalyze()` does not recover
the difference (it re-analyzes the functions that exist; the missing ones were
never created).
Hence `load_secondary()` returns an unloaded container *without* analyzing it
and leaves that to `wait_for_analysis`, once `scope`/`mirror_loaded` has
mapped something in. The primary in the GUI is Binary Ninja's own view and is
analyzed before the plugin ever sees it, so a whole-container diff started
there compares the smaller function set; the headless CLI opens both sides
itself and does not.

**Regions are matched by name, never by address.** The picker runs against the
primary alone, before the second binary is opened — which is the point, since
offering the choice must not require analyzing 268 MB twice. Enumerate them
once per operation (`regions_by_name`): a lookup per part constructs a
controller and walks every image, which over 256 kexts was quadratic.

**Size and sanity-check the diff on the programs, not the views.** `run_diff`
builds the two scoped `Program`s first, then rejects an empty one ("contains no
functions in AppleSEPManager") and calls `scale_options_for_size` on their
lengths. Reading `len(bv.functions)` instead gave a 2k-function kext inside a
view with 10k loaded functions the large-diff sparsity, and let an empty part
through the guard.

**"Everything" cannot mean "leave both views alone."** A container holds no
code until something maps it in, and the secondary is opened by the plugin
seconds earlier, so an unscoped diff of two containers would compare nothing
against nothing — which surfaced as `run_diff`'s "contains no functions", an
error about an unreadable file for a file that read fine. `mirror_loaded()`
resolves it in the only direction that carries information: the primary is
whatever its owner already loaded, so its parts are mirrored onto the secondary
by name. An untouched primary has no parts to mirror, and there "everything"
falls back to loading the file in full — for SEP, via `load_all_modules` in
sep-binja's API (26 modules, bounded). A kernelcache is refused there instead,
and says why: 256 kexts is exactly the diff scoping exists to prevent.

### QBinDiff as a Binary Similarity provider

`core/similarity.py` registers QBinDiff with Binary Ninja's Binary Similarity
sessions (Ultimate), where it runs beside Google BinDiff and WARP and a
resolver can weigh the three against each other. It is an adapter over what
already exists — `backend.ProgramBackendBinja` and `align` — and registration
happens for headless as well as UI, since a session is driven by the Python API
either way. `register()` returns False and logs one line on a Binary Ninja whose
`binaryninja.similarity` will not import, so nothing changes on older versions.

Four things it has to get right:

- **The reported similarity is `align.text_similarity`, not QBinDiff's.** A
  result carries 0..255 and a resolver *thresholds* on it to decide what to
  apply automatically. QBinDiff's own number is the MinHash described above, so
  feeding it in would refuse to port names for exactly the functions that
  changed slightly. Confidence still comes from QBinDiff, which is what belief
  propagation is good at. `scoreByInstructions` turns this off for anyone who
  wants the raw score.
- **Scheduling filters reporting, not work.** QBinDiff solves an assignment
  over every function pair, so a node's scheduled entities cannot narrow the
  computation. Excluding functions in Node Configuration makes a session
  quieter, not faster — the opposite of `core/scope.py`, where cutting the
  input is the whole point.
- **The other node is reached through the graph.** Naming and rendering a
  result need the node holding the target, and the provider is handed only one.
  `node_by_id()` walks `incoming_nodes` / `outgoing_nodes` rather than caching
  node references, which for a node backed by a `.bndb` would hold its database
  open for the life of the session.
- **A target entity may not exist yet.** QBinDiff matches functions the session
  never listed, and a result can only point at an entity, so `_report` creates
  one with `create_entity()` before adding the result.

Entity ids are looked up per visit (`entity_index`), never cached: they change
as a session runs, and a stale index attaches results to the wrong function.

**The provider builds its own flow graphs; `DiffRenderer` colours whole
blocks.** That renderer takes address *ranges* and paints them itself, a basic
block at a time, so one changed instruction washes everything around it — and
its three annotation types (Added/Removed/Changed) cannot express an
operand-only difference at all. `diff_graphs()` therefore lays out both
functions with `create_graph()` and sets `DisassemblyTextLine.highlight` per
line, which the core stores and the widget renders; the graphs go into the
render context directly with `add_flow_graph`. Yellow is a changed
instruction, green one only in the new build, red one only in the old, and a
block that exists on a single side is filled whole because that *is* a
whole-block fact. `LineStatus.MINOR` is deliberately left plain: in a rebased
binary it is most of the lines, and colouring it hides the one instruction that
matters. The linear views stay with `DiffRenderer` — the core owns that
rendering, and ranges are enough for it.

**The render context's `preferred_view_type` has to be honoured**, even though
the API calls it a preference a provider may ignore: ignoring it renders
disassembly whichever tab the reader picks, which is a view selector that does
nothing. `requested_level()` maps the context's request onto a `RenderLevel`, which
drives all three of the block alignment, `create_graph(graph_type=...)` and the
linear factory.

A **language representation** — Pseudo C, Pseudo Rust — arrives as a *name*
rather than a `FunctionGraphType`, and is a rendering of HLIL rather than a
level of its own. Treating it as unrecognised and falling back to disassembly
is not a harmless default: the panes still showed Pseudo C (the host renders
what it was asked for), while the annotations were computed from disassembly
rows, so the whole function lit up. `RenderLevel` therefore carries both — HLIL
for the comparison, the language for `create_graph` and
`single_function_language_representation`. The two share block structure, so
the pairing is HLIL's while the lines drawn into it are the language's; note
that at those levels `BasicBlock.start` is an instruction *index*, not an
address, which is fine because it is only ever used as a key within one
rendering. `ensure_rendering()` runs first, since a graph of IL that has not
been generated is one "Loading..." node.

`RenderLevel` lives in `core/align.py`, not here, because the diff view uses it
too: its **Graph** and **Linear** tabs each carry one selector over
`align.available_levels()` — the four IL levels, then whichever of
`align.LANGUAGES` the core has registered. Languages ship as separate plugins,
and offering one that is not loaded would render nothing. The graph pane pairs
blocks on `level.level` and draws `level.graph_type`, exactly as
`diff_graphs()` does.

The selector is `ui/levelpicker.py`, which stores the choice through
`ui/settings.py` (one `QSettings` scope for everything the reader arranges:
view choice, sync, splitters, the table header) by *name*, never by index: the languages offered depend on the plugins loaded, so
an index would point at a different view on the next start. Switching views in
the Linear tab keeps the reader's place by address (`align.anchor_row`), since
two renderings share nothing else — and not every address, which is why the
nearest one is taken when there is no exact match.

**Do not name a helper after one of `SimilarityProvider`'s private callbacks.**
The base class binds `_visit_node`, `_visit_node_edge`, `_get_name`, `_apply`,
`_render`, `_free` and the two ref-count hooks as the C callbacks the core
calls, each taking a leading `ctxt`. A subclass method called `_render` replaces
that dispatcher, so the core calls it with the dispatcher's arguments: the
provider rendered nothing and the only sign was an "Exception ignored on calling
ctypes callback function" line. Override the `perform_*` methods, and give
helpers names of their own — `_render_result`, here.

**Binary Ninja's own apply keeps a real symbol on the receiving side**, the
same rule `core/symbols.py` follows. `SimilarityApplySuccess` therefore does
not promise a rename: applying onto a function called `_start` succeeds and
changes nothing. A test that wants to see a name move has to pick a pair whose
target is still `sub_...`.

### Porting symbols writes to a real database

`core/symbols.py` copies function names from one side of a diff to the other.
It is the only part of the plugin that modifies anything the user owns, which
sets the rules it follows:

- **Names come from the live views, not from the result.** `MatchRecord` holds
  the names as of the diff; renaming a function and *then* porting is the
  normal order, so the result supplies addresses and nothing else. The reverse
  of that is `refresh_names()`, which pushes the views' names back into the
  result — without it the match table still shows the `sub_...` names that were
  just replaced.
- **The batch is one `bv.undoable_transaction()`.** One Ctrl+Z undoes the
  port, and an exception part-way through reverts every rename instead of
  leaving a half-named database. Cancelling deliberately does *not* revert:
  what was applied stays, and stays undoable.
- **A placeholder is not a symbol.** `is_generated_name()` (shared with the
  matcher's anchor pass) decides both what is worth porting and what may be
  overwritten. Real names on the receiving side are kept unless the user opts
  in, because they are usually theirs.
- **Nothing is written before a count is shown.** `plan_port()` is pure and
  read-only, so the caller can count first; `apply_port()` is the only writer.
  Skips are counted by reason rather than dropped, since "it did nothing" needs
  an explanation to be actionable.
- **Porting is driven from the match table's context menu**, over the selected
  rows, in either direction — there is no bulk "port everything" dialog any
  more. `plan_port(result, options, only=addresses)` takes the primary
  addresses of those rows, keyed on the primary side whichever way the names
  travel because that is what identifies a pair on screen. A hand-picked
  selection also drops the similarity floor to zero: the threshold exists to
  keep a whole-table port from acting on noise, and someone looking at the pair
  they right-clicked has better evidence than it does.
- **Into the secondary, the port saves the database itself.** That view is not
  open in a tab, so an unsaved rename there is one that disappears with the
  view; the menu entry is disabled outright when it has no database to save
  into.

The secondary is not open in a tab, so nothing else will ever offer to save it
— `save_database()` exists for that, and the dialog only offers it when the
receiving side actually has a `.bndb`.

### Normalization has two levels, and conflating them is a real bug

`core/align.py` deliberately keeps two normalizers, used for different jobs:

- `normalize_line()` is **aggressive**: it collapses hex literals *and*
  auto-generated location names to the same `0x?`. It *aligns* rows, so two
  builds at different base addresses still line up, and it decides the `MINOR`
  tier — everything it folds is a difference in *where things live*.
  Because `compare_line` has already turned `sub_10001aa08` into an address,
  the hex fold catches both spellings: a target that *moved* comes out `~`
  whichever side resolved it. `var_`/`arg_` keep a placeholder of their own —
  those are storage, not locations, and folding them into "some address" would
  hide a change of variable.
- `compare_line()` is **conservative**: whitespace, plus auto-generated
  location names rewritten to the address they encode (`sub_10001a9c8` →
  `0x10001a9c8`). Its single job is to decide that a row is genuinely
  unchanged, and `bl 0x10001a9c8` against `bl sub_10001a9c8` is the same line —
  the same database rendered twice does not always resolve the same symbols, so
  without this, diffing a `.bndb` against itself marks every call site.

Using the aggressive form to classify is what made changed constants invisible:
`mov eax, 0x1` and `mov eax, 0x2` both normalize to `mov eax, 0x?`, so a real
change rendered as unchanged.

Folding auto-generated names in `compare_line` was the same mistake one level
down. `bl sub_100018fe8` against `bl sub_100019028` came out `EQUAL`, so a
function calling a helper that moved was reported *identical* while the two
panes plainly showed different text. Anything the reader can see has to be at
least `~`; only `normalize_line` may fold it. Note `call memcpy` against
`call malloc` stays `CHANGED` — a real name is not an address.

The one name that *is* an address is one whose token proves it:
`align.resolved_same_target()` grades `EQUAL` when every difference is one side
spelling an address (`0x431970`, `sub_453694`) and the other a symbol token whose
`.value` is that same address (`__stack_chk_fail`, a callee the user renamed, or
`s_data_data[1]` — the index is folded, the value already includes it). It is
the `compare_line` rule for names that do not encode their address, and the
common case of an annotated database against a fresh build. Comments and tags
(`CommentToken`, `TagToken`, including the analysis's own `❓️` warnings) never
reach any of this: `instruction_tokens` drops them, and a line left empty is
`LineStatus.COMMENT`, shown but not compared. A comment is dropped from its
first `CommentToken` to the end of the line, not token by token: the renderer
types numbers inside the prose as `IntegerToken` (`// [VM opcode 0x1e]`), and
filtering by type alone left 76 functions of one real pair "changed" by a
number in a comment.

The three-way outcome is:

There is a third, token-based tier: `shape_signature()` replaces the *text* of
register, literal and stack-variable tokens with placeholders, keyed off
`InstructionTextTokenType` rather than a register-name regex so it is not
x86-only. It exists because adding one local makes a compiler renumber registers
through a whole loop; grading each of those `CHANGED` buries the one real change
among a dozen false ones. It returns `None` for plain strings, so that tier is
simply skipped when no tokens are available.

| Comparison | Status | Marker |
| --- | --- | --- |
| `compare_line` equal | `EQUAL` | none |
| `normalize_line` equal | `MINOR` | `~` |
| `shape_signature` equal | `MINOR` | `~` |
| all differ | `CHANGED` | `!` |

`MINOR` exists so that churn which does not change behaviour — a rebase, a
register reallocation — stays visible without drowning out real edits. If you
touch these functions, `test_align.test_change_visibility`,
`test_align.test_shape_signature` and `test_live.test_changes_are_visible` are
the guards.

Lines whose text shares nothing are paired by `_pair_run`: by shape, then by
mnemonic, and only then by position. Position alone put every line below an
inserted instruction beside the wrong counterpart whenever registers had been
renumbered too, which doubled the number of `CHANGED` lines on OpenSSL.

### Binary Ninja's annotations are not part of the code

`{__saved_x22}`, `{0xfffffffe}` and the rest are commentary the renderer
appends when it has worked out what a saved register held or what a constant
evaluates to. **Whether it renders them depends on the view, not on the code**:
in a real SEP diff the secondary rendered them on every function and the
primary rendered none, so two byte-identical functions differed on most of
their lines and the whole table read "changed".

`instruction_text()` drops `AnnotationToken`s before anything is compared, and
`align_lines` keys both the alignment and the classification off it. Do not
"simplify" that back to `str(line)`: the panes must keep *showing* the
annotations, and the comparison must keep ignoring them.

### Block pairing: text first, topology second

`_align_remaining()` pairs leftover blocks by normalized instruction text and
only falls back to `DiGraphDiffer` for what text could not place. The order
matters and the reverse was a real bug: a CFG inside one function is nearly
symmetric, many blocks share in/out degree, and a purely structural matcher
paired a loop body with an epilogue. Since it returned a mapping, that pairing
was accepted unconditionally, and *every* line of both blocks then classified as
a difference — a two-line source change repainted the whole function. Two builds
of the same source agree far more on what instructions say than on graph shape.
`test_align.test_block_alignment_cases` pins the loop-body/epilogue case.

Each block's text is normalized once (`_normalized_blocks`) and shared by both
pairing passes, and a matched `BlockPair` records the `FunctionStatus` its
lines got (`grade`) when it is made. `summarize_blocks` reads that grade; it
used to align every changed pair's lines a second time, after
`_blocks_identical` had already done so. `align_lines` likewise extracts each
line's text once and indexes it, rather than walking the tokens for the filter,
the key and the grading separately.
