# Results audit — catching common proteomics mistakes

New users make predictable proteomics mistakes that invalidate the results. The
skill runs `audit_results.py` after DE to catch them deterministically (grounded in
the real data — never guessed) and **surfaces every issue to the user** before they
over-interpret anything. FAILs should stop interpretation; WARNs go in the report's
"Audit & caveats" section.

<!-- contents: tests/test_skill_structure.py --toc -->
**Contents** (section: line)
- 20: What it checks
- 41: What the client reads: a plain-language table
- 60: How the orchestrator uses it
- 72: Searching again without contaminant entries
- 113: Why deterministic, not LLM-judged
- 121: Tuning
- 129: 8c. The audit and the sample-quality check (step 8c)
<!-- /contents -->

## What it checks
| check | FAIL | WARN |
|---|---|---|
| `replication` | a group with <2 replicates (no within-group variance — stats invalid) | a group with exactly 2 (low power) |
| `group_balance` | — | group sizes very unequal (≥3× ratio) |
| `confounding` | a covariate (Batch) perfectly confounded with Group — biology can't be separated from batch | — |
| `acquisition_mix` | DIA and DDA files mixed in one analysis | — |
| `numeric_covariate` | — | a covariate fitted as a number (`run_de.R --numeric-covariates`) that Group explains most of: de_provenance.json `covariates` marks it `confounded` (R² of covariate ~ Group at or above `confound_r2_threshold`, 0.8). The message is run_de.R's own caution, quoted (composed from the term when the record has none): the comparisons rest on its fitted slope, how much wider each contrast's standard error is (`se_inflation`), and that adjusting for something the groups themselves change removes part of the effect being tested. PASS for a numeric covariate below the threshold; nothing when every covariate is a factor (that is `confounding`'s) |
| `instrument_mix` | — | >1 instrument model (batch effect) |
| `id_depth` | — | suspiciously few proteins quantified (< `--min-proteins`, default 500) → check params / organism FASTA |
| `sample_depth` | — | one or more samples have under 40% of the set's median number of quantified proteins (DIA-NN-format report, six or more samples) and are not usual for their own group → look at that sample; a pull-down control or a deliberately small sample is expected to be low |
| `sample_signal` | — | the same rule on each run's MS1 signal (`MS1.Signal` in DIA-NN's stats file beside the report, the nearest thing to the total ion current) → less material injected, a partial injection or a spray problem; a control group is expected to be low |
| `missingness` | — | very high missing fraction (> `--max-missing`, default 0.5) |
| `contamination` | — | keratin/trypsin/casein contaminants present at a meaningful level |
| `contaminant_evidence` | — | (a DIA-NN report: parquet or tsv) a contaminant protein group every one of whose peptides in the DE's input report — rows kept as run_de.R keeps them (its recorded q-columns and cutoffs) — is also a target protein's: listed with it in `Protein.Ids`, or one of the peptides the build's digest makes from a target entry of the searched FASTA (`fetch_fasta.target_digest_peptides`, the sidecar's `contaminant_digest` — the rule that kept the entry; a string merely inside a target does not count: BSA's LCVLHEK sits in human ALB after Q, not K/R), as written or the same but for I/L (`fetch_fasta.il_equal`; no spectrum tells I from L). The data then cannot attribute the group to the contaminant's species: it is the sample organism's protein — its own, or handling contamination such as skin keratin — and the message says to report it so, never as that species' signal or an added standard. Horse myoglobin `Cont_P68082` in human heart rested on GHHEAELKPLAQSHATK (human MB's GHHEAEIKPLAQSHATK) and ASEDLKK (shared). The build keeps such an entry — it has 9 peptides of its own — so only the report can show it. Names each group, its peptides and the target protein, whether its precursors were removed, and the fix: the same `fetch_fasta.py` command plus `--drop-contaminant <accession>` for each, and a new search. PASS when every contaminant group has a peptide of its own; INFO when the report, pyarrow or the searched FASTA (checked by sha256) is not readable here |
| `contaminant_competition` | — | (a DIA-NN report) the sample genes the contaminant list took away, from `contaminant_competition.py`: the search's last job writes `contaminant_competition.json` and `search_provenance.json` `contaminant_competition`, read only when it describes the DE's input report as it is now (name, size, modification time) with the DE's q-value filter; otherwise the audit checks that report itself (and, with no DE, the search's own report from `--search-out`). A precursor is a contaminant's when any accession in its `Protein.Ids` carries the tag (DIA-NN's `--cont-quant-exclude` rule, which `run_de.R` applies too). A contaminant entry *shows itself* with at least 2 non-overlapping peptides that name no sample protein and are not a sample protein's digest peptide (I = L; the build's own count). The kept precursors of every protein connected to those through shared precursors are read, and genes are grouped by parsimony, so a peptide shared by paralogs names one gene. **COMPETED OUT**: every precursor of a gene that passes the q-value filter is shared with entries that do not show themselves, so under the contaminant rule it has no quantity; **SIPHONED**: it kept some, but the taken ones carry most of its signal. What was done with them is worded from the DE's own contaminant record (`removed`, `rule_origin`; `--keep-contaminants`), else from DIA-NN's `--cont-quant-exclude` as the search recorded it, never assumed. Each is a WARN naming the genes, the entries and the fix (the same `fetch_fasta.py` command plus `--drop-contaminant <accession>` for each, and a new search; the list itself stays the Core's universal one), never a FAIL. The record's `database_build` is what `fetch_fasta.py` already removed before the search (the sidecar's `n_contaminants_dropped_as_target` of `n_contaminants_in_set`; recorded only while the sidecar's sha256 is the FASTA's, and for an older record read from the sidecar beside its FASTA on the same condition): AUDIT.md gives it in one line, and the client's warning ends by saying those entries were removed (naming a sequence added with `--add-fasta` when the sidecar's `contaminants_dropped_as_target` show one was what an entry matched) and that the ones involved differ from the organism's proteins and stay to catch real contamination -- only for a database built by the current rule, never when an entry involved is one the build kept although it matches a target (a digestion enzyme, a supplied database's own entry), never with a default. A gene seen only, or mostly, through peptides shared with an entry that shows itself (bovine albumin in a cell-culture sample) cannot be attributed: AUDIT.md lists it as not counted as lost, and the client's PASS says some amounts are uncertain. A keratin sample's keratin-family entries are exempted as the DE exempts them (its `keratin_sample` record; before a DE, `fetch_fasta.keratin_database_check`). Not applied: `run_de.R`'s optional QuantUMS cutoffs (`--eq-cutoff`, `--pgq-cutoff`) and a run subset. In a search job the check stops before the time the job still needs for its end (the job-end hook's limit and a minute), and says so; a MaxLFQ DE whose keratin stays under-quantified exempts nothing. Also each run's contaminant share of the precursor signal. PASS: checked, none; INFO, with the reason, when it could not run |
| `de_signal` | — | 0 significant (underpowered) **or** >50% significant (batch/normalization/confounding artefact, not biology) |
| `quantification` | — | the DE pipeline's own caveat about its protein quantities (de_provenance.json `caveat`, set by the pipeline's descriptor), quoted. Today: a Sage DE, whose protein value is its single most intense peptide per run (no protein rollup model) |
| `normalisation_stability` | — | (a DIA-NN report) DIA-NN's per-run `Normalisation.Instability` from the `<report>.stats.tsv` beside the DE input, for the runs in `--conditions`, above `check_report_runs.NORM_INSTABILITY_WARN` (0.3 — DIA-NN documents no cutoff; the skill's sits between a cohort measured at 0.04–0.07 and one at 0.67–1.00 in every run). Names each run and value, and the alternatives DIA-NN documents (`--global-norm`, `--no-norm`, the report's non-normalised `Precursor.Quantity`). PASS with the median and max; INFO when the stats file or its column is missing. Every value is in `AUDIT.json` |
| `sage_lfq` | — | (`--search-out <search out dir>`, Sage only) a run's median precursor mass error is within 2 ppm of, or beyond, Sage's LFQ window (`quant.lfq_settings.ppm_tolerance`, default ±5 ppm), or Sage kept 0 or very few target MS1 peaks at 5% FDR. Identifications are not affected; the quantities are unreliable. The message is `sage_lfq_check.py`'s own record (`quantification_check.json`; 2.14.x's `sage_lfq_check.json` is still read), quoted as written and with the fix (a wider window, re-run Sage, `--adapt-only`); runs outside the window are also a gate at `--adapt-only` and `run_de.R`, so a DE on them means the user accepted them, which the message then says (who, when, why). PASS when the window fits; INFO when the check could not run |

## What the client reads: a plain-language table

The report's **Audit & caveats** section (`make_analysis_html.py`, from `AUDIT.json`; from
`AUDIT.md`'s lines for a session without it) is a table with one row per check: **Check**
(a plain name), **Result** (✅ Passed, ⚠️ Caution, ⛔ Problem, ℹ️ Note: the worst of that check's
findings) and **What it means for the results**. The words are written beside each check in
`audit_results.py` (`PLAIN`, and a finding's own `plain` where its meaning differs from the
check's usual one: no significant protein vs more than half, the normalisation decision
quoting Core staff's reason by role). A pipeline's own checks carry their label and words
(`run_silac.R`'s `chk(..., plain =)`, `SILAC_CHECK_LABELS`); a check that has none reads as a
generic caution pointing to AUDIT.md, never its technical message. `AUDIT.md` keeps every
check code, number and file name: it is the Core's full record.

A staff report (2.11.2): the section was AUDIT.md as written, check codes, B1-B4 normalisation
strings, Normalisation.Instability values and "implausibly high ... not real biology". The
staff member could not read it, and a client could take "not real biology" to mean the results
are wrong. A report's own `## Audit & caveats` section still replaces the table (write one only
when staff ask, and in plain words).

## How the orchestrator uses it

- Run it with `--conditions`, `--de-dir`, and the `detect_acquisition` JSON
  (`--acquisition-json`) so it can see acquisition/instrument mixing, `--search-out`
  (the search's output dir) so a Sage search's LFQ check reaches the report, and
  `--fasta-meta` (the searched FASTA's `.meta.json`).
- **STOP on any `FAIL`** — e.g. a singleton group or a confounded batch means the
  differential results aren't trustworthy; tell the user plainly and how to fix it
  (add replicates, de-confound the design, split by acquisition/instrument).
- **Relay every `WARN`** and fold the findings into the report.
- **A `contaminant_competition` WARN** names proteins the contaminant list took away. Tell the user. The first search always uses the universal list (the director's decision, 2026-10-20). Whether to search again without some entries is decided by the record, not by you and not by asking: `search_again.advised` → "Searching again without contaminant entries" below. When it is not advised, a re-search is Core staff's call.

## Searching again without contaminant entries

The Core director's decision, 2026-11-25: when the contaminant list took a real part of the
sample's signal, fix it without asking anyone, and record what was done. A serum or plasma of an
animal is the usual case: the universal list's bovine serum entries are close copies of the
sample's own abundant proteins (measured: 14% of a pig serum's signal, 6% of a mouse serum's).

`contaminant_competition.py` decides, by a fixed rule, in every DIA-NN search's record
(`contaminant_competition.json`, shown by the watcher): `search_again.advised` is true when the
median run would get back at least `threshold_pct` (2%) of its precursor signal by leaving out the
entries in `search_again.drop_contaminant`. Those are the entries that carry more of the sample's
signal than signal of their own; never a digestion enzyme, never a keratin, and never another
skin protein that handling brings in with keratin (filaggrin, filaggrin-2, hornerin, dermokine in
the shipped sets; the rule is `search_again.never_drop_rule`, and `search_again.kept_never_drop`
names the entries it held back). Whose signal those carry cannot be told. A protein that was
really added to the sample (bovine albumin) has far more signal of its own and stays.

When `advised` is true, do this without asking the user or Core staff, and before any DE:

1. Rebuild the FASTA with the step-6 `fetch_fasta.py` command exactly as it was, plus
   `search_again.fetch_fasta_args` (the `--drop-contaminant` list), into a new file.
2. Search again with it in a new session, every other setting unchanged (the same engine,
   version, files and parameters). This is the one new search that needs no new "go" (golden
   rule 1). The first search stays where it is; never delete it.
3. Log the decision in both sessions, the record's words verbatim:
   ```
   python3 scripts/log_decision.py --session <S> --step '7b. search again' --what-file - --why-file - <<'EOF'
   Automatic second search without <N> contaminant entries (no one was asked). First search: <its session>. Second: <its session>. Reserved for the second search: <CPU-hours>.
   ---
   <search_again.reason, verbatim>. The entries: search_again.drop_contaminant in <path to the first search's contaminant_competition.json>.
   EOF
   ```
4. Run the DE and everything after it on the second search only.
5. In the summary at the end of the analysis, under the decisions made without asking, say it in
   one or two sentences: that the search was run twice, why (the percentage), how many entries
   were left out, and what the second search cost.

It happens once. The second search's record reads `already_dropped_by_name` and is never advised
again; if it still says `NOT SEARCHED AGAIN`, relay that sentence and carry on. When `advised` is
false and there is no such sentence, nothing is to be done.

## Why deterministic, not LLM-judged
These are exactly the checks where an over-eager interpreter would hand a new user a
confident but wrong story (e.g. "1,800 proteins changed!" when a batch effect made
half the proteome "significant"). Grounding them in counts from the real files keeps
the skill honest and protects the user from the default-workflow violations that
matter most. It complements DE-LIMP's architectural rules (no fabricated values; the
pipeline self-describes) and its "Error handling & UX audit" review.

## Tuning
`--adjp` and `--logfc` default to the DE's own cutoffs, read from `de_provenance.json` (0.05 / 1,
tagged DEFAULT in `AUDIT.json` `cutoffs.source`, only when it records none). `--adjp` is the DE
significance cutoff and `--logfc` the volcano's reference line (it is counted descriptively,
never used to call significance); `--min-proteins` and
`--max-missing` are soft thresholds — adjust for very small samples or enriched
fractions (e.g. a phospho or secretome experiment legitimately quantifies fewer).

## 8c. The audit and the sample-quality check (step 8c)

```
python3 scripts/audit_results.py --out AUDIT.md --conditions ./conditions.csv \
    --de-dir ./de_results --acquisition-json <session>/input/acquisition.json \
    --fasta-meta ./search.fasta.meta.json --search-out ./search_out
```

`--adjp` / `--logfc` are left out on purpose: they default to the cutoffs `run_de.R` recorded
in `de_provenance.json`. Pass them only to audit at other cutoffs ("Tuning" above).

Checks for the classic new-user pitfalls: too few/no replicates, imbalanced or
**confounded** design, **mixed acquisition or mixed instruments** in one analysis,
suspiciously low ID depth, very high missingness, contaminant dominance, DE
results that are too-empty or implausibly-large (batch/normalization artefacts), for a
Sage search (`--search-out`), an LFQ window that did not fit the runs' MS1 mass error
(`sage_lfq`), and, for a DIA-NN report, DIA-NN's own per-run `Normalisation.Instability`
(`normalisation_stability`, read from the `<report>.stats.tsv` beside the DE input).
**A `normalisation_stability` WARN** names every run above 0.3 (DIA-NN documents no cutoff;
the skill's is between cohorts measured at 0.04–0.07 and 0.67–1.00). The DE used DIA-NN's
normalised quantities, so tell the user, and offer a sensitivity analysis on a
re-quantification with the alternatives DIA-NN documents: `--global-norm` (one global factor
per run instead of RT-dependent normalisation) or `--no-norm` (none; `Precursor.Normalised`
and `PG.MaxLFQ` are then not normalised). `--global-norm` goes in the cfg on either route;
`--no-norm` goes in the cfg of a single-shot search, while the 5-step chain strips it from the
cfg and takes `diann_parallel.py --no-norm` instead (its report is `no_norm_report.parquet`).
Run the DE on both reports into separate output folders, compare, and
report which one the results come from — never swap one for the other silently.
**Surface every `WARN` to the user, and STOP on any `FAIL`** (e.g. a group with no
replicate, or a batch confounded with the biology) until they resolve it — don't
let a new user over-interpret a broken design. The findings also become the
report's "Audit & caveats" section, as a plain-language table (step 9). → detail:
`references/audit.md`.
`target_contaminants` lists quantified proteins whose sequence is also a common contaminant
— **KEPT in quantification**: a possible contamination source, reported rather than
excluded. Name any that are significant in DE, and judge them by type: skin/hair keratins
(KRT1/2/9/10, KRTAPs, FLG) are usually handling contamination; ACTB, EEF1A1, tubulins and
KRT8/18/19/7 in epithelial cells are usually endogenous. `contaminant_overlap` means real
proteins are missing from quant — rebuild the FASTA and re-search. `contaminant_evidence` names a
contaminant protein group whose every peptide is also one of a sample protein's digest peptides
(shared, or the same but for I/L): the data cannot attribute it to the contaminant's species.
Report it as the sample organism's protein — its own, or handling contamination (skin keratin) —
never as that species' signal or an added standard, and tell the user it was removed with the
contaminants. To quantify it as the organism's (the user's call: a new search), rebuild the FASTA
with the same `fetch` command plus the `--drop-contaminant` the finding names, and search again.
`sample_quality.py`'s CONTAMINANT_IDENTICAL panel uses the same list as `target_contaminants`; a
group-confounded result there is a STOP like any other panel. A `numeric_covariate` WARN (a
covariate fitted as a number that the groups nearly determine) quotes run_de.R's caution: tell
the user, and offer the DE without that covariate to compare.

Then run the **biological sample-quality** check (contamination that mimics biology —
hemolysis, tissue cross-contamination, skin) — and **read `references/anomaly-checks.md`
and walk its decision tree** (the judgment branches `audit_results.py` can't automate:
intensity-distribution outliers, replicate/condition ID overlap, mass/RT/CCS shifts,
p-value-distribution shape, largest-FC-in-low-abundance, log2FC>5 artefacts, PCA sample
swaps, GSEA background; plus XL-MS / phospho / non-model branches):

```
python3 scripts/sample_quality.py --matrix ./de_results/Expression_Matrix.csv \
    --conditions ./conditions.csv --report ./search_out/report.parquet --out SAMPLE_QUALITY.md \
    --fasta-meta ./search.fasta.meta.json
```

**If a contamination panel is confounded with a group, STOP** — DE may be contamination,
not biology, and protein-level filtering will not fix it (→ `references/anomaly-checks.md`).
Read the panels against the **stated** sample type (`sample_type.py show --session <session>`),
never one guessed from file names: muscle proteins are the analyte in a muscle sample and a
contaminant in a liver biopsy; hemolysis matters for plasma/serum. When the panels or the most
abundant proteins disagree with the stated type, ask the user — do not change it yourself. With
none stated (Core staff, `--not-asked`), ask what the samples are only when a panel flags
something whose meaning depends on it, and record the answer (`sample_type.py set --stated`).
**If the sample IS keratin** (step 3), both auditors read it from `--fasta-meta` (a database
built with `fetch_fasta.py --keratin-sample`); pass **`--keratin-sample`** to `sample_quality.py`
**and** `audit_results.py` only for a database that does not record it — keratin is the analyte
there, not a contaminant, and must not be flagged. This is a check, not the fix: a keratin
sample must be decided at step 3, before the database is built.
Flag every anomaly in the 5-part format (*what · where · why · likely cause · fix*); the
report **always** gets a **Data Quality Notes** section, even if "nothing anomalous observed."

### The tissue check (Core staff only, advisory)

`sample_quality.py` asks whether contamination is driving the DE. `tissue_check.py` asks a
different question, one sample at a time: is this sample what its label says?

```
python3 scripts/tissue_check.py --report ./search_out/report.parquet --session <session>
```

It reads a whole report, so run it where `sample_quality.py --report` runs (on a cluster, a
compute node). It reports four things:

- **Second tissue**: another tissue's markers are above the usual level for the stated one.
- **Wrong tissue**: the sample looks more like another tissue than the stated one.
- **Cow's milk protein**: the four caseins are above 0.05% of all signal.
- **Few proteins**: the sample has under 40% of the set's median number of quantified genes, in
  a set of six or more.
  - With the session's conditions file, each sample is also compared with its own group's median
    (three or more samples), and both are reported. An IgG or bead-only control is low for the
    set and usual for its group: that is expected, not a fault.
  - Runs the conditions file does not list (blanks, QC and standard runs) are named as such and
    left out of every median.
  - The audit's `sample_depth` check applies the same rule and is what clients see ("Proteins per
    sample"); `sample_signal` applies it to each run's MS1 signal ("Signal per sample"). The
    tissue and milk results stay staff-only.
  - The 40% was chosen by eye, not fitted. A deliberately small sample (vesicle preparations, for
    example) shows the same, and a tissue flag on a sample with few proteins is less sure.

How to use the result:

- **It is a warning.** It never changes a sample type, removes a sample or edits a result. Tell
  the staff member what it flagged, and ask before changing a sample type.
- **It is staff-only.** The result is `<session>/logs/tissue_check.staff.json`, which is never
  delivered and never in the session zip. Do not put a flag in a report, the Methods or a message
  to a client. For anyone who is not Core staff the script does not run: if the samples look
  wrong to you, ask a neutral question about what they are, and state no verdict.
- **A score is not a percentage.** 20% muscle in liver reads as about 9%. Report that a second
  tissue is there, never how much.
- **Milk protein is not proof of contamination.** Blocking agents and some storage media carry
  it. Say "cow's milk protein present", never "milk contamination".
- **Blood in a tissue is often normal**, and the output says so beside a plasma/serum flag.
- **Skeletal muscle and heart share markers.** They are never compared with each other, and when
  both are flagged in a third tissue, one of them may explain both.

When the tissue part runs:

- **Five stated types only**: liver, skeletal muscle, heart, brain, plasma/serum. The stated type
  is the session's (`sample_type.py`), never a guess from file names. For any other type, or
  none, only the milk and few-proteins rules run, and the output says so. Staff can state it with `--tissue
  liver`, or per sample with `--conditions <file> --tissue-column <column>` when a set holds
  more than one tissue.
- **Whole tissue and biofluid only.** It is skipped for an IP, a pull-down, proximity labelling,
  a secretome or separation fractions (the experiment-type record), for a stated type that names
  an enriched, fractionated or cultured sample, for a sample with under 300 quantified genes
  (plasma/serum excepted), and for an organism that is not a vertebrate.
- **The milk and few-proteins rules run on every sample**, whatever the stated type.

How well it works, and where it is weak:

- On computer-made mixtures of held-out samples, 5% of a second tissue was flagged in 80 to 100%
  of mixtures and 2% in 50 to 93%. There were no false alarms in the tissue pairs, and 2% for
  plasma in brain. Real sensitivity is lower: a mixture made by adding intensities loses no
  protein below detection.
- In one real set of biopsies, every known-bad sample was flagged, and 2 of 48 good ones got a
  borderline flag.
- The thresholds for skeletal muscle and heart as the stated tissue rest on few projects:
  treat those two as provisional.
- The panels were fitted on DIA-NN and Spectronaut protein-group quantities. Sage and FragPipe
  output is not tested. A report with no `PG.MaxLFQ` (a `--dda` first-pass report) is scored
  on precursor quantities added up per protein group, which is also not tested; the record's
  `quantity` says which was used.
- Protein lengths are human, matched by gene symbol after upper-casing. Tested on human, mouse,
  rat, cow, pig, dog and cat.
- The panels (`scripts/tissue_panels.json`) cannot be refitted from this repository: the Core
  exports a new file.
