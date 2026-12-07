# The protein screen ("show me the data for <protein>"), part 1

Design: `docs/specs/protein-data-screen-design.md` (sections 1, 3, 8, 10-12). Step 8g builds the data
behind the page; "Show me the data for <protein>" below builds the page. Where each protein and gene
fact comes from: `protein-card-sources.md`.

<!-- contents: tests/test_skill_structure.py --toc -->
**Contents** (section: line)
- 21: 8g. Screen data for "show me the data" (limpa analyses)
- 69: XICs (the peaks behind the values)
- 148: Which analyses part 1 covers
- 200: Show me the data for <protein>
- 245: What the folder holds
- 258: The protein record
- 275: What the page shows
- 309: How the page is built
- 329: What is not in part 1, and why
- 339: The CPU-family rule
<!-- /contents -->

## 8g. Screen data for "show me the data" (limpa analyses)

After the final DE (and 8f), build the data behind the per-protein page, on a compute node and on the
DE's CPU family: limpa's refit of each protein must reproduce the delivered value to 1e-6, and on a
different family limpa's hyperparameters differ, so no refit describes the analysis and every protein's
shares are withheld ("The CPU-family rule", below). Read `compute.cpu_family` in
`output/tables/de_provenance.json`. A login shell on HIVE does not put the skill's R on PATH (the setup
step sources `activate.sh`), so the job sources it and names the script by its full path under
`~/proteomics-pipeline`.

When the family is recorded (the normal case), pin it with sbatch; the blocking job further down cannot.
Write the job file as step 8 does (`<S>` = the session; `session.py init` already made `<S>/logs`):
```
bash scripts/hive_exec.sh 'python3 ~/proteomics-pipeline/scripts/on_compute.py --header <S>/logs --name screen_data --time 120 --mem 16G --cpus 8 > <S>/logs/screen_data.sbatch'
bash scripts/hive_exec.sh 'cat >> <S>/logs/screen_data.sbatch' <<'EOF'
source ~/.proteomics-pipeline/activate.sh
Rscript ~/proteomics-pipeline/scripts/make_screen_data.R --session <S> --cpus "$SLURM_CPUS_PER_TASK"
EOF
```
Lint it, then submit with the family, both on HIVE (`U` is the `ucd-hpc` scripts folder, as in step 8).
Command-line options add to the header, whose log path already has `%j` (an `#SBATCH` line appended
after `set -euo pipefail` would be ignored):
```
bash scripts/hive_exec.sh 'bash -s -- <S>/logs/screen_data.sbatch' < "$U"/lint-jobscript.sh
bash scripts/hive_exec.sh 'sbatch --constraint=<that family> <S>/logs/screen_data.sbatch'
```
Only when no family is recorded, run it as one blocking job; `manifest.json` `compute.de` and
`compute.here` then say whether the two matched:
```
bash scripts/hive_exec.sh --job --time 120 --mem 16G --cpus 8 'source ~/.proteomics-pipeline/activate.sh && Rscript ~/proteomics-pipeline/scripts/make_screen_data.R --session <S> --cpus 8'
```
Log each command to `commands.log` like every other. It writes `output/screen_data/` (`manifest.json`,
`index.tsv`, gzipped `parts/`, and `xic/` when the search's XIC files are found: "XICs", below). On PXD063416 it took 2-3 minutes for 8,500-10,300 proteins and the
folder was 36-52 MB. A protein whose refit missed is withheld with the reason shown on its page; relay
the count (`manifest.json` `shares.withheld`). Not part of the report, and not yet delivered with it;
step 12 names the folder (outputs.md, step 12).

The run records its state in `output/screen_data_status.json` (`running`, `built`, `refused` with the
route and reason, or `failed` with one line), and `session.py status` shows it as an optional note
("protein screen data: not built (optional)" when 8g was not run). A `running` record that no job is
still working on means the job stopped part-way (killed, out of memory, timed out): say so and rerun.
It is never a finish item.

**Exit 2 = refused.** The reason is on stderr and in `manifest.json` (`supported: false`,
`unsupported_reason`, and `analysis`: the route as the analysis describes itself). Say so in one line,
with its reason; do not work round it. It also refuses a contrast that is not one group against one other
(`(B+C)/2-A`, an interaction), because the page names a numerator and a denominator group. What each route gets is in "Which analyses part 1 covers".

## XICs (the peaks behind the values)

`make_screen_data.R` reads the peak traces of every protein's precursors (those limpa used and every
report row's) in every run with `scripts/screen_xic.py`, the one XIC reader, and writes them to
`screen_data/xic/part-NNNN.json.gz` beside each part. Which reader runs is the report's own record
(`manifest.json` `report_origin`), never a guess from the files:

| report written by | XIC files read | where they are looked for |
|---|---|---|
| DIA-NN (also FragPipe's DIA route) | `--xic` output, one `<run>.xic.parquet` per run (`pr`, `feature`, `info`, `rt` in minutes, `value`); the `index` rows are not traces and are left out | `<report stem>_xic/` beside the report (single-shot), `xic/t<N>_xic/` (the parallel chain), or `--xic <dir>` |
| Spectronaut (converted with `spectronaut_report.py`) | the XIC databases written during the search (`--setXICExportDirectory`), one SQLite `<run>.xic.db` per run, joined on the report's `FG.XICDBID` | a `*_XIC-DBs` folder beside the report, or `--xic <dir>`: give `--xic <results>/<name>_XIC-DBs`, since the converted report sits in `output/search/` |

Spectronaut writes the databases during a search run with the XIC export; whether it can write them
later from a saved `.sne` is not known. Intensities and retention times are written as the engine stored them, unrounded
(each number in the fewest digits that read back as the same stored float32); the screen never smooths them or fills a
point in. Screen data written before this (`manifest.json` `xic.format` absent) holds intensities rounded to 4
significant digits and no predicted retention time; its pages say so, and rebuilding the screen data fixes both. What the engines themselves did to the
values before storing them is not documented in DIA-NN's README (it says only that its viewer shows "the exact
measured signals") nor in Spectronaut's files; the retention times were checked to be minutes against each
report's own apex times (2026-12-02). A run with no file is listed
(`manifest.json` `xic.runs_without_file`); its cells say "no trace", and the full trace says "No XIC file
was read for this run". A trace where the report has no row is drawn in amber and marked so. When no
file is found, the block is skipped with the reason (`manifest.json` `skipped`) and the line at the top
of the page says it. Skyline's traces are not read yet.

On the page the block "The peaks behind the values" sits directly under block 2 and is laid out like its
grid: one small picture per precursor (the same rows, the same "at most 10, show all" rule) and sample of
the comparison, drawn as a mirror: every stored fragment (MS2) point drawn up from a middle zero line, every
stored MS1 point drawn down from it, one time axis per row. The two halves never share an intensity scale:
by default each row has one scale for its fragments and another for its MS1 (a toggle scales each half of
each picture to its own tallest point; another draws the pictures larger). A picture whose XIC holds only
one kind of trace leaves the other half empty. Nothing is downsampled. The report's apex is marked, and the
peak's start and stop where the report records them; where it does not, the page says only the apex is
marked. A click (or Enter on a focused picture) opens the large view over the page: one mirror plot, chosen
by the Core on 2026-12-06 (Spectronaut's own XIC window draws two separate panels; this view does not copy
it). The fragment traces (one line per fragment ion, named as the engine names it) go up from a zero line
and the precursor's MS1 traces (the isotopes) are mirrored down from it, on one time axis. Each half has
its own intensity axis, titled ("Fragments (MS2) intensity", "MS1 intensity") and ticked with the stored,
positive values; the plot is titled with the precursor m/z where the report gives it (Spectronaut
`FG.PrecMz`, DIA-NN `Precursor.Mz`). One boxed legend above the plot groups the fragments (drawn up), the
MS1 traces (mirrored down) and the markers; every stored point is joined by straight lines with a light
fill to the zero line (up for MS2, down for MS1). A half with no trace in that run is left empty and says
so. The engine's XIC files hold no fragment m/z, so the legend gives none. In it: drag across the plot to
zoom to that time, double-click (or `0`) to reset, `+`/`-` to zoom about the apex. By default each half's
intensity axis fits 1.2 x its own tallest stored point between the peak's start and stop, as Spectronaut's
window does for its axes (where the report has no start or stop, within 0.05 min of its apex, and the view
says which); "fit to the tallest" fits everything in view. Taller signal is cut at the edge, fragments at
the top and MS1 at the bottom, each cut point marked with a triangle there and the traces named. (In
Spectronaut's window some interfered ions are drawn off-scale even inside the window; which ones it leaves
out is not in the factory report, so the view fits every ion and the legend can hide one.) A legend entry
hides or shows its trace; hover reads out, for the half under the pointer, each trace's nearest stored
point as stored, naming the half; previous / next (or the arrow keys) step the same precursor through the
comparison's runs, with an option to keep one intensity scale per half for all of them; Esc closes. The
markers are the report's own, drawn across both halves, each named with the report column it comes from
(`manifest.json` `xic.marks`): the apex, the peak's start and stop, the predicted retention time (DIA-NN
`Predicted.RT`, Spectronaut `EG.RTPredicted`); a column the report lacks gives no marker and the view says
so. `#p=<precursor>&s=<sample index>&xc=1` opens it from the address, with `xz=<from>-<to>`, `xfit=tall`,
`xlock=1` and `xhide=<level>:<name>,...` for its settings. Colours and marker styles live in one place
(`XV_STYLE` and the `--xv*` colours in the template; the MS1 traces take the colours from the other end of
the set, so the first MS1 trace does not share the first fragment's colour). Values below 1 are drawn as
stored; for Spectronaut the view says in one line that its 21.3 window was seen to draw such traces at zero
(`screen_xic.py` `OBSERVED`, an observation, carried as `manifest.json` `xic.observed`). The page uses no
verdict words about a peak.

Every precursor has a cell for every run, so a page can lay the traces out as precursors x samples
without reading anything else. A cell carries `found` (1 when the report has a row there), the report's
own apex (`apex`), peak start and stop (`win`, from `RT.Start`/`RT.Stop`: DIA-NN's own, or Spectronaut's `EG.StartRT`/`EG.EndRT`,
which `spectronaut_report.py` writes under those names when the report has both; the BGS Factory Report
has neither, a report schema made in Spectronaut adds them) and predicted retention
time (`pred`), each absent when the report does not record it, never made up, and, for a trace, `apex_in` (whether the apex falls inside
the trace's time range). A cell without a trace says why in `none`: `no file`, `unreadable`, `two files`,
`not in file` or `no key`. `manifest.json` `xic.cells` counts the cells by `found` and by what the files
hold. Whether a trace exists where the report has no row depends on the engine's files, not on the
screen: the screen draws what the file holds and nothing else.

The reader needs `pyarrow` for DIA-NN's files (the skill's environment on HIVE has it, and reads
DIA-NN 2.7.0's files; a laptop's older `pyarrow` may not, and the run then lists them as
unreadable). The files can be gigabytes (the source of record, never delivered): build on HIVE.

## Which analyses part 1 covers

**A Spectronaut search.** Convert Spectronaut's long-format ("Normal") report first, then run the DE on the
result as on any precursor report:

```
python3 scripts/spectronaut_report.py --report "<name>_Report_BGS Factory Report (Normal).tsv" \
    --out <session>/output/search/report.parquet
```

It keeps Spectronaut's `ExperimentSetupOverview` file's settings (version, MS level, normalisation,
imputation) in the report's declaration, leaves out decoys, imputed values and rows without a positive
quantity (counted), and writes no `PG.MaxLFQ`: Spectronaut's protein quantity stays `PG.Quantity`. The page
then names Spectronaut and its columns from that declaration (`manifest.json` `report_origin`,
`report_declared`, `row_columns`). Screen data made before `report_origin` existed is refused by
`make_protein_screen.py`: rebuild it.

One decision, `screen_support()` in `make_screen_data.R`, read from what the analysis says it is (repo
rule 1): `de_provenance.json` `pipeline_id`, named by its own `display_label` and `rollup_method`, and
whether the report is DIA-NN's (an adapter's report declares its own quantity in the parquet metadata
`delimp.quantity.*`, read by `build_maxlfq.R` `declared_quantity()`; DIA-NN's declares nothing). A report
that declares nothing counts as DIA-NN's only when the search's own records say DIA-NN wrote it: DIA-NN's
log beside it (`report.log.txt`) or a `search_provenance.json` naming DIA-NN (`make_methods.py`
`report_written_by()`; the manifest keeps the answer in `report_origin`). Column names are not evidence: a
report converted from another engine has the same ones. Every
block of part 1 reads limpa's own objects (`raw_data`, `y_protein`, `dpc_fit`, the vooma weights) and
DIA-NN's precursor rows.

| route (`pipeline_id`) | engine and quantity | part 1 |
|---|---|---|
| `dpc` | DIA-NN report (native, or FragPipe's DIA route), limpa DPC-Quant + limma, plain group design | the whole page: DE, protein values, precursors and report rows, shares, detection chances, weights, run statistics |
| `dpc` over a report that declares its own quantity and whose rows are not precursors | a Sage / FragPipe DDA / AlphaDIA / Radiant adapter's report, then limpa | refused: there are no precursor rows to show |
| `dpc` over a report that declares nothing and has no DIA-NN log or search record beside it | unknown (for example a report converted outside the skill) | refused: it would be described as DIA-NN's. Put DIA-NN's `report.log.txt` back beside the report, or convert a Spectronaut report with `scripts/spectronaut_report.py` and run the DE again |
| `dpc` over a Spectronaut report converted with `scripts/spectronaut_report.py` | Spectronaut precursor quantities (`FG.Quantity`), declared as Spectronaut's, then limpa | the whole page, worded for Spectronaut: the row table shows `FG.Quantity` and Spectronaut's own columns (`EG.PEP`, `FG.MS2RawQuantity` ...), the checks carry Spectronaut's q-value names, and DIA-NN's notes (QuantUMS, quality score, normalisation factor) are left out. No run statistics (Spectronaut writes no `report.stats.tsv`). XICs from Spectronaut's `.xic.db` files with `--xic` |
| `dpc` with `--block` or a numeric covariate | DIA-NN, limpa, blocked or covariate design | refused (the reduced screen, part 5) |
| `dpc`, every protein one precursor | limpa's `dpcQuantByRow` | refused (no protein model to show) |
| `maxlfq` | DIA-NN `PG.MaxLFQ` + limma | refused (part 5) |
| `engine_protein` | an engine's own protein quantity + limma: FragPipe IonQuant MaxLFQ, the skill's directLFQ, AlphaDIA, Radiant | refused (part 5) |
| `peptide_max` | Sage: highest peptide per protein and run + limma | refused (part 5) |
| SILAC (`run_silac.R`) | ratios | refused: its record is not `run_de.R`'s limpa record (part 5) |

A refusal never leaves a half page: `make_protein_screen.py` reads `supported: false` and stops with the
reason and the route ("It used MaxLFQ + limma (pipeline_id maxlfq)"). Repeat that; never describe the
protein's data another way.

The report read is always the one the DE read: `de_provenance.json` `input` when it lies under
`output/` and still has the DE's `input_sha256`; for a session moved or copied since, the file at the same
relative path under this session's `output/` (the tail after `/output/`), if it has that checksum. There is
no search through the folders. Its
`report.stats.tsv` is read from the same folder. The manifest's `files` names both, relative to
`output/`, and the page shows those names. A record without the path or hash, a report that changed, or none at either place is a refusal.

## Show me the data for <protein>

When the user asks to see the data behind a protein ("show me BASP1", "why is this one up?", "show
me the top 10 changed proteins"), build the page. It is the answer.
```
python3 scripts/make_protein_screen.py --screen-data <session>/output/screen_data --protein BASP1 --out BASP1.html
python3 scripts/make_protein_screen.py --screen-data <session>/output/screen_data --top 10 --out-dir top10/
python3 scripts/make_protein_screen.py --screen-data <session>/output/screen_data --top 10 --direction up --out-dir top10up/
```
It runs on the user's own computer (Python only, no R); then open the page for them.
**For a session on HIVE, build the page on a compute node, never on the login node:** it reads and
hashes the search report (gigabytes), which golden rule 3 and the `ucd-hpc` rules keep off it. Run it
as one blocking job, as step 8g's own fallback does, write the page into the session, then fetch it:
```
bash scripts/hive_exec.sh --job --time 60 --mem 4G 'python3 ~/proteomics-pipeline/scripts/make_protein_screen.py --screen-data <S>/output/screen_data --protein BASP1 --out <S>/output/protein_screens/BASP1.html'
bash scripts/hive_exec.sh --get '<S>/output/protein_screens/BASP1.html' ./
```
`--top N` takes `--out-dir <S>/output/protein_screens/top10` instead; `--get` that folder. In
`hive_local` the same command goes through `python3 scripts/on_compute.py --time 60 --mem 4G -- ...`
(the Flow section's split). A source the compute node cannot reach is marked "not reached" on the
page; say so. Like `screen_data/`, the pages are not delivered with the results. If there is no
`screen_data/` folder, run step 8g for a session you can reach; otherwise say it has not been built
and who can build it (the Core). If 8g refused, say why in one line (its `unsupported_reason`). A gene
that matches several proteins is listed in full: ask which.

`--top N` takes the proteins the comparison calls changed (`adj.P.Val` alone, no fold-change cut),
best `P.Value` first, at most 100. `--direction up|down|both` (default both) keeps the up or down
ones: "top 10 up" is `--top 10 --direction up`. If fewer are called than asked, the page says how
many; repeat that, never pad. `--contrast NAME` picks the comparison (the first by default).
**Never pick, rank or list proteins yourself, from memory or by reading the tables.** A "top N" answer
is the builder's list, quoted as it stands, including its "only K" message.

The page checks every file against the checksums in `manifest.json` and refuses an analysis that has
changed since. Protein and gene facts come from UniProt, NCBI, HGNC, Ensembl and the Human Protein
Atlas, looked up when the page is made, each shown as the source wrote it with its release, date and
link; `--offline` looks nothing up and the page says so. The page makes no network request.

**Never describe a protein's biology, and never write a number about it, from memory.** Do not
add "this protein is known for ...", a function, a pathway, a disease link or a fold change. If the
user wants a summary, quote only what is on the page, attributed to its source on the page. A fact
the page lacks is a fact you do not have: say the source had nothing and offer to look it up with
`scripts/protein_facts.py`. Wording on the page: a peptide or precursor is *found* or *not found* in a
sample; only a protein value is *inferred*. Check routes, FRAN facts, library uniqueness, tracing the
report's text, Skyline's traces and delivery with the results are not built yet: say so if asked.

## What the folder holds

`output/screen_data/`, written by `scripts/make_screen_data.R --session <dir> [--out <dir>] [--cpus N] [--proteins PG1,PG2] [--xic <dir>]`:

- `manifest.json`: `schema: "screen_data/1"`, `written_by`, `written_at`, `supported`, `unsupported_reason`, `partial` (true with `--proteins`), `analysis` (`pipeline_id`, `display_label`, `normalisation`, `quantities`, `q_columns`, `q_cutoffs`, `filters_applied`, `rollup_method`, `de_engine`, `significance_rule`, copied from `de_provenance.json`; a refusal carries it too), `files` (`session_rds`, `report`, `stats`: where the page's files are, relative to `output/`), `samples`, `groups` (one per sample), `contrasts` (`{name, numerator, denominator, table, n_tested, n_sig, adjp}`), `dpc`, `prior`, `n_precursors`, `run_stats`, `sources` (`{path under output/: sha256}` of every file read), `parts` (`{path: sha256}`), `index`, `skipped` (`{block, reason}`), `xic` (`screen_xic.py`'s summary: `engine`, `source`, `files` with each run's file, size and sha256, `runs_without_file`, `unreadable`, `left_out`, `cells`, `per_run` sizes, `bytes`, `values`, `elapsed_s`; null when not built), `shares` (`method: "derivative"`, `nudge_check`, `limpa_version`, `withheld`), `detection`, `weights_context` (the delivered weights over the whole analysis: `n_values`, `n_inferred`, `inferred_over_found`, the ratio of the median weights of inferred and found values, and `within_group` `{n_proteins, n_groups, median, p05, p95}`, the same ratio within each protein's group holding both kinds; null when there are no weights), `elapsed_s`, `compute` (`de`: the DE's CPU family, `here`: this node's).
- `index.tsv`: `Protein.Group`, `Genes`, `Protein.Names`, `part`, `n_precursors`, then `P.Value__<contrast>`, `adj.P.Val__<contrast>`, `logFC__<contrast>` per contrast (empty = not tested).
- `parts/part-NNNN.json.gz`: `{Protein.Group: record}`, at most 250 proteins per part.
- `xic/part-NNNN.json.gz`: the same proteins' traces, `{Protein.Group: {precursor id: {run: cell}}}`, a cell per run (`{rt, tr, found, apex, win, apex_in}` or `{none, found, apex, win}`, above): `rt` the time groups (minutes), `tr` the traces `[label, MS level, time group, [intensity, ...]]` with the engine's own labels (DIA-NN `y6^1`, `ms1`; Spectronaut `y6+`, `mono-isotopic`, `M+1`). Listed in `manifest.json` `parts` with their sha256.

`--proteins` writes a partial folder into its own `--out`; it refuses `<session>/output/screen_data`, which holds the full screen data. A refusal for wrong arguments leaves the folder's `manifest.json` as it was. The builder's `--top` refuses a partial folder, and a protein it cannot find there is reported as possibly in the full folder. Screen data written before the manifest had `files` is read from `search/` (the builder's defaults).

All sample-indexed arrays follow `manifest.samples`. Numbers: log2 values to 4 decimals, quantities to 6 significant digits, q-values to 3. NA is null.

## The protein record

`{pg, genes, names, n_precursors, sigma, de, values, precursors, rows, shares, detection, weights}`

- `n_precursors`: limpa's count of the protein's precursors, `y_protein$genes$NPrec` (limpa 1.4 and later; `NPeptides` before, the same count). Null, with the reason in `manifest.skipped`, when the analysis has neither.
- `de`: `{<contrast>: {tested, logFC, CI.L, CI.R, t, P.Value, adj.P.Val, df_total, evidence, detected: {<group>: Detected_<group> as written}}}`.
- `values`: `{protein: [...], se: [...], n_obs: [...]}`, the delivered protein values.
- `precursors`: `[{id, log2: [...]}]`, null for a gap.
- `rows`: one per DIA-NN report row: `Run, sample, Precursor.Id, Protein.Ids, Proteotypic, Precursor.Quantity, Normalisation.Factor, Precursor.Normalised, Quantity.Quality, Empirical.Quality, Ms1.Area, RT`, each q-value column, `PG.MaxLFQ, PG.MaxLFQ.Quality`, `failed` (the q columns over their cutoff), `contaminant`, `used`.
- `shares`: `{own: [[precursor][sample]], other: [sample], total: [sample], refit_max_diff}`, or `{withheld: <reason>}`. A share is the derivative of a protein value with respect to one found precursor value, taken at limpa's optimum from limpa's own Hessian (design 9b).
- `detection`: `{pf_fit, pf_obs}`, the chance limpa's fit gives each precursor of being found in each sample; withheld with the shares, for the same reason.
- `weights`: `{w, share_in_group, df_residual, df_prior}`, limma's precision weights of the delivered fit, never refitted; null, with the reason in `manifest.skipped`, when `set_test_inputs.rds` is missing.

The page's weights block ("How limma uses limpa's information", under step 1, in the folded "everything else") shows each value's weight beside its share of its group's mean, and says in words, from this protein's own weights: how they differ between the two groups (the ratio of the group medians), how much within each group, how an inferred value's weight compares with a found one's in the same group, what that means for the fold change (the difference of two weighted means) and for the test (each group adds 1 / its total weight to the fold change's variance), and what the share column answers (does one sample dominate its group's mean; it cannot show a difference between the groups). Weights within 10% of each other are called about the same. How the weights are made is said only as far as the code of the limpa the run used shows it (the version is read from the screen data's shares record; with none recorded, the page names none) (`dpcDE` -> `voomaLmFitWithImputation`): 1 / the variance predicted by a trend fitted across proteins, read at the group's unweighted level and the value's own error bar; the page does not say which of the two made a weight what it is. Screen data written before `weights_context` existed still builds: the page leaves out the whole-analysis line and says the screen data predates it.

When a value of the comparison is inferred, step 1, the short answer and the folded "other routes" also set the change among found samples only (a plain average over the samples where the protein was found) beside limma's estimate from all the values, or say that a group has no found sample. It is a neutral description computed on the page, like step 1's plain average: never worded as the truer or more honest number, and never with the inferred values as suspect (it only leaves out what they carry).

## What the page shows

On screen, three blocks (design section 3, the three-block layout approved 2026-12-02); the rest is folded:

1. **The answer**: the direction; the found / not-found pattern per group as dots (filled: at least one
   precursor found; ring: none found, the value inferred); the size (log2, fold, adjusted p, called or
   not); and what kind of protein it is, from its own counts: found in every sample of the comparison,
   found in a third or fewer of one group's samples ("sparse"; one or no values for 3 samples), found in
   one group only, or found in most samples. A sparse protein that is called changed and is lower in the
   group where it was found less often gets a lead that starts from that pattern. A protein that rests
   only on shared (or not proteotypic) peptides says so here.
2. **The values behind it**: the precursors x samples grid of the comparison (log2 of the quantity limpa
   read, gaps marked), precursors found per sample, limpa's protein value (inferred ones marked), its
   error bar, and the value as an amount. It says that the engine's quantity (QuantUMS, for DIA-NN) and
   limpa's value are fits, not sums. **Many precursors** (proposed rule, awaiting the director): at most 10,
   the ones found in the most samples of the comparison, ties in limpa's order, and one "show all" control.
3. **From those values to the fold change**: each group's mean written out (computed on the page), the
   plain difference, limma's weighted answer (from the DE table) with the weights sentence, t and the
   standard error (logFC / t, computed on the page), the p-value with its degrees of freedom, the adjusted
   p and the 95% interval (make_screen_data.R's, from t and limma's degrees of freedom).

Folded (native `<details>`; `#open=worked,routes,more` in the page's address opens them): one sample
worked through (the engine's quantity, the normalisation factor where the report has one, log2, then
limpa's value and error bar, for one found and one not-found sample); other routes to a fold change (not
built: design part 3); everything else on the page (the request, the protein card and facts, the short
answer line by line, how the number is made and the picture, the four steps with the peptide shares and
limma's weights, the report rows, the checks, the glossary and the sources).

Not on the page: each precursor's own offset in limpa's fit. limpa (1.4, `peptides2Proteins`) keeps only
the protein values, error bars and counts found, so the delivered analysis does not hold them, and the
screen shows only numbers from the delivered fit; the worked-through fold says so. The XIC block sits in
one place directly under block 2 (`xicBlockHTML()` and `xicDetailHTML()` in the template, `XIC SLOT` in
`make_protein_screen.py`; "XICs", above).

## How the page is built

`scripts/make_protein_screen.py` (Python standard library only; runs on a laptop). For a session on HIVE it runs on a compute node, never on the login node, because it hashes the search report ("Show me the data for <protein>", above).

1. Reads `manifest.json` and checks the sha256 of the parts, the index and every source file in `output/`; any change since the screen data was made stops it ("rebuild it with make_screen_data.R"). `supported: false` stops it with the reason and the route.
2. Finds the protein by gene, accession or Protein.Group. An ambiguous gene lists every match and picks none.
3. `--top N [--direction up|down|both]`: the proteins the comparison calls changed (`adj.P.Val` under the analysis's cutoff, no fold-change cut), ranked by `P.Value`, at most 100. Fewer called than asked: the page says how many.
4. Fetches protein and gene facts through `scripts/protein_facts.py` from UniProt, NCBI, HGNC, Ensembl and the Human Protein Atlas; each fact shown verbatim with source, release, fetch date and link. Sources, endpoints, licences and limits: `protein-card-sources.md`. `--offline` asks nothing. NCBI email and key come only from `NCBI_EMAIL` and `NCBI_API_KEY`. A group of several accessions is looked up by its first, and the card says so. An isoform accession (`P80723-2`) has no UniProt entry of its own: the canonical entry is shown, with a note saying so, and sequence coverage and peptide positions are left out, with the reason (they would be counted on the canonical sequence). Isoform sequences are not fetched.
5. Writes one HTML file that makes no network request. `--dump-data` also writes the page data as JSON.
6. `--benchmark RECORD.json` (off by default): block 1 adds lines drawn from a recorded benchmark result: how
   often calls on proteins of this kind were wrong, whether the size is a floor, and a warning for a small change
   on such a protein. Every number comes from the record, never from the page's code, and the page prints the
   record's description, dataset, design, date, limits, file name and sha256 beside them. The record
   (`screen_benchmark/1`; the format is in `load_benchmark` in the script) must carry `what`, `dataset`,
   `design`, `date` and a non-empty `limits` list, and its numbers per kind of protein (`complete`, `sparse`,
   `detection_only`, `partial`); anything else is refused. Unless it says `"cleared_for_client_pages": true`,
   the box is marked internal and the builder warns. No record with real numbers ships with the skill.

Nothing on the page about a protein comes from the AI's memory (Brett, 2026-10-28).

## What is not in part 1, and why

Design section 12 builds the screen in parts, each working alone. The page lists what it does not show yet in one line at its top, with the screen data's own reasons; where each part would sit, a short line points there.

- Library uniqueness: part 2. Skyline's traces as a third XIC source: later (a chromatogram export from the peak check, `skyline_peaks.py`).
- Delivery with the results (`core_submission.py` shipping `screen_data/`): part 2. Until then the folder stays in the session.
- The check routes (MaxLFQ and Moschem) and the flags: part 3. The referee route's normalisation must be fixed first (design 10b).
- FRAN facts, the short answer, the picture, and tracing numbers in the report text: part 4.
- The reduced screen for other routes and designs: part 5. Until then `make_screen_data.R` refuses every route but limpa DPC-Quant over a DIA-NN report with a plain group design ("Which analyses part 1 covers").

## The CPU-family rule

limpa's refit has to reproduce every delivered protein value to 1e-6. The value differs between CPU families (reproducibility.md, "Exact DE numbers need the same kind of CPU (DPC-Quant)": DPC-Quant's numbers shift in about the third decimal between zen2 and zen4 nodes, |ΔlogFC| ≤ 0.0022 across 12 contrasts of one cohort, with `dpcQuant` the stage that differed). On another family limpa's hyperparameters differ, so no refit describes the analysis and `make_screen_data.R` withholds every protein's shares with that reason.

So when `compute.cpu_family` is recorded in `de_provenance.json`, the job is a job file from `on_compute.py --header`, submitted with `sbatch --constraint=<that family>` (step 8g, above); `hive_exec.sh --job` cannot pin a family, and is used only when no family is recorded, when the manifest's `compute.de` and `compute.here` say what happened. A protein whose refit misses is withheld with the reason, never shown. Heavy work stays on a compute node (golden rule 3); under `ucd-hpc` the job names its account, partition, time and memory.

Measured on PXD063416 (HIVE, zen2, 8 CPUs, 16G): 8,500-10,300 proteins took 106-155 s per analysis; screen data was 36-52 MB.
